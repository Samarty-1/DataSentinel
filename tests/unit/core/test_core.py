from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from datasentinel.contracts import MetricPoint, RawRecord, RunStatus, TaskRun
from datasentinel.core.clock import SimulatedClock, ensure_utc, floor_to
from datasentinel.core.config import Settings
from datasentinel.core.ids import IdFactory, stable_id
from datasentinel.core.metrics import Telemetry

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def test_simulated_clock_moves_forward_only() -> None:
    clock = SimulatedClock(T0)
    assert clock.advance(timedelta(hours=1)) == T0 + timedelta(hours=1)
    with pytest.raises(ValueError, match="backwards"):
        clock.advance(timedelta(seconds=-1))
    with pytest.raises(ValueError, match="cannot move clock back"):
        clock.set(T0)


def test_naive_datetimes_are_rejected_and_offsets_normalised() -> None:
    with pytest.raises(ValueError, match="naive"):
        ensure_utc(datetime(2026, 1, 1))  # noqa: DTZ001
    sgt = timezone(timedelta(hours=8))
    assert ensure_utc(datetime(2026, 1, 1, 8, tzinfo=sgt)) == T0


def test_floor_to_hour() -> None:
    assert floor_to(T0 + timedelta(minutes=59, seconds=59), timedelta(hours=1)) == T0


def test_seeded_ids_are_reproducible_and_distinct() -> None:
    a, b = IdFactory(seed=7), IdFactory(seed=7)
    ids_a = [a.new("ev_") for _ in range(100)]
    assert ids_a == [b.new("ev_") for _ in range(100)]
    assert len(set(ids_a)) == 100
    assert IdFactory(seed=8).new("ev_") != ids_a[0]


def test_stable_id_depends_on_all_parts() -> None:
    assert stable_id("orders", 1) == stable_id("orders", 1)
    assert stable_id("orders", 1) != stable_id("orders", 2)
    assert stable_id("a", "bc") != stable_id("ab", "c")


def test_settings_paths_live_under_data_dir(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    settings.ensure_dirs()
    assert settings.event_log_path.parent.is_dir()
    assert settings.warehouse_path.is_dir()
    assert settings.catalog_uri.startswith("sqlite:///")
    assert "ground" not in " ".join(str(v) for v in settings.model_dump().values())


def test_the_registry_lives_with_the_operational_database_in_the_standard_profile(tmp_path: Path) -> None:
    assert Settings(data_dir=tmp_path).mlops_target == tmp_path.resolve() / "mlops" / "mlops.db"
    pg = "postgresql+psycopg://u@db/ops"
    assert Settings(data_dir=tmp_path, operational_db=pg).mlops_target == pg
    own = "postgresql+psycopg://u@db/registry"
    assert Settings(data_dir=tmp_path, operational_db=pg, mlops_db=own).mlops_target == own


def test_contracts_reject_naive_and_extra_fields() -> None:
    with pytest.raises(ValueError, match="naive"):
        RawRecord(event_id="e", source="s", key="k", event_time=datetime(2026, 1, 1), payload={})  # noqa: DTZ001
    with pytest.raises(ValueError, match="Extra inputs"):
        MetricPoint(entity="t", metric="m", ts=T0, value=1.0, bogus=1)  # type: ignore[call-arg]


def test_task_run_duration() -> None:
    run = TaskRun(
        run_id="r",
        dag_id="d",
        task_id="t",
        interval_start=T0,
        interval_end=T0 + timedelta(hours=1),
        attempt=1,
        status=RunStatus.SUCCESS,
        started_at=T0,
        ended_at=T0 + timedelta(seconds=90),
    )
    assert run.duration_s == 90


def test_telemetry_registries_are_isolated() -> None:
    first, second = Telemetry(), Telemetry()
    first.counter("records_total", "records", ("source",)).labels(source="orders").inc(3)
    second.counter("records_total", "records", ("source",))
    assert b'datasentinel_records_total{source="orders"} 3.0' in first.exposition()
    assert b'source="orders"' not in second.exposition()
