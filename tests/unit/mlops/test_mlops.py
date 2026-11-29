from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import sqlalchemy as sa

from datasentinel.detection import AlertEngine, Series
from datasentinel.evaluation.challenger import paired_diff_ci
from datasentinel.mlops import MLOpsStore, ModelRegistry, Stage, Tracker, drift_report, psi
from tests.conftest import T0

INDEX = pd.date_range(T0, periods=24 * 28, freq="h", tz="UTC")
# postgresql+psycopg://datasentinel:datasentinel-dev@localhost:55432 with the Compose stack up.
PG = os.environ.get("DS_TEST_PG")


def seasonal(seed: int, shift_from: int | None = None, factor: float = 1.0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    hours = np.arange(len(INDEX)) % 24
    values = 100 + 40 * np.sin(2 * np.pi * hours / 24) + rng.normal(0, 3, len(INDEX))
    if shift_from is not None:
        values[shift_from:] *= factor
    return values


def fitted(series: list[Series], **kwargs: object) -> AlertEngine:
    engine = AlertEngine(("seasonal_robust_z",), calibration_end=INDEX[24 * 14].to_pydatetime(), **kwargs)  # type: ignore[arg-type]
    engine.fit(engine.score(series))
    return engine


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres", marks=pytest.mark.skipif(not PG, reason="set DS_TEST_PG to test PostgreSQL")
        ),
    ]
)
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[MLOpsStore]:
    if request.param == "sqlite":
        s = MLOpsStore(tmp_path / "mlops.db")
        yield s
        s.close()
        return
    # A fresh database per test, so runs and model versions never leak between tests.
    name = f"mlops_{uuid.uuid4().hex[:8]}"
    admin = sa.create_engine(f"{PG}/datasentinel", isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    s = MLOpsStore(f"{PG}/{name}")
    try:
        yield s
    finally:
        s.close()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()


def test_saved_engine_alerts_exactly_like_the_original() -> None:
    series = [Series("silver.orders", f"m{i}", INDEX, seasonal(i, 24 * 20, 0.5)) for i in range(5)]
    original = fitted(series, incidents_per_day=0.2)
    restored = AlertEngine.from_state(original.state())
    assert restored.multiplier == original.multiplier
    assert [a.alert_id for a in restored.alerts(restored.score(series))] == [
        a.alert_id for a in original.alerts(original.score(series))
    ]


def test_registry_promotion_is_attributed_single_champion_and_reversible(store: MLOpsStore) -> None:
    registry = ModelRegistry(store)
    v1 = registry.register("detector", {"t": 1})
    v2 = registry.register("detector", {"t": 2})
    assert (v1.version, v2.version, v1.stage) == (1, 2, Stage.CANDIDATE)
    with pytest.raises(ValueError, match="evidence"):
        registry.promote("detector", 1, actor="ana", reason="first", evidence={})
    with pytest.raises(ValueError, match="actor"):
        registry.promote("detector", 1, actor=" ", reason="first", evidence={"run": "r"})
    registry.promote("detector", 1, actor="ana", reason="first", evidence={"run": "r1"})
    registry.promote("detector", 2, actor="ana", reason="better", evidence={"run": "r2"})
    assert registry.champion("detector").version == 2  # type: ignore[union-attr]
    assert registry.get("detector", 1).stage is Stage.ARCHIVED
    registry.promote("detector", 1, actor="bo", reason="v2 regressed", evidence={"run": "r3"})  # rollback
    assert registry.champion("detector").version == 1  # type: ignore[union-attr]
    stages = [(h["version"], h["stage"], h["actor"]) for h in registry.history("detector")]
    assert stages[-2:] == [(2, "archived", "bo"), (1, "champion", "bo")]
    for sql in ("DELETE FROM transitions", "UPDATE transitions SET actor = 'mallory'"):
        with pytest.raises(sa.exc.DBAPIError, match="append-only"), store.tx() as conn:
            conn.execute(sql)
    assert len(registry.history("detector")) == len(stages)
    # Reopening the same database finds the same registry (a replaced API pod, in Kubernetes).
    reopened = MLOpsStore(store.path if store.path is not None else store.url)
    try:
        assert ModelRegistry(reopened).champion("detector").version == 1  # type: ignore[union-attr]
    finally:
        reopened.close()
    with pytest.raises(KeyError):
        registry.get("detector", 9)


def test_tracker_records_params_metrics_code_and_failures(store: MLOpsStore) -> None:
    tracker = Tracker(store)
    with tracker.run("exp", "ok", {"a": 1}, {"data": "d"}) as run:
        run.log_metrics(recall=0.9)
    with pytest.raises(RuntimeError), tracker.run("exp", "boom", {}, {}):
        raise RuntimeError("x")
    runs = tracker.runs("exp")
    assert [(r["name"], r["status"]) for r in runs] == [("ok", "finished"), ("boom", "failed")]
    assert runs[0]["metrics"] == {"recall": 0.9}
    assert runs[0]["params"] == {"a": 1}
    assert "package" in runs[0]["code"]


def test_psi_is_near_zero_for_the_same_distribution_and_large_for_a_shift() -> None:
    rng = np.random.default_rng(0)
    ref = rng.normal(0, 1, 2000)
    assert psi(ref, rng.normal(0, 1, 500)) < 0.05
    assert psi(ref, rng.normal(1.5, 1, 500)) > 0.25
    assert np.isnan(psi(ref[:3], ref))
    assert psi(np.ones(50), np.ones(10)) == 0.0


def test_drift_report_flags_a_shifted_platform() -> None:
    stable = [Series("silver.orders", f"m{i}", INDEX, seasonal(i)) for i in range(6)]
    shifted = [Series("silver.orders", f"m{i}", INDEX, seasonal(i, 24 * 21, 3.0)) for i in range(6)]
    engine = fitted(stable)
    calm = drift_report(engine, stable)
    moved = drift_report(AlertEngine.from_state(engine.state()), shifted)
    assert calm["input"]["levels"].get("major", 0) == 0
    assert moved["input"]["levels"]["major"] == 6
    assert moved["recommendation"] == "recalibrate"
    assert moved["window"]["days"] == 7


def test_paired_difference_interval() -> None:
    mean, lo, hi = paired_diff_ci([1, 1, 0, 1, 0, 1], [1, 1, 1, 1, 0, 1])
    assert mean == pytest.approx(1 / 6)
    assert lo <= mean <= hi
    assert paired_diff_ci([1.0, 0.0], [1.0, 0.0])[1:] == (0.0, 0.0)
    with pytest.raises(ValueError, match="same length"):
        paired_diff_ci([1.0], [1.0, 0.0])


def test_every_evaluated_config_becomes_a_tracked_run(tmp_path: Path) -> None:
    from argparse import Namespace  # noqa: PLC0415

    from datasentinel.cli.main import _track_evaluation  # noqa: PLC0415

    entry = {"detectors": ["a"], "min_votes": 1, "per_series_thresholds": True, "recall": 0.5}
    result = {
        "data_dir": "d",
        "series": 3,
        "calibration_end": "c",
        "eval_end": "e",
        "faults_in_eval": 2,
        "results": [{"config": "x", **entry}, {"config": "y", **entry, "incidents_per_day_budget": 0.1}],
    }
    _track_evaluation(tmp_path / "t.db", Namespace(truth="t"), result)
    store = MLOpsStore(tmp_path / "t.db")
    try:
        runs = Tracker(store).runs("detection-evaluation")
    finally:
        store.close()
    assert [r["name"] for r in runs] == ["x", "y"]
    assert runs[1]["params"]["incidents_per_day_budget"] == 0.1
    assert runs[0]["metrics"] == {"recall": 0.5}
    assert runs[0]["data"]["truth"] == "t"
