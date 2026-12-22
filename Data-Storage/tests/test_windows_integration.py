"""Runs the window query on a real ClickHouse with sql/ applied.

CLICKHOUSE_INTEGRATION=1 CLICKHOUSE_HOST=localhost CLICKHOUSE_PORT=8123 CLICKHOUSE_PASSWORD=... uv run pytest
"""

import os
import random
import time
import uuid
from datetime import timezone
from statistics import mean, stdev
from unittest.mock import patch

import pytest

from src.services.clickhouse import ClickHouseService

pytestmark = pytest.mark.skipif(
    os.getenv("CLICKHOUSE_INTEGRATION") != "1", reason="needs a real ClickHouse"
)

BASE = (int(time.time()) - 7200) // 600 * 600


@pytest.fixture(scope="module")
def service():
    service = ClickHouseService(pool_size=2)
    service.connect()
    return service


@pytest.fixture(scope="module")
def samples(service):
    """10 minutes of random samples with a gap. Each block is written again later with fewer samples."""
    rng = random.Random(1)
    dnn = f"test-{uuid.uuid4()}"
    data = [(BASE + s, rng.uniform(0, 100)) for s in range(600) if not 200 <= s < 330]
    rows = []
    for start in range(BASE, BASE + 600, 10):
        values = [v for ts, v in data if start <= ts < start + 10]
        for n, computed_at in ((len(values), start + 10), (1, start + 20)):
            part = values[:n]
            if part:
                rows.append([
                    start, "1", "000001", dnn, "PERF_DATA", len(part), {"x": len(part)}, {"x": sum(part)},
                    {"x": sum(v * v for v in part)}, {"x": min(part)}, {"x": max(part)}, False, computed_at,
                ])
    with service._get_client() as client:
        client.insert("analytics.blocks_10s", rows)
        yield dnn, data
        client.command("DELETE FROM analytics.blocks_10s WHERE dnn = {dnn:String}", parameters={"dnn": dnn})


@pytest.mark.parametrize("window, step", [(60, 20), (60, 60), (10, 10), (50, 20), (300, 20)])
def test_windows_match_direct_calculation(service, samples, window, step):
    dnn, data = samples
    expected = {}
    for end in range(BASE, BASE + 601, 10):
        values = [v for ts, v in data if end - window <= ts < end]
        if end % step == 0 and end - window >= BASE and values:
            expected[end] = values

    with patch("src.services.clickhouse.SLIDE_INTERVAL", step):
        rows = service.query_processed(BASE, BASE + 600, dnn=dnn, window_duration_seconds=window, limit=1000)

    ends = [int(r["window_end_time"].replace(tzinfo=timezone.utc).timestamp()) for r in rows]
    assert ends == sorted(expected, reverse=True)
    for end, row in zip(ends, rows):
        values = expected[end]
        assert row["sample_count"] == row["x_count"] == len(values)
        assert row["x_mean"] == pytest.approx(mean(values))
        assert row["x_std"] == pytest.approx(stdev(values), abs=1e-6)
        assert (row["x_min"], row["x_max"]) == (min(values), max(values))


def test_pages_cover_everything_once(service, samples):
    dnn, _ = samples
    everything = service.query_processed(BASE, BASE + 600, dnn=dnn, limit=1000)
    pages = [service.query_processed(BASE, BASE + 600, dnn=dnn, limit=7, offset=o) for o in range(0, 42, 7)]
    assert [row for page in pages for row in page] == everything


def test_no_data_returns_empty(service):
    assert service.query_processed(BASE, BASE + 600, dnn="does-not-exist") == []
