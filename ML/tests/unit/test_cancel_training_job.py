"""Tests that cancelling a job leaves its model in a trainable state."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from src.db.anomaly_model_config import AnomalyModelConfigDB
from src.db.anomaly_training_job import AnomalyTrainingJobDB
from src.db.model_config import ModelConfigDB
from src.db.training_job import TrainingJobDB
from src.services.anomaly_training_service import AnomalyTrainingService
from src.services.training_service import TrainingService


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    for table in (ModelConfigDB, TrainingJobDB, AnomalyModelConfigDB, AnomalyTrainingJobDB):
        table.__table__.create(engine)
    return engine


@pytest.fixture
def db(engine):
    with Session(engine) as session:
        yield session


def _forecast(db):
    db.add(
        ModelConfigDB(
            model_id="m1", name="m1", architecture="lstm", input_fields=["a"],
            output_fields=["b"], window_duration_seconds=60, lookback_steps=5,
            forecast_steps=1, hidden_size=32, event_type="PERF_DATA", is_training=True,
            created_at=datetime.now(),
        )
    )
    return TrainingService(MagicMock(), MagicMock(), MagicMock(), db), ModelConfigDB, TrainingJobDB


def _anomaly(db):
    db.add(
        AnomalyModelConfigDB(
            model_id="m1", name="m1", input_fields=["a"], window_duration_seconds=60,
            hidden_size=32, threshold_percentile=95.0, event_type="PERF_DATA", is_training=True,
            created_at=datetime.now(),
        )
    )
    service = AnomalyTrainingService.__new__(AnomalyTrainingService)
    service.db = db
    return service, AnomalyModelConfigDB, AnomalyTrainingJobDB


@pytest.mark.parametrize("setup", [_forecast, _anomaly])
@pytest.mark.parametrize(
    ("status", "still_locked"),
    [
        ("queued", False),  # no worker will ever pick it up, so cancelling must unlock
        ("running", True),  # the worker unlocks it when it stops
    ],
)
def test_cancel_unlocks_model_only_if_job_never_started(db, setup, status, still_locked):
    service, config_table, job_table = setup(db)
    db.add(
        job_table(
            job_id="j1", model_id="m1", status=status, lookback_seconds=60,
            created_at=datetime.now(),
        )
    )
    db.commit()

    with patch("src.services.kube_training.get_kube_training_service", return_value=None):
        service.cancel_job("j1")

    assert db.get(job_table, "j1").status == "cancelled"
    assert db.get(config_table, "m1").is_training is still_locked


class _SlowModel:
    """Trains until told to stop. The user cancels after the first epoch.

    Like the built-in architectures, it ignores any Exception from the callback.
    """

    def __init__(self, engine, job_table):
        self.engine = engine
        self.job_table = job_table
        self.epochs_run = 0

    def train(self, *args, status_callback, **kwargs):
        for epoch in range(5):
            self.epochs_run += 1
            try:
                status_callback(epoch, 5, 0.1)
            except Exception:
                pass
            if epoch == 0:
                with Session(self.engine) as other_session:
                    other_session.get(self.job_table, "j1").status = "cancelled"
                    other_session.commit()
        return 0.1


def _add_queued_job(db, job_table):
    db.add(
        job_table(
            job_id="j1", model_id="m1", status="queued", lookback_seconds=60,
            created_at=datetime.now(),
        )
    )
    db.commit()


def _assert_stopped(engine, model, config_table, job_table):
    assert model.epochs_run == 2
    with Session(engine) as fresh:
        assert fresh.get(job_table, "j1").status == "cancelled"
        assert fresh.get(config_table, "m1").is_training is False


async def test_cancelling_running_forecast_job_stops_training(engine, db):
    service, config_table, job_table = _forecast(db)
    _add_queued_job(db, job_table)
    model = _SlowModel(engine, job_table)

    async def train(job_id, **kwargs):
        data = np.zeros((4, 2, 1))
        return service._train_pytorch_model(model, data, data, job_id=job_id)

    with (
        patch.object(service, "_train_and_log", train),
        patch("src.services.training_service.mlflow"),
    ):
        await service.execute_training("j1")

    _assert_stopped(engine, model, config_table, job_table)


async def test_cancelling_running_anomaly_job_stops_training(engine, db):
    service, config_table, job_table = _anomaly(db)
    _add_queued_job(db, job_table)
    model = _SlowModel(engine, job_table)
    model.public_key = model.decrypt = None
    service.anomaly_config_service = MagicMock()
    service.anomaly_config_service.config_from_db.return_value = MagicMock(input_fields=["a"])

    with (
        patch("src.services.anomaly_training_service.Autoencoder", return_value=model),
        patch("src.services.anomaly_training_service.mlflow") as mlflow,
        patch("src.services.anomaly_training_service.np.savez"),
        patch("src.services.anomaly_training_service.extract_fields", return_value=([[1.0], [2.0]], [])),
        patch.object(service, "_fetch_training_data", AsyncMock(return_value=[{"a": 1.0}])),
        patch.object(service, "_group_by_slice", return_value={"s": [{"a": 1.0}]}),
        patch.object(service, "_contamination_filter", lambda _id, _cfg, x: x),
    ):
        mlflow.start_run.return_value.__enter__.return_value.info.run_id = "run-1"
        mlflow.start_run.return_value.__exit__.return_value = False
        await service.execute_training("j1")

    _assert_stopped(engine, model, config_table, job_table)
