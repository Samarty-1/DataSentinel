"""Source → bronze → silver → gold, under simulated time."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pytest

from datasentinel.contracts import RunStatus
from datasentinel.core.config import Settings
from datasentinel.eventlog import SeekTo
from datasentinel.pipelines.gold import FX_TO_SGD
from datasentinel.simulation.enterprise import EnterpriseConfig
from datasentinel.simulation.runner import Simulation
from tests.conftest import T0

HOURS = 30  # crosses a day boundary


def make(tmp: Path, seed: int = 7) -> Simulation:
    config = EnterpriseConfig(seed=seed, start=T0, customers=300, products=40, base_orders_per_hour=40)
    return Simulation(Settings(data_dir=tmp), config)


@pytest.fixture(scope="module")
def sim(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Simulation]:
    simulation = make(tmp_path_factory.mktemp("e2e"))
    simulation.run(HOURS)
    yield simulation
    simulation.close()


def published_orders(sim: Simulation) -> pa.Table:
    records = sim.event_log.poll("audit", "orders", 10**6)
    payloads = [json.loads(r.value)["payload"] for r in records]
    return pa.Table.from_pylist(payloads)


def test_every_task_succeeded_every_hour(sim: Simulation) -> None:
    runs = sim.store.runs(dag_id="enterprise_hourly")
    assert {r.status for r in runs} == {RunStatus.SUCCESS}
    assert len(runs) == HOURS * len(sim.pipelines.dag.tasks)


def test_silver_orders_match_what_was_published(sim: Simulation) -> None:
    source = published_orders(sim)
    silver = sim.lakehouse.read("silver.orders")
    assert silver.num_rows == len(set(source.column("order_id").to_pylist()))
    assert sim.lakehouse.read("silver.orders_quarantine").num_rows == 0


def test_gold_revenue_reconciles_with_source(sim: Simulation) -> None:
    source = published_orders(sim)
    con = duckdb.connect()
    con.register("src", source)
    con.register("fx", pa.table({"currency": list(FX_TO_SGD), "rate": list(FX_TO_SGD.values())}))
    expected = con.sql(
        "SELECT sum(quantity * unit_price * rate) FROM src JOIN fx USING (currency) WHERE status = 'placed'"
    ).fetchall()[0][0]
    gold = sim.lakehouse.read("gold.daily_revenue")
    actual = pc.sum(gold.column("gross_revenue_sgd")).as_py()
    assert actual == pytest.approx(expected, rel=1e-9)


def test_shipments_keep_only_latest_status(sim: Simulation) -> None:
    silver = sim.lakehouse.read("silver.shipments")
    ids = silver.column("shipment_id").to_pylist()
    assert len(ids) == len(set(ids))
    assert set(silver.column("status").to_pylist()) <= {"created", "in_transit", "delivered"}


def test_metrics_were_recorded_for_each_silver_table(sim: Simulation) -> None:
    keys = set(sim.store.series_keys())
    for entity in ("silver.orders", "silver.payments", "silver.inventory", "silver.shipments"):
        assert (entity, "rows_valid") in keys
    points = sim.store.metrics("silver.orders", "rows_valid")
    assert len(points) == HOURS


def test_replay_from_earliest_leaves_silver_unchanged(tmp_path: Path) -> None:
    sim = make(tmp_path)
    try:
        sim.run(8)
        before = sim.lakehouse.read("silver.orders").sort_by("order_id")
        job = sim.pipelines.ingestion["orders"]
        sim.event_log.seek(job.group, "orders", SeekTo.EARLIEST)
        sim.store.set_checkpoint("silver:silver.orders", {}, sim.now)  # silver re-reads all of bronze
        sim.run(1)
        after = sim.lakehouse.read("silver.orders").sort_by("order_id")
        bronze_ids = sim.lakehouse.read("bronze.orders_raw").column("event_id").to_pylist()
        assert len(bronze_ids) > len(set(bronze_ids))  # bronze holds the redelivered duplicates
        new_hour = after.num_rows - before.num_rows
        assert new_hour >= 0
        assert before.column("order_id").to_pylist() == [
            o for o in after.column("order_id").to_pylist() if o in set(before.column("order_id").to_pylist())
        ]
    finally:
        sim.close()


def test_same_seed_gives_identical_gold(tmp_path: Path) -> None:
    tables = []
    for run in ("a", "b"):
        sim = make(tmp_path / run, seed=11)
        try:
            sim.run(6)
            tables.append(
                sim.lakehouse.read("gold.daily_revenue").sort_by(
                    [("event_date", "ascending"), ("channel", "ascending")]
                )
            )
        finally:
            sim.close()
    assert tables[0].equals(tables[1])
