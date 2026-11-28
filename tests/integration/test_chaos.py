"""Faults injected into a running simulation produce their intended symptoms."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import timedelta
from pathlib import Path

import pyarrow.compute as pc
import pytest

from datasentinel.contracts import RunStatus
from datasentinel.core.config import Settings
from datasentinel.simulation.chaos import (
    BadTransformation,
    ChaosEngine,
    Fault,
    InvalidValues,
    SchemaDrift,
    StuckPartition,
    TaskCrash,
    VolumeDrop,
)
from datasentinel.simulation.enterprise import EnterpriseConfig
from datasentinel.simulation.ground_truth import GroundTruthStore
from datasentinel.simulation.runner import Simulation
from tests.conftest import T0

HOURS = 6
WINDOW = (T0 + timedelta(hours=2), T0 + timedelta(hours=4))


class Harness:
    def __init__(self, tmp: Path, faults: Sequence[Fault], seed: int = 5) -> None:
        config = EnterpriseConfig(seed=seed, start=T0, customers=200, products=30, base_orders_per_hour=60)
        self.sim = Simulation(Settings(data_dir=tmp / "ops"), config)
        self.truth = GroundTruthStore(tmp / "truth" / "faults.db")
        self.engine = ChaosEngine(faults, "test")
        self.engine.record(self.truth, self.sim.declared_lineage())
        self.sim.enterprise.transforms.append(self.engine.transform)
        self.sim.orchestrator.hooks.append(self.engine)

    def metric(self, entity: str, metric: str) -> list[float]:
        return [p.value for p in self.sim.store.metrics(entity, metric)]

    def close(self) -> None:
        self.sim.close()
        self.truth.close()


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    holder: list[Harness] = []

    def make(faults: Sequence[Fault], seed: int = 5) -> Harness:
        h = Harness(tmp_path / str(len(holder)), faults, seed)
        holder.append(h)
        return h

    yield make  # type: ignore[misc]
    for h in holder:
        h.close()


def in_window(values: list[float]) -> list[float]:
    # Metric i is timestamped at the end of hour i, so hours 2 and 3 are indexes 2 and 3.
    return values[2:4]


def test_schema_drift_sends_records_to_the_dlq(harness) -> None:  # type: ignore[no-untyped-def]
    h = harness([SchemaDrift("sd", *WINDOW, topic="orders")])
    h.sim.run(HOURS)
    dlq = h.metric("bronze.orders_raw", "dlq_rate")
    assert max(in_window(dlq)) > 0.9
    assert dlq[0] == dlq[1] == 0.0
    assert dlq[-1] == 0.0  # recovers once the producer is fixed


def test_invalid_values_are_quarantined_in_silver(harness) -> None:  # type: ignore[no-untyped-def]
    h = harness(
        [InvalidValues("iv", *WINDOW, severity=0.5, topic="orders", field_name="currency", value="JPY")]
    )
    h.sim.run(HOURS)
    rates = h.metric("silver.orders", "quarantine_rate")
    assert 0.3 < max(in_window(rates)) < 0.7
    assert rates[0] == 0.0
    quarantined = h.sim.lakehouse.read("silver.orders_quarantine")
    assert quarantined.num_rows > 0
    assert all("currency not in accepted" in r for r in quarantined.column("reasons").to_pylist())


def test_outage_drops_volume_and_breaks_freshness(harness) -> None:  # type: ignore[no-untyped-def]
    h = harness([VolumeDrop("out", *WINDOW, severity=1.0, topic="payments")])
    h.sim.run(HOURS)
    polled = h.metric("bronze.payments_raw", "records_polled")
    assert in_window(polled) == [0.0, 0.0]
    assert min(polled[:2]) > 0
    freshness = h.metric("silver.payments", "rule.payments_fresh")
    assert freshness[3] > freshness[1] + 60  # minutes since the newest payment keeps growing


def test_permanent_crash_blocks_downstream_and_catches_up(harness) -> None:  # type: ignore[no-untyped-def]
    h = harness([TaskCrash("crash", *WINDOW, task_id="silver_orders", permanent=True)])
    h.sim.run(HOURS)
    runs = h.sim.store.runs(task_id="gold_daily_revenue")
    statuses = [r.status for r in runs]
    assert statuses.count(RunStatus.UPSTREAM_FAILED) == 2
    # Pipeline faults act on runs that execute inside the window; a run executes at its interval end,
    # so hours 1 and 2 crashed and hour 3 is the first success. It reads the whole backlog.
    reads = {p.ts: p.value for p in h.sim.store.metrics("silver.orders", "bronze_rows_read")}
    hour = lambda i: T0 + timedelta(hours=i + 1)  # noqa: E731
    assert hour(1) not in reads
    assert hour(2) not in reads
    assert reads[hour(3)] > 2 * reads[hour(0)]


def test_bad_transformation_shows_in_committed_profile_not_input_profile(harness) -> None:  # type: ignore[no-untyped-def]
    clean = harness([], seed=8)
    clean.sim.run(HOURS)
    bad = harness([BadTransformation("bt", *WINDOW, task_id="silver_orders", lakehouse=None)], seed=8)
    bad.engine.faults[0] = BadTransformation(
        "bt", *WINDOW, task_id="silver_orders", lakehouse=bad.sim.lakehouse
    )
    bad.sim.run(HOURS)
    # The input profile (rows read from bronze) is identical in both runs; the committed rows are not.
    assert bad.metric("bronze.orders_raw", "profile.mean.unit_price") == clean.metric(
        "bronze.orders_raw", "profile.mean.unit_price"
    )
    stored_bad = bad.metric("silver.orders", "profile.mean.unit_price")
    stored_clean = clean.metric("silver.orders", "profile.mean.unit_price")
    assert stored_bad[:1] == pytest.approx(stored_clean[:1])
    assert max(b / c for b, c in zip(stored_bad, stored_clean, strict=True)) > 5
    per_unit = lambda s: s.metric("gold.daily_revenue", "revenue_per_unit")  # noqa: E731
    assert max(b / c for b, c in zip(per_unit(bad), per_unit(clean), strict=True)) > 2
    revenue = lambda s: pc.sum(s.sim.lakehouse.read("gold.daily_revenue").column("gross_revenue_sgd")).as_py()  # noqa: E731
    assert revenue(bad) > 2 * revenue(clean)


def test_stuck_partition_builds_lag_then_catches_up(harness) -> None:  # type: ignore[no-untyped-def]
    h = harness([], seed=8)
    h.engine.faults.append(
        StuckPartition(
            "sp", *WINDOW, task_id="ingest_orders", partition=1, ingestion=h.sim.pipelines.ingestion["orders"]
        )
    )
    h.sim.run(HOURS)
    lag = h.metric("bronze.orders_raw", "consumer_lag")
    assert lag[0] == 0
    assert lag[2] > lag[1] > 0  # partition 1 waits while the others flow
    assert lag[-1] == 0  # resumed after the window: the backlog was consumed
    polled = h.metric("bronze.orders_raw", "records_polled")
    assert polled[3] > max(polled[1:3])  # catch-up batch
    assert h.sim.pipelines.ingestion["orders"].paused == set()


def test_ground_truth_records_root_cause_and_blast_radius(harness) -> None:  # type: ignore[no-untyped-def]
    h = harness(
        [VolumeDrop("vd", *WINDOW, topic="orders"), TaskCrash("tc", *WINDOW, task_id="gold_shipment_sla")]
    )
    records = {r.fault_id: r for r in h.truth.faults()}
    assert records["vd"].root_cause == "topic:orders"
    assert "gold.daily_revenue" in records["vd"].affected_nodes
    assert "dashboard:revenue" in records["vd"].affected_consumers
    assert "gold.inventory_position" not in records["vd"].affected_nodes
    assert records["tc"].affected_consumers == ("dashboard:logistics",)
    assert records["tc"].valid_recoveries == ("retry_task", "rerun_downstream")


def test_faulted_runs_are_reproducible(harness) -> None:  # type: ignore[no-untyped-def]
    tables = []
    for _ in range(2):
        h = harness([InvalidValues("iv", *WINDOW, severity=0.4, topic="orders")], seed=13)
        h.sim.run(5)
        tables.append(
            h.sim.lakehouse.read("silver.orders_quarantine").sort_by("_event_id").column("_event_id")
        )
    assert tables[0].equals(tables[1])
    assert len(tables[0]) > 0
