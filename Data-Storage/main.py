import asyncio
import os
from contextlib import asynccontextmanager
from threading import Thread

from fastapi import FastAPI

from src.auth_middleware import AuthMiddleware
from src.routers.v1 import v1_router
from src.services.databases import ClickHouse, Influx
from src.sink import NatsSinkManager

from policy_client import PolicyClient, SyncPolicyClient

NATS_URL = os.getenv("NATS_URL", "nats://nats:4222")
NATS_DURABLE = os.getenv("NATS_DURABLE", "data-storage")

POLICY_SERVICE_URL = os.getenv("POLICY_SERVICE_URL", "http://policy-service:8000")
POLICY_COMPONENT_ID = os.getenv("POLICY_COMPONENT_ID", "data-storage")
POLICY_ENABLED = os.getenv("POLICY_ENABLED", "false").lower() == "true"
POLICY_FAILOPEN = os.getenv("POLICY_FAILOPEN", "true").lower() == "true"

ENCRYPTION_ENABLED = os.getenv("ENCRYPTION_ENABLED", "false").lower() == "true"

# Runtime field discovery - updated when data flows through
_discovered_fields: set[str] = set()


def get_discovered_fields() -> list[str]:
    """Get all discovered field names."""
    return list(_discovered_fields)


def get_all_storage_fields() -> list[str]:
    """Get all field names from both InfluxDB and ClickHouse."""
    # Use discovered fields first, fallback to database queries
    if _discovered_fields:
        return list(_discovered_fields)

    influx_fields = Influx.service.get_fields() if Influx.service else []
    clickhouse_fields = ClickHouse.service.get_metric_keys() if ClickHouse.service else []

    # Combine and deduplicate while preserving order
    seen = set()
    all_fields = []
    for field_list in [influx_fields, clickhouse_fields]:
        for field in field_list:
            if field not in seen:
                seen.add(field)
                all_fields.append(field)
    return all_fields


# Create async client for registration (in async context)
_async_client = PolicyClient(
    service_url=POLICY_SERVICE_URL,
    component_id=POLICY_COMPONENT_ID,
    fields=get_all_storage_fields,
    enable_policy=POLICY_ENABLED,
    fail_open=POLICY_FAILOPEN,
    heartbeat_interval=30,
)
# Create sync client for use in NatsSinkManager (runs in thread with no event loop)
policy_client = SyncPolicyClient(_async_client)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Store policy client in app state for router access
    app.state.policy_client = policy_client

    # Initialize database connections (singleton, handles connection internally)
    try:
        Influx.service  # Access triggers lazy initialization + connect
        ClickHouse.service  # Access triggers lazy initialization + connect
        print("Database services initialized")
    except Exception as e:
        import traceback
        print(f"Warning: Failed to initialize database services: {e}")
        traceback.print_exc()

    # Register with Policy Service (only when enabled)
    if POLICY_ENABLED:
        try:
            # Get fields after services are connected
            print("Getting fields from services...")
            influx_fields = Influx.service.get_fields()
            clickhouse_fields = ClickHouse.service.get_metric_keys()
            print(f"Got {len(influx_fields)} Influx fields, {len(clickhouse_fields)} ClickHouse fields")

            print("Registering with Policy Service...")
            # Combine all storage fields for processors
            all_storage_fields = influx_fields + clickhouse_fields

            result = await _async_client.register_component(
                component_type="storage",
                role=os.getenv("POLICY_ROLENAME", "Storage"),
                data_columns=get_all_storage_fields(),
                auto_create_attributes=False,
                allowed_fields={
                    "data-storage:influx": influx_fields,
                    "data-storage:clickhouse": clickhouse_fields,
                    # Explicitly add processors as sinks so field discovery works
                    "data-processor-60s": all_storage_fields,
                    "data-processor-300s": all_storage_fields,
                    "*": all_storage_fields,  # Wildcard for any other sink
                }
            )
            print(f"Registration result: {result}")
            # Keep registration alive across Policy restarts
            await _async_client.start_heartbeat()
        except Exception as e:
            import traceback
            print(f"Warning: Failed to register with Policy Service: {e}")
            traceback.print_exc()

    sink_manager = NatsSinkManager(NATS_URL, durable=NATS_DURABLE, policy_client=policy_client)

    def nats_worker():
        # NATS runs in its own thread with its own event loop so the initial
        # connect (which retries forever) does not block FastAPI startup, and
        # synchronous sink writes don't stall HTTP request handling.
        try:
            asyncio.run(sink_manager.start())
            print("NATS sink started successfully")
        except Exception as e:
            print(f"NATS sink worker crashed: {e}")

    nats_thread = Thread(target=nats_worker, daemon=True, name="nats-sink-thread")
    nats_thread.start()

    print(f"API started (NATS connecting in background to {NATS_URL})")

    yield

    if POLICY_ENABLED:
        await _async_client.stop_heartbeat()

    try:
        await sink_manager.stop()
    except Exception as e:
        print(f"Warning: Error stopping NATS sink: {e}")

    ClickHouse.service.client.close()


app = FastAPI(lifespan=lifespan)

app.add_middleware(AuthMiddleware)
app.include_router(v1_router, prefix="/api/v1", tags=["v1"])
