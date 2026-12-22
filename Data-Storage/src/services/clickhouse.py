from contextlib import contextmanager
from queue import Empty, Queue

import clickhouse_connect
from clickhouse_connect.driver.client import Client

from src.configs.clickhouse_conf import ClickhouseConf
from src.services.clickhouse_query import QueryCH


class ClickHouseService:
    def __init__(self, pool_size: int = 4) -> None:
        self.conf = ClickhouseConf()
        self._pool: Queue[Client] = Queue(maxsize=pool_size)
        self._pool_size = pool_size

    def connect(self):
        for _ in range(self._pool_size):
            self._pool.put(self._create_client())

    def _create_client(self) -> Client:
        return clickhouse_connect.get_client(
            host=self.conf.host,
            port=self.conf.port,
            username=self.conf.user,
            password=self.conf.password,
        )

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
            yield client
        finally:
            self._pool.put(client)

    def get_metric_keys(self) -> list[str]:
        with self._get_client() as client:
            result = client.query(QueryCH.metric_keys)
            return [row[0] for row in result.result_rows]

    def get_metric_event_map(self) -> dict[str, list[str]]:
        """Return {metric_key: [event, ...]} from the materialized view."""
        with self._get_client() as client:
            result = client.query(QueryCH.metric_event_map)
            return {row[0]: list(row[1]) for row in result.result_rows}

    def query_processed(
        self,
        start_time: int,
        end_time: int,
        snssai_sst: str | None = None,
        dnn: str | None = None,
        snssai_sd: str | None = None,
        event: str | None = None,
        window_duration_seconds: int | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> list[dict]:
        params: dict = {
            "start_time": start_time,
            "end_time": end_time,
            "offset": offset,
            "limit": limit,
        }

        query = (
            "SELECT * FROM analytics.processed"
            " WHERE toUnixTimestamp(window_start) >= {start_time:Int64}"
            " AND toUnixTimestamp(window_end) <= {end_time:Int64}"
        )

        if snssai_sst is not None:
            query += " AND snssai_sst = {snssai_sst:String}"
            params["snssai_sst"] = snssai_sst

        if dnn is not None:
            query += " AND dnn = {dnn:String}"
            params["dnn"] = dnn

        if snssai_sd is not None:
            query += " AND snssai_sd = {snssai_sd:String}"
            params["snssai_sd"] = snssai_sd

        if event is not None:
            query += " AND event = {event:String}"
            params["event"] = event

        if window_duration_seconds is not None:
            # Stored as Int32; use exact integer match
            query += " AND window_duration_seconds = {window_duration_seconds:Int32}"
            params["window_duration_seconds"] = int(window_duration_seconds)

        # LIMIT 1 BY deduplicates rows with the same identity key
        # (data-storage can receive the same window more than once on restart).
        # Key excludes window_start so that LIMIT 1 BY actually collapses duplicates.
        query += (
            " ORDER BY window_end DESC"
            " LIMIT 1 BY snssai_sst, snssai_sd, dnn, event, window_start"
            " LIMIT {limit:Int32} OFFSET {offset:Int32}"
        )

        with self._get_client() as client:
            result = client.query(query, parameters=params)
            column_names = result.column_names
            rows = [dict(zip(column_names, row)) for row in result.result_rows]

        for row in rows:
            metrics = row.pop("metrics", {})
            row.update(metrics)
            if "window_start" in row:
                row["window_start_time"] = row.pop("window_start")
            if "window_end" in row:
                row["window_end_time"] = row.pop("window_end")
        return rows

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
