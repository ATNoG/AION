import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

from src.core.config import settings
from src.services.decision_pipeline import DecisionPipeline


def _pipeline():
    js = MagicMock()
    js.publish = AsyncMock()
    runtime = MagicMock()
    runtime.decisions = []
    return DecisionPipeline(js, MagicMock(), runtime), js


def test_publish_decision_goes_to_output_subject():
    pipeline, js = _pipeline()
    asyncio.run(
        pipeline._publish_decision({"event": "e"}, {"results": [1]}, {"decisions": ["d1"]}, "ts")
    )
    subject, payload = js.publish.call_args[0]
    assert subject == settings.NATS_OUTPUT_SUBJECT == "aion.decisions"
    message = json.loads(payload)
    assert message["compression"] == "gzip"
    assert message["timestamp"] == "ts"


def test_on_message_takes_raw_bytes_and_schedules_processing():
    pipeline, _ = _pipeline()
    pipeline._process = AsyncMock()

    async def main():
        pipeline.on_message(json.dumps({"tags": {"event": "e"}, "results": [1]}).encode())
        await asyncio.sleep(0)  # let the scheduled task run

    asyncio.run(main())
    pipeline._process.assert_awaited_once()


def test_on_message_drops_malformed_body_without_raising():
    pipeline, _ = _pipeline()
    pipeline._process = AsyncMock()
    pipeline.on_message(b"not json")  # raising would make the broker retry it
    pipeline._process.assert_not_called()
