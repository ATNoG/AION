import base64
import gzip
import json
import logging
import pytest
from unittest.mock import MagicMock, patch, AsyncMock


@pytest.fixture
def mock_influx_sink():
    with patch("src.sink.InfluxSink") as mock:
        instance = mock.return_value
        instance.write_batch = MagicMock(return_value=True)
        yield instance


@pytest.fixture
def mock_clickhouse_sink():
    with patch("src.sink.ClickHouseSink") as mock:
        instance = mock.return_value
        instance.write_batch = MagicMock(return_value=True)
        yield instance


@pytest.fixture
def manager(mock_influx_sink, mock_clickhouse_sink):
    from src.sink import NatsSinkManager
    m = NatsSinkManager("nats://localhost:4222")
    m.influx_sink = mock_influx_sink
    m.clickhouse_sink = mock_clickhouse_sink
    return m


class TestNatsSinkManagerInit:
    def test_defaults(self, mock_influx_sink, mock_clickhouse_sink):
        from src.sink import NatsSinkManager
        m = NatsSinkManager("nats://host:4222")
        assert m.nats_url == "nats://host:4222"
        assert m.durable == "data-storage"
        assert m._nc is None


class TestOnMessageRaw:
    def test_single_record_buffered(self, manager, mock_influx_sink):
        payload = json.dumps({"timestamp": "2024-01-01T00:00:00Z", "datarate": 100}).encode()
        manager._on_message("aion.raw", payload)
        manager._flush_influx()
        mock_influx_sink.write_batch.assert_called_once()
        batch = mock_influx_sink.write_batch.call_args[0][0]
        assert len(batch) == 1
        assert batch[0]["datarate"] == 100

    def test_list_payload(self, manager, mock_influx_sink):
        payload = json.dumps([{"v": 1}, {"v": 2}]).encode()
        manager._on_message("aion.raw", payload)
        manager._flush_influx()
        batch = mock_influx_sink.write_batch.call_args[0][0]
        assert len(batch) == 2

    def test_bad_json_does_not_raise(self, manager):
        # bad JSON is logged and acked (no exception)
        manager._on_message("aion.raw", b"not json")

    def test_multiple_messages_batched(self, manager, mock_influx_sink):
        for i in range(3):
            manager._on_message("aion.raw", json.dumps({"v": i}).encode())
        manager._flush_influx()
        batch = mock_influx_sink.write_batch.call_args[0][0]
        assert len(batch) == 3


class TestOnMessageProcessed:
    def test_routes_to_clickhouse(self, manager, mock_clickhouse_sink):
        payload = json.dumps({"id": 1, "val": 42.5}).encode()
        manager._on_message("aion.processed", payload)
        manager._flush_ch()
        batch = mock_clickhouse_sink.write_batch.call_args[0][0]
        assert batch[0]["val"] == 42.5

    def test_write_failure_logged(self, manager, mock_clickhouse_sink):
        mock_clickhouse_sink.write_batch.return_value = False
        manager._on_message("aion.processed", json.dumps({"id": 1}).encode())
        manager._flush_ch()
        mock_clickhouse_sink.write_batch.assert_called_once()


class TestOnMessageDecisions:
    def _make_decision_payload(self, cell_id="cell-1", timestamp="2024-01-01T00:00:00Z"):
        inner = json.dumps({"cell_id": cell_id, "timestamp": timestamp})
        compressed = gzip.compress(inner.encode())
        encoded = base64.b64encode(compressed).decode()
        return json.dumps({"compression": "gzip", "data": encoded}).encode()

    def test_valid_decision_stored(self, manager):
        mock_ch_service = MagicMock()
        with patch("src.services.databases.ClickHouse") as mock_ch:
            mock_ch.get_service.return_value = mock_ch_service
            manager._on_message("aion.decisions", self._make_decision_payload())
        mock_ch_service.write_decision.assert_called_once()
        call_kwargs = mock_ch_service.write_decision.call_args[1]
        assert call_kwargs["cell_id"] == "cell-1"

    def test_missing_compression_field_logged(self, manager):
        # no exception raised, just logged
        manager._on_message("aion.decisions", json.dumps({"data": "abc"}).encode())

    def test_unsupported_compression_logged(self, manager):
        payload = json.dumps({"compression": "zstd", "data": "abc"}).encode()
        manager._on_message("aion.decisions", payload)


class TestOnMessageUnknownSubject:
    def test_unknown_subject_logged(self, manager):
        manager._on_message("aion.unknown", json.dumps({"x": 1}).encode())


class TestAckSemantics:
    """Ack-after-buffer: handler returns normally so aion_broker acks immediately
    after the record is in the buffer (before flush). Same risk as Kafka auto-commit."""

    def test_handler_returns_none_on_success(self, manager):
        result = manager._on_message("aion.raw", json.dumps({"v": 1}).encode())
        # aion_broker checks: if handler returns (not raises) → ack
        assert result is None

    def test_handler_returns_none_on_bad_json(self, manager):
        result = manager._on_message("aion.raw", b"bad")
        assert result is None
