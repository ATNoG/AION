"""Tests for the monitoring state that the background loop exposes through the API."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import main
from src.core import monitoring_state
from src.schemas.performance import FieldEvaluationResponse, ModelPerformance

FIELD = "latency_mean"


@pytest.fixture(autouse=True)
def clean_state():
    """Reset the shared in-memory state around each test."""
    stores = (
        monitoring_state._field_states,
        monitoring_state._field_jobs,
        monitoring_state._last_checked,
    )
    for store in stores:
        store.clear()
    yield
    for store in stores:
        store.clear()


@pytest.fixture
def client():
    return TestClient(main.app)


def _performance(score: float) -> ModelPerformance:
    return ModelPerformance(
        model_id="m1",
        model_name="model_1",
        architecture="lstm",
        latest_version=1,
        score=score,
        metric="rmse",
        is_best=True,
        evaluated_at=datetime.now(timezone.utc),
    )


def _service(score: float, degraded: bool, fields: list[str] | None = None) -> MagicMock:
    svc = MagicMock()
    svc.get_monitored_fields.return_value = fields or [f"PERF_DATA:{FIELD}"]
    svc.monitor_best_model = AsyncMock(return_value=_performance(score))
    svc.get_baseline_score.return_value = 1.0
    svc._score_is_worse.return_value = degraded
    svc.get_best_model.return_value = _performance(score)
    return svc


async def _run_one_cycle(svc: MagicMock, db: MagicMock | None = None) -> MagicMock:
    """Run the loop until its second sleep. Returns the retraining trigger mock."""
    with (
        patch.object(main.settings, "MONITORING_TRIGGER_MODE", "time"),
        patch("main.asyncio.sleep", AsyncMock(side_effect=[None, asyncio.CancelledError])),
        patch("src.db.database.SessionLocal", return_value=db or MagicMock()),
        patch("main._build_performance_service", return_value=svc),
        patch("main._build_training_service"),
        patch("main._trigger_field_retraining", return_value=["job-1"]) as trigger,
        patch("main.notification_center.notify", AsyncMock()),
        pytest.raises(asyncio.CancelledError),
    ):
        await main._monitoring_loop()
    return trigger


def _status(client: TestClient) -> dict:
    response = client.get(f"/v1/performance/{FIELD}/status")
    assert response.status_code == 200
    return response.json()


async def test_status_reports_retraining_and_jobs_after_degradation(client):
    await _run_one_cycle(_service(score=5.0, degraded=True))

    status = _status(client)
    assert status["state"] == "retraining"
    assert status["active_job_ids"] == ["job-1"]


@pytest.mark.parametrize("degraded", [False, True])
async def test_automatic_check_updates_last_checked(client, degraded):
    await _run_one_cycle(_service(score=1.0, degraded=degraded))

    assert _status(client)["last_checked_at"] is not None


async def test_status_reports_evaluating_when_jobs_finish(client):
    monitoring_state.set_field_state(FIELD, "retraining")
    monitoring_state.set_field_jobs(FIELD, ["job-1"])
    db = MagicMock()
    db.get.return_value = MagicMock(status="completed")

    await _run_one_cycle(_service(score=1.0, degraded=False), db)

    assert _status(client)["state"] == "evaluating"


async def test_automatic_evaluation_returns_to_monitoring(client):
    monitoring_state.set_field_state(FIELD, "evaluating")
    monitoring_state.set_field_jobs(FIELD, ["job-1"])
    svc = _service(score=1.0, degraded=False)
    svc.evaluate_field = AsyncMock(
        return_value=FieldEvaluationResponse(
            field_name=FIELD, models=[_performance(1.0)], best_model_id="m1"
        )
    )

    await _run_one_cycle(svc)

    status = _status(client)
    assert status["state"] == "monitoring"
    assert status["active_job_ids"] == []
    assert status["last_checked_at"] is not None


async def test_field_shared_by_two_events_is_checked_once():
    svc = _service(
        score=5.0, degraded=True, fields=[f"PERF_DATA:{FIELD}", f"UE_COMM:{FIELD}"]
    )

    trigger = await _run_one_cycle(svc)

    assert svc.monitor_best_model.await_count == 1
    assert trigger.call_count == 1


def test_manual_evaluation_does_not_end_automatic_retraining(client):
    from src.routers.v1.performance_router import get_performance_service

    monitoring_state.set_field_state(FIELD, "retraining")
    monitoring_state.set_field_jobs(FIELD, ["job-1"])
    svc = MagicMock()
    svc.evaluate_field = AsyncMock(
        return_value=FieldEvaluationResponse(field_name=FIELD, models=[], best_model_id=None)
    )
    main.app.dependency_overrides[get_performance_service] = lambda: svc
    try:
        assert client.post(f"/v1/performance/{FIELD}/evaluate").status_code == 200
    finally:
        main.app.dependency_overrides.clear()

    assert _status(client)["state"] == "retraining"
