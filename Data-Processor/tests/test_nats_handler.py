"""Tests for the NATS RAW-message handler (main.make_handler)."""
import json
from unittest.mock import MagicMock
from src.time_window_manager import TimeWindowManager
from src.empty_window_strategy import SkipStrategy
from main import make_handler



def make_record(ts=5, **metrics):
    return {
        "tags": {"snssai_sst": "1", "snssai_sd": "000001", "dnn": "internet"},
        "event": "PERF_DATA",
        "timestamp": ts,
        "metrics": metrics if metrics else {"thrputUl_mbps": 10.0},
    }


async def test_handler_ingests_list():
    results = []
    wm = TimeWindowManager(
        window_size=10,
        on_window_complete=lambda d: results.append(d),
        empty_window_strategy=SkipStrategy(),
    )
    wm.set_initial_watermark(0)

    handle = make_handler(wm)
    records = [make_record(ts=3), make_record(ts=7)]
    handle(json.dumps(records).encode())

    await wm.advance_watermark(10)
    assert len(results) == 1
    assert results[0]["sample_count"] == 2


async def test_handler_ingests_single_dict():
    results = []
    wm = TimeWindowManager(
        window_size=10,
        on_window_complete=lambda d: results.append(d),
        empty_window_strategy=SkipStrategy(),
    )
    wm.set_initial_watermark(0)

    handle = make_handler(wm)
    handle(json.dumps(make_record(ts=5)).encode())

    await wm.advance_watermark(10)
    assert len(results) == 1
    assert results[0]["sample_count"] == 1


def test_handler_swallows_bad_json():
    """Must not raise: raising would make the broker redeliver a message that can never succeed."""
    wm = MagicMock()
    make_handler(wm)(b"not json")
    wm.ingest.assert_not_called()


def test_handler_failure_midway_does_not_raise():
    """A raise would redeliver the whole batch and re-ingest the records before the failing one."""
    wm = MagicMock()
    wm.ingest.side_effect = [None, ValueError("bad record"), None]
    make_handler(wm)(json.dumps([make_record(ts=1), make_record(ts=2), make_record(ts=3)]).encode())
    assert wm.ingest.call_count == 2  # stopped at the bad record, same as the Kafka version
