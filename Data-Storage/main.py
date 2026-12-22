import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.auth_middleware import AuthMiddleware
from src.routers.v1 import v1_router
from src.services.databases import ClickHouse

from policy_client import PolicyClient, SyncPolicyClient

POLICY_SERVICE_URL = os.getenv("POLICY_SERVICE_URL", "http://policy-service:8000")
POLICY_COMPONENT_ID = os.getenv("POLICY_COMPONENT_ID", "data-storage")
POLICY_ENABLED = os.getenv("POLICY_ENABLED", "false").lower() == "true"
POLICY_FAILOPEN = os.getenv("POLICY_FAILOPEN", "true").lower() == "true"

ENCRYPTION_ENABLED = os.getenv("ENCRYPTION_ENABLED", "false").lower() == "true"


def get_all_storage_fields() -> list[str]:
    """Get all field names stored in ClickHouse."""
    return ClickHouse.service.get_metric_keys() if ClickHouse.service else []


# Create async client for registration (in async context)
_async_client = PolicyClient(
    service_url=POLICY_SERVICE_URL,
    component_id=POLICY_COMPONENT_ID,
    fields=get_all_storage_fields,
    enable_policy=POLICY_ENABLED,
    fail_open=POLICY_FAILOPEN,
    heartbeat_interval=30,
)
# Sync client for the routers (sync endpoints run in a threadpool with no event loop)
policy_client = SyncPolicyClient(_async_client)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Store policy client in app state for router access
    app.state.policy_client = policy_client

    # Initialize database connections (singleton, handles connection internally)
    try:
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
            fields = get_all_storage_fields()
            print(f"Got {len(fields)} ClickHouse fields")

            print("Registering with Policy Service...")
            result = await _async_client.register_component(
                component_type="storage",
                role=os.getenv("POLICY_ROLENAME", "Storage"),
                data_columns=fields,
                auto_create_attributes=False,
                allowed_fields={
                    "data-storage:clickhouse": fields,
                    "*": fields,  # Wildcard for any other sink
                }
            )
            print(f"Registration result: {result}")
            # Keep registration alive across Policy restarts
            await _async_client.start_heartbeat()
        except Exception as e:
            import traceback
            print(f"Warning: Failed to register with Policy Service: {e}")
            traceback.print_exc()

    print("API started")

    yield

    if POLICY_ENABLED:
        await _async_client.stop_heartbeat()

    ClickHouse.service.client.close()


app = FastAPI(lifespan=lifespan)

app.add_middleware(AuthMiddleware)
app.include_router(v1_router, prefix="/api/v1", tags=["v1"])
