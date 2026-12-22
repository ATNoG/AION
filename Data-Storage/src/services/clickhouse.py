import math
import os
import random
import socket
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from queue import Empty, Queue

import clickhouse_connect
from clickhouse_connect.driver.client import Client
from clickhouse_connect.driver.exceptions import OperationalError
from clickhouse_connect.driver.httputil import get_pool_manager
from urllib3.exceptions import HTTPError

from src.configs.clickhouse_conf import ClickhouseConf
from src.services.clickhouse_query import QueryCH

BLOCK_SECONDS = 10
STATS = ("mean", "min", "max", "std", "count")


def parse_slide_interval(value: str) -> int:
    step = int(value)
    if step <= 0 or step % BLOCK_SECONDS:
        raise ValueError(f"SLIDE_INTERVAL must be a positive multiple of {BLOCK_SECONDS}, got {value}")
    return step


SLIDE_INTERVAL = parse_slide_interval(os.getenv("SLIDE_INTERVAL", "20"))


def nearest_window(seconds: int) -> int:
    """Round to the nearest multiple of BLOCK_SECONDS (halves go up), never below one block."""
    return max(BLOCK_SECONDS, (seconds + BLOCK_SECONDS // 2) // BLOCK_SECONDS * BLOCK_SECONDS)


def window_to_row(block: dict, window: int) -> dict:
    end = block["window_end"]
    row = {
        "window_start_time": datetime.fromtimestamp(end - window, timezone.utc).replace(tzinfo=None),
        "window_end_time": datetime.fromtimestamp(end, timezone.utc).replace(tzinfo=None),
        "window_duration_seconds": window,
        "sample_count": block["sample_count"],
        "snssai_sst": block["snssai_sst"],
        "snssai_sd": block["snssai_sd"],
        "dnn": block["dnn"],
        "event": block["event"],
        "is_encrypted": block["is_encrypted"],
    }
    for metric, n in block["counts"].items():
        total = block["sums"][metric]
        variance = (block["sums_sq"][metric] - total * total / n) / (n - 1) if n > 1 else 0.0
        row[f"{metric}_mean"] = total / n
        row[f"{metric}_min"] = block["mins"][metric]
        row[f"{metric}_max"] = block["maxs"][metric]
        row[f"{metric}_std"] = math.sqrt(max(variance, 0.0))
        row[f"{metric}_count"] = n
    return row


class ClickHouseService:
    def __init__(self, pool_size: int = 4) -> None:
        self.conf = ClickhouseConf()
        self._pool: Queue[Client] = Queue(maxsize=pool_size)
        self._pool_size = pool_size
        # By default each new client leaks its connections when it is replaced
        self._http = get_pool_manager()

    def connect(self):
        for _ in range(self._pool_size):
            self._pool.put(self._create_client())

    def _create_client(self) -> Client:
        """Connect to a random replica that is up. The host name resolves to all of them."""
        nodes = [info[4][0] for info in socket.getaddrinfo(self.conf.host, self.conf.port, type=socket.SOCK_STREAM)]
        random.shuffle(nodes)
        for node in nodes:
            try:
                return clickhouse_connect.get_client(
                    host=node,
                    port=self.conf.port,
                    username=self.conf.user,
                    password=self.conf.password,
                    connect_timeout=1,
                    pool_mgr=self._http,
                )
            except OperationalError as e:
                error = e
        raise error

    @staticmethod
    def _is_up(client: Client) -> bool:
        """Like client.ping(), which takes 6 seconds to notice a dead node."""
        try:
            return client.http.request("GET", f"{client.url}/ping", timeout=1, retries=False).status == 200
        except HTTPError:
            return False

    @contextmanager
    def _get_client(self):
        """Borrow a client from the pool; create a one-off if pool is empty (startup race)."""
        try:
            client = self._pool.get(timeout=5)
        except Empty:
            # Pool empty — create a single fresh client without touching the pool.
            # Concurrent threads that also hit Empty each get their own one-off client;
            # the pool naturally refills as normal borrowers return their clients.
            client = self._create_client()
            yield client
            return
        try:
            # Reconnect 1 in 100 times, so reads spread to replicas that joined or came back
            if random.random() < 0.01 or not self._is_up(client):
                client = self._create_client()
            yield client
        finally:
            self._pool.put(client)

    def get_metric_keys(self) -> list[str]:
        return list(self.get_metric_event_map())

    def get_metric_event_map(self) -> dict[str, list[str]]:
        """Return {metric_stat: [event, ...]}, e.g. {"pdb_ms_mean": ["PERF_DATA"]}."""
        with self._get_client() as client:
            result = client.query(QueryCH.metric_fields)
            return {f"{metric}_{stat}": list(events) for metric, events in result.result_rows for stat in STATS}

    def query_processed(
        self,
        start_time: int,
        end_time: int,
        snssai_sst: str | None = None,
        dnn: str | None = None,
        snssai_sd: str | None = None,
        event: str | None = None,
        window_duration_seconds: int = 60,
        offset: int = 0,
        limit: int = 100,
    ) -> list[dict]:
        """Sliding windows fully inside [start_time, end_time], newest first."""
        window = nearest_window(window_duration_seconds)
        start_time = max(0, start_time)
        end_time = min(end_time, int(time.time()))
        if start_time + window > end_time:
            return []

        params: dict = {
            "start_time": start_time,
            "end_time": end_time,
            "window": window,
            "step": min(SLIDE_INTERVAL, window),
            "offset": offset,
            "limit": limit,
        }

        filters = ""
        for name, value in (("snssai_sst", snssai_sst), ("snssai_sd", snssai_sd), ("dnn", dnn), ("event", event)):
            if value is not None:
                filters += f" AND {name} = {{{name}:String}}"
                params[name] = value

        with self._get_client() as client:
            result = client.query(QueryCH.processed.replace("/*filters*/", filters), parameters=params)

        return [window_to_row(dict(zip(result.column_names, row)), window) for row in result.result_rows]

    def query_decisions(
        self,
        start_time: int,
        end_time: int,
        cell_id: int | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> list[dict]:
        params = {
            "start_time": start_time,
            "end_time": end_time,
            "offset": offset,
            "limit": limit,
        }

        if cell_id is not None:
            query = QueryCH.decisions
            params["cell_id"] = cell_id
        else:
            query = QueryCH.decisions_all

        with self._get_client() as client:
            result = client.query(query, parameters=params)

        column_names = result.column_names
        return [dict(zip(column_names, row)) for row in result.result_rows]
