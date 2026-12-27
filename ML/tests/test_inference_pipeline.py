"""Tests for the NATS inference pipeline."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.config import settings
from src.services.inference_pipeline import InferencePipeline


def _pipeline():
    js = MagicMock()
    js.publish = AsyncMock()
    anomaly_svc = MagicMock()
    anomaly_svc.anomaly_config_service.list_all.return_value = []
    inference_svc = MagicMock()
    inference_svc.mlflow_service.ml_config_service.list_all.return_value = []
    return InferencePipeline(js, anomaly_svc, inference_svc), js


def test_publish_goes_to_output_subject():
    pipeline, js = _pipeline()
    asyncio.run(pipeline._publish({"event": "e"}, [{"type": "forecast", "result": {}}]))
    subject, payload = js.publish.call_args[0]
    assert subject == settings.NATS_OUTPUT_SUBJECT == "aion.ml.results"
    parsed = json.loads(payload)
    assert "tags" in parsed and "results" in parsed and "timestamp" in parsed


def test_on_message_schedules_processing():
    pipeline, _ = _pipeline()
    pipeline._process = AsyncMock()

    async def main():
        pipeline.on_message(json.dumps({"tags": {"event": "PERF_DATA", "dnn": "internet"}}).encode())
        await asyncio.sleep(0)

    asyncio.run(main())
    pipeline._process.assert_awaited_once()


def test_on_message_drops_malformed_body_without_raising():
    pipeline, _ = _pipeline()
    pipeline._process = AsyncMock()
    pipeline.on_message(b"not json")  # raising would make broker nak and retry
    pipeline._process.assert_not_called()


def test_on_message_drops_non_dict_body():
    pipeline, _ = _pipeline()
    pipeline._process = AsyncMock()
    pipeline.on_message(json.dumps([1, 2, 3]).encode())
    pipeline._process.assert_not_called()


def test_on_message_skips_missing_tags():
    pipeline, _ = _pipeline()
    pipeline._process = AsyncMock()
    pipeline.on_message(json.dumps({"data": "no tags here"}).encode())
    pipeline._process.assert_not_called()


def test_on_message_debounces_same_tags():
    pipeline, _ = _pipeline()
    pipeline._process = AsyncMock()
    msg = json.dumps({"tags": {"event": "e", "dnn": "internet"}}).encode()

    async def main():
        pipeline.on_message(msg)
        pipeline.on_message(msg)  # same tags within debounce window
        await asyncio.sleep(0)

    asyncio.run(main())
    # Only one task scheduled despite two calls
    assert pipeline._process.await_count == 1
