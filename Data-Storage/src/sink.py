import asyncio
import base64
import gzip
import json
import logging
import os
import threading
import time
from datetime import datetime
from typing import Optional

import nats
from aion_broker import subscribe

from src.sinks.clickhouse_sink import ClickHouseSink
from src.sinks.influx_sink import InfluxSink

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)

BATCH_SIZE = int(os.getenv("BATCH_SIZE", "100"))
BATCH_TIMEOUT = float(os.getenv("BATCH_TIMEOUT", "1.0"))

SUBJECTS = ["aion.raw", "aion.processed", "aion.decisions"]


class NatsSinkManager:
    def __init__(self, nats_url: str, durable: str = "data-storage", policy_client=None):
        self.nats_url = nats_url
        self.durable = durable
        self.policy_client = policy_client

        self.influx_sink = InfluxSink(logger)
        self.clickhouse_sink = ClickHouseSink(logger)

        self._nc: Optional[nats.aio.client.Client] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        self._influx_buffer: list[dict] = []
        self._ch_buffer: list[dict] = []
        self._buffer_lock = threading.Lock()
        self._last_flush = time.monotonic()

        self._flush_thread = threading.Thread(target=self._periodic_flush, daemon=True)
        self._flush_thread.start()

        self._influx_fields: set[str] = set()
        self._clickhouse_fields: set[str] = set()

    def _periodic_flush(self):
        while True:
            time.sleep(BATCH_TIMEOUT)
            self._flush_all()

    def _flush_influx(self):
        with self._buffer_lock:
            batch = self._influx_buffer
            self._influx_buffer = []

        if batch:
            success = self.influx_sink.write_batch(batch)
            if success:
                logger.info(f"Flushed {len(batch)} records to InfluxDB")
            else:
                logger.error(f"Failed to flush {len(batch)} records to InfluxDB")

    def _flush_ch(self):
        with self._buffer_lock:
            batch = self._ch_buffer
            self._ch_buffer = []

        if batch:
            success = self.clickhouse_sink.write_batch(batch)
            if success:
                logger.info(f"Flushed {len(batch)} records to ClickHouse")
            else:
                logger.error(f"Failed to flush {len(batch)} records to ClickHouse")

    def _flush_all(self):
        self._flush_influx()
        self._flush_ch()
        self._last_flush = time.monotonic()

    def _maybe_flush(self):
        if (
            len(self._influx_buffer) >= BATCH_SIZE
            or len(self._ch_buffer) >= BATCH_SIZE
            or (time.monotonic() - self._last_flush) >= BATCH_TIMEOUT
        ):
            self._flush_all()

    def _reregister(self) -> None:
        all_fields = sorted(self._influx_fields | self._clickhouse_fields)
        try:
            self.policy_client.register_component(
                component_type="storage",
                role=os.getenv("POLICY_ROLENAME", "Storage"),
                data_columns=all_fields,
                auto_create_attributes=False,
                allowed_fields={
                    "data-storage:influx": sorted(self._influx_fields),
                    "data-storage:clickhouse": sorted(self._clickhouse_fields),
                    "*": all_fields,
                },
            )
            logger.info(f"Re-registered with Policy Service ({len(all_fields)} fields discovered)")
        except Exception as e:
            logger.warning(f"Failed to re-register with Policy Service: {e}")

    def _on_message(self, subject: str, raw: bytes) -> None:
        """Route a raw NATS message to the right sink. Returns normally → ack."""
        try:
            message = json.loads(raw)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse message on {subject}: {e}")
            return  # ack bad messages (matches Kafka auto-commit behaviour)

        # Policy is applied upstream by Ingestion/Processor before data reaches NATS.
        # Data-Storage writes received data as-is to the appropriate database.
        if subject == "aion.raw":
            # Raw data -> InfluxDB
            records = message if isinstance(message, list) else [message]
            prev = len(self._influx_fields)
            for record in records:
                self._influx_fields.update(record.get("tags", {}).keys())
                self._influx_fields.update(record.get("metrics", {}).keys())
                with self._buffer_lock:
                    self._influx_buffer.append(record)
            # Ack happens after buffer append (before flush) — same semantics as
            # Kafka auto-commit: a crash between ack and flush loses the buffer.
            self._maybe_flush()
            if self.policy_client and len(self._influx_fields) > prev:
                self._reregister()

        elif subject == "aion.processed":
            # Buffer + batch-insert. ClickHouse hates 1-row inserts (one part per
            # insert -> merge storm). Batching keeps part count + CPU sane.
            records = message if isinstance(message, list) else [message]
            prev = len(self._clickhouse_fields)
            for record in records:
                self._clickhouse_fields.update(record.get("tags", {}).keys())
                self._clickhouse_fields.update(record.get("metrics", {}).keys())
            with self._buffer_lock:
                self._ch_buffer.extend(records)
            self._maybe_flush()
            if self.policy_client and len(self._clickhouse_fields) > prev:
                self._reregister()

        elif subject == "aion.decisions":
            try:
                # Message format: {"compression": "gzip", "data": "base64..."}
                compression_method = message.get("compression")
                compressed_data = message.get("data")

                if not compression_method or not compressed_data:
                    logger.error(f"Invalid decision message format: {list(message.keys())}")
                    return

                decoded = base64.b64decode(compressed_data)
                if compression_method == "gzip":
                    decompressed = gzip.decompress(decoded).decode("utf-8")
                else:
                    logger.error(f"Unsupported compression method: {compression_method}")
                    return

                decision_data = json.loads(decompressed)
                cell_id = decision_data.get("cell_id")
                timestamp_str = decision_data.get("timestamp")

                if not cell_id or not timestamp_str:
                    logger.error(f"Missing cell_id or timestamp in decision: {list(decision_data.keys())}")
                    return

                timestamp = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))

                # Decision is written synchronously; ack comes after write.
                from src.services.databases import ClickHouse
                ClickHouse.get_service().write_decision(
                    cell_id=cell_id,
                    timestamp=timestamp,
                    compression_method=compression_method,
                    compressed_data=compressed_data,
                )
                logger.info(f"Stored decision for cell {cell_id} at {timestamp}")

            except Exception as e:
                logger.error(f"Failed to process decision message: {e}")
        else:
            logger.warning(f"Unknown subject: {subject}")

    async def start(self):
        self._loop = asyncio.get_event_loop()
        self._nc = await nats.connect(self.nats_url, max_reconnect_attempts=-1)
        js = self._nc.jetstream()

        logger.info(f"NATS connected to {self.nats_url}, subscribing to {SUBJECTS} as '{self.durable}'")

        # One subscribe task per subject; closures capture the subject name so the
        # single _on_message dispatcher can route without changing the shared package.
        await asyncio.gather(*(
            subscribe(js, subj, self.durable, lambda raw, s=subj: self._on_message(s, raw))
            for subj in SUBJECTS
        ))

    async def stop(self):
        # Drain from whatever loop calls stop() (FastAPI's) using the worker's loop.
        if self._nc is not None and self._loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._nc.drain(), self._loop).result(timeout=5)
                logger.info("NATS connection drained")
            except Exception as e:
                logger.warning(f"NATS drain error: {e}")
        self._flush_all()
        logger.info("NATS Sink Manager stopped")
