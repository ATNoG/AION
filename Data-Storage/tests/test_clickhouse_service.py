import pytest
from datetime import datetime, timezone
from itertools import combinations
from statistics import stdev
from unittest.mock import MagicMock, patch

from clickhouse_connect.driver.exceptions import OperationalError
from urllib3.exceptions import HTTPError

from src.services.clickhouse import ClickHouseService, nearest_window, parse_slide_interval

FILTERS = {"snssai_sst": "1", "snssai_sd": "000001", "dnn": "internet", "event": "PERF_DATA"}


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

    def test_dead_replica_is_replaced(self):
        def connect(host, **_):
            if host == "10.0.0.1":
                raise OperationalError("down")
            return MagicMock(host=host)

        addresses = [(None, None, None, "", (ip, 8123)) for ip in ("10.0.0.1", "10.0.0.2")]
        with (
            patch("socket.getaddrinfo", return_value=addresses),
            patch("clickhouse_connect.get_client", side_effect=connect),
        ):
            service = ClickHouseService(pool_size=1)
            dead = MagicMock()
            dead.http.request.side_effect = HTTPError
            for _ in range(20):
                service._pool.put(dead)
                with service._get_client() as client:
                    assert client.host == "10.0.0.2"
                assert service._pool.get() is client

    def test_get_metric_keys(self, clickhouse_service, mock_clickhouse_client):
        mock_result = MagicMock()
        mock_result.result_rows = [("pdb_ms", ["PERF_DATA"])]
        mock_clickhouse_client.query.return_value = mock_result

        keys = clickhouse_service.get_metric_keys()
        assert keys == ["pdb_ms_mean", "pdb_ms_min", "pdb_ms_max", "pdb_ms_std", "pdb_ms_count"]

    def test_get_metric_event_map(self, clickhouse_service, mock_clickhouse_client):
        mock_result = MagicMock()
        mock_result.result_rows = [
            ("thrputUl_mbps", ["PERF_DATA"]),
            ("volume", ["UE_COMM", "UE_MOBILITY"]),
        ]
        mock_clickhouse_client.query.return_value = mock_result

        result = clickhouse_service.get_metric_event_map()
        assert len(result) == 10
        assert result["thrputUl_mbps_mean"] == ["PERF_DATA"]
        assert result["volume_std"] == ["UE_COMM", "UE_MOBILITY"]

    def test_query_processed_metrics_flattened(self, clickhouse_service, mock_clickhouse_client):
        values = [10.0, 12.0, 17.0]
        mock_result = MagicMock()
        mock_result.column_names = [
            "window_end", "snssai_sst", "snssai_sd", "dnn", "event", "sample_count",
            "counts", "sums", "sums_sq", "mins", "maxs", "is_encrypted",
        ]
        mock_result.result_rows = [(
            int(datetime(2024, 1, 1, 12, 1, tzinfo=timezone.utc).timestamp()),
            "1", "000001", "internet", "PERF_DATA", 4,
            {"ul": 3, "plr": 1}, {"ul": sum(values), "plr": 0.0},
            {"ul": sum(v * v for v in values), "plr": 0.0},
            {"ul": 10.0, "plr": 0.0}, {"ul": 17.0, "plr": 0.0}, False,
        )]
        mock_clickhouse_client.query.return_value = mock_result

        results = clickhouse_service.query_processed(
            start_time=0, end_time=9999999999,
            snssai_sst="1", dnn="internet",
        )

        assert len(results) == 1
        row = results[0]
        assert str(row["window_start_time"]) == "2024-01-01 12:00:00"
        assert str(row["window_end_time"]) == "2024-01-01 12:01:00"
        assert row["snssai_sst"] == "1"
        assert row["sample_count"] == 4
        assert row["ul_mean"] == 13.0
        assert row["ul_std"] == pytest.approx(stdev(values))
        assert (row["ul_min"], row["ul_max"], row["ul_count"]) == (10.0, 17.0, 3)
        assert (row["plr_mean"], row["plr_std"], row["plr_count"]) == (0.0, 0.0, 1)

    @pytest.mark.parametrize("requested, used", [
        (1, 10), (9, 10), (10, 10), (14, 10), (15, 20), (60, 60), (64, 60), (65, 70), (299, 300),
    ])
    def test_window_rounded_to_nearest_block(self, requested, used):
        assert nearest_window(requested) == used

    def test_query_uses_rounded_window(self, clickhouse_service, mock_clickhouse_client):
        mock_clickhouse_client.query.return_value = MagicMock(result_rows=[])
        clickhouse_service.query_processed(start_time=0, end_time=9999999999, window_duration_seconds=64)
        params = mock_clickhouse_client.query.call_args[1]["parameters"]
        assert params["window"] == 60

    def test_step_never_larger_than_window(self, clickhouse_service, mock_clickhouse_client):
        mock_clickhouse_client.query.return_value = MagicMock(result_rows=[])
        with patch("src.services.clickhouse.SLIDE_INTERVAL", 20):
            clickhouse_service.query_processed(start_time=0, end_time=9999999999, window_duration_seconds=10)
        assert mock_clickhouse_client.query.call_args[1]["parameters"]["step"] == 10

    def test_unfinished_windows_not_requested(self, clickhouse_service, mock_clickhouse_client):
        mock_clickhouse_client.query.return_value = MagicMock(result_rows=[])
        with patch("src.services.clickhouse.time.time", return_value=1000.0):
            clickhouse_service.query_processed(start_time=0, end_time=5000)
        assert mock_clickhouse_client.query.call_args[1]["parameters"]["end_time"] == 1000

    def test_range_smaller_than_window_skips_query(self, clickhouse_service, mock_clickhouse_client):
        assert clickhouse_service.query_processed(start_time=100, end_time=150) == []
        mock_clickhouse_client.query.assert_not_called()

    def test_filters_are_parameterized(self, clickhouse_service, mock_clickhouse_client):
        mock_clickhouse_client.query.return_value = MagicMock(result_rows=[])
        clickhouse_service.query_processed(start_time=0, end_time=9999999999, dnn="x' OR 1=1 --")
        query = mock_clickhouse_client.query.call_args[0][0]
        assert "AND dnn = {dnn:String}" in query
        assert "OR 1=1" not in query
        assert "AND event =" not in query

    @pytest.mark.parametrize("names", [c for n in range(5) for c in combinations(FILTERS, n)])
    def test_any_filter_combination(self, clickhouse_service, mock_clickhouse_client, names):
        mock_clickhouse_client.query.return_value = MagicMock(result_rows=[])
        clickhouse_service.query_processed(start_time=0, end_time=9999999999, **{n: FILTERS[n] for n in names})

        query = mock_clickhouse_client.query.call_args[0][0]
        params = mock_clickhouse_client.query.call_args[1]["parameters"]
        for name, value in FILTERS.items():
            assert (f"AND {name} = {{{name}:String}}" in query) == (name in names)
            assert params.get(name) == (value if name in names else None)

    @pytest.mark.parametrize("value", ["0", "-10", "15", "abc"])
    def test_invalid_slide_interval(self, value):
        with pytest.raises(ValueError):
            parse_slide_interval(value)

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
