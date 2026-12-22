import pytest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from src.services.clickhouse import ClickHouseService


@pytest.fixture
def mock_clickhouse_client():
    with patch("clickhouse_connect.get_client") as mock:
        client = MagicMock()
        mock.return_value = client
        yield client


@pytest.fixture
def clickhouse_service(mock_clickhouse_client):
    service = ClickHouseService()
    service.connect()
    return service


class TestClickHouseService:
    def test_initialization(self):
        service = ClickHouseService()
        assert service.conf is not None

    def test_connect_fills_pool(self, mock_clickhouse_client):
        service = ClickHouseService(pool_size=2)
        service.connect()
        assert service._pool.qsize() == 2

    def test_get_metric_keys(self, clickhouse_service, mock_clickhouse_client):
        mock_result = MagicMock()
        mock_result.result_rows = [("thrputUl_mbps_mean",), ("pdb_ms_mean",)]
        mock_clickhouse_client.query.return_value = mock_result

        keys = clickhouse_service.get_metric_keys()
        assert keys == ["thrputUl_mbps_mean", "pdb_ms_mean"]

    def test_get_metric_event_map(self, clickhouse_service, mock_clickhouse_client):
        mock_result = MagicMock()
        mock_result.result_rows = [
            ("thrputUl_mbps_mean", ["PERF_DATA"]),
            ("pdb_ms_mean", ["PERF_DATA"]),
        ]
        mock_clickhouse_client.query.return_value = mock_result

        result = clickhouse_service.get_metric_event_map()
        assert result == {"thrputUl_mbps_mean": ["PERF_DATA"], "pdb_ms_mean": ["PERF_DATA"]}

    def test_query_processed_metrics_flattened(self, clickhouse_service, mock_clickhouse_client):
        mock_result = MagicMock()
        mock_result.column_names = [
            "window_start", "window_end", "window_duration_seconds", "sample_count",
            "snssai_sst", "snssai_sd", "dnn", "event", "ue_tags", "metrics",
        ]
        mock_result.result_rows = [(
            datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc),
            datetime(2024, 1, 1, 12, 1, tzinfo=timezone.utc),
            60, 10, "1", "000001", "internet", "PERF_DATA", {},
            {"thrputUl_mbps_mean": 11.5, "pdb_ms_mean": 25.0},
        )]
        mock_clickhouse_client.query.return_value = mock_result

        results = clickhouse_service.query_processed(
            start_time=0, end_time=9999999999,
            snssai_sst="1", dnn="internet",
        )

        assert len(results) == 1
        row = results[0]
        assert "metrics" not in row
        assert row["thrputUl_mbps_mean"] == 11.5
        assert row["snssai_sst"] == "1"

    def test_query_processed_empty(self, clickhouse_service, mock_clickhouse_client):
        mock_result = MagicMock()
        mock_result.column_names = []
        mock_result.result_rows = []
        mock_clickhouse_client.query.return_value = mock_result

        results = clickhouse_service.query_processed(
            start_time=0, end_time=9999999999,
            snssai_sst="1", dnn="internet",
        )
        assert results == []

    def test_query_processed_pagination_params(self, clickhouse_service, mock_clickhouse_client):
        mock_result = MagicMock()
        mock_result.column_names = []
        mock_result.result_rows = []
        mock_clickhouse_client.query.return_value = mock_result

        clickhouse_service.query_processed(
            start_time=0, end_time=9999999999,
            snssai_sst="1", dnn="internet",
            offset=50, limit=25,
        )

        params = mock_clickhouse_client.query.call_args[1]["parameters"]
        assert params["offset"] == 50
        assert params["limit"] == 25
