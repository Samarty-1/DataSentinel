from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pyarrow as pa
import pytest

from datasentinel.contracts import MetricPoint
from datasentinel.contracts.data_contract import DataContract
from datasentinel.core.clock import SimulatedClock
from datasentinel.lakehouse import Lakehouse
from datasentinel.observability import SignalStatus, assess_health
from datasentinel.orchestration import TaskContext
from datasentinel.quality import QualityChecks, QualityRules, profile_batch
from datasentinel.storage import OperationalStore
from tests.conftest import T0

CONTRACTS = Path(__file__).resolve().parents[3] / "src" / "datasentinel" / "pipelines" / "contracts"
ORDERS = DataContract.load(CONTRACTS / "orders.yaml")


def orders_batch(n: int, *, null_customers: int = 0, channel: str = "web") -> pa.Table:
    rows = [
        {
            "order_id": f"o{i}",
            "customer_id": None if i < null_customers else f"c{i % 5}",
            "product_id": "p1",
            "quantity": 1 + i % 3,
            "unit_price": 10.0,
            "currency": "SGD",
            "channel": channel,
            "status": "placed",
            "order_ts": T0 + timedelta(minutes=i),
        }
        for i in range(n)
    ]
    schema = ORDERS.arrow_schema()
    schema = schema.set(schema.get_field_index("customer_id"), pa.field("customer_id", pa.string()))
    return pa.Table.from_pylist(rows, schema=schema)


def values(points: list[MetricPoint]) -> dict[str, float]:
    return {p.metric: p.value for p in points}


def test_profile_reports_nulls_numerics_and_shares() -> None:
    m = values(profile_batch("silver.orders", orders_batch(10, null_customers=2), ORDERS, T0))
    assert m["profile.rows"] == 10
    assert m["profile.null_rate.customer_id"] == pytest.approx(0.2)
    assert m["profile.mean.quantity"] == pytest.approx(1.9)
    assert m["profile.share.channel=web"] == 1.0
    assert m["profile.share.channel=app"] == 0.0
    assert "profile.distinct_ratio.order_id" not in m  # primary keys are always distinct


def test_profile_of_empty_batch_is_just_a_row_count() -> None:
    assert values(profile_batch("silver.orders", orders_batch(0), ORDERS, T0)) == {"profile.rows": 0}


def ctx_at(clock: SimulatedClock) -> TaskContext:
    return TaskContext("d", "quality_checks", "r", T0, T0 + timedelta(hours=1), 1, clock, {})


def silver(lakehouse: Lakehouse, name: str, rows: list[dict[str, object]], ts_field: str) -> None:
    schema = pa.schema(
        [
            pa.field("id", pa.string(), nullable=False),
            pa.field("order_id", pa.string(), nullable=False),
            pa.field(ts_field, pa.timestamp("us", tz="UTC"), nullable=False),
            pa.field("event_date", pa.date32(), nullable=False),
        ]
    )
    lakehouse.ensure_table(name, schema, partition_by="event_date")
    lakehouse.append(name, pa.Table.from_pylist(rows, schema=schema))


def test_rules_measure_orphans_duplicates_and_freshness(lakehouse: Lakehouse, clock: SimulatedClock) -> None:
    day = date(2026, 1, 5)
    silver(
        lakehouse,
        "silver.orders",
        [
            {"id": "o1", "order_id": "o1", "order_ts": T0, "event_date": day},
            {"id": "o2", "order_id": "o2", "order_ts": T0, "event_date": day},
            {"id": "o2b", "order_id": "o2", "order_ts": T0, "event_date": day},
        ],
        "order_ts",
    )
    silver(
        lakehouse,
        "silver.payments",
        [
            {"id": "p1", "order_id": "o1", "payment_ts": T0, "event_date": day},
            {"id": "p2", "order_id": "missing", "payment_ts": T0, "event_date": day},
        ],
        "payment_ts",
    )
    rules = QualityRules.model_validate(
        {
            "rules": [
                {
                    "name": "pay_ref",
                    "kind": "referential",
                    "table": "silver.payments",
                    "column": "order_id",
                    "time_column": "payment_ts",
                    "parent_table": "silver.orders",
                    "parent_column": "order_id",
                    "max_orphan_rate": 0.01,
                    "grace_minutes": 0,
                },
                {"name": "orders_unique", "kind": "unique", "table": "silver.orders", "column": "order_id"},
                {
                    "name": "orders_fresh",
                    "kind": "freshness",
                    "table": "silver.orders",
                    "time_column": "order_ts",
                    "sla_minutes": 30,
                },
            ]
        }
    )
    checks = QualityChecks(lakehouse, rules)
    result = checks(ctx_at(clock))
    by_rule = {r.rule: r for r in checks.last_results}
    assert by_rule["pay_ref"].measured == pytest.approx(0.5)
    assert not by_rule["pay_ref"].passed
    assert by_rule["orders_unique"].measured == 1
    assert by_rule["orders_fresh"].measured == pytest.approx(60)  # newest order at T0, checked at T0+1h
    assert set(result.meta["failed"]) == {"pay_ref", "orders_unique", "orders_fresh"}


def test_referential_grace_ignores_children_that_may_precede_parents(
    lakehouse: Lakehouse, clock: SimulatedClock
) -> None:
    day = date(2026, 1, 5)
    silver(
        lakehouse,
        "silver.orders",
        [{"id": "o1", "order_id": "o1", "order_ts": T0, "event_date": day}],
        "order_ts",
    )
    silver(
        lakehouse,
        "silver.payments",
        [
            {
                "id": "p9",
                "order_id": "late-order",
                "payment_ts": T0 + timedelta(minutes=50),
                "event_date": day,
            },
        ],
        "payment_ts",
    )
    rules = QualityRules.model_validate(
        {
            "rules": [
                {
                    "name": "pay_ref",
                    "kind": "referential",
                    "table": "silver.payments",
                    "column": "order_id",
                    "time_column": "payment_ts",
                    "parent_table": "silver.orders",
                    "parent_column": "order_id",
                    "max_orphan_rate": 0.01,
                    "grace_minutes": 30,
                },
            ]
        }
    )
    checks = QualityChecks(lakehouse, rules)
    checks(ctx_at(clock))
    assert checks.last_results[0].measured == 0.0


def test_health_reports_measurements_and_derived_score(store: OperationalStore) -> None:
    at = T0 + timedelta(hours=1)
    store.record_metrics(
        [
            MetricPoint(entity="bronze.orders_raw", metric="dlq_rate", ts=at, value=0.2),
            MetricPoint(entity="bronze.orders_raw", metric="consumer_lag", ts=at, value=0),
            MetricPoint(entity="silver.orders", metric="quarantine_rate", ts=at, value=0.0),
            MetricPoint(entity="silver.orders", metric="rule_failed.orders_fresh", ts=at, value=1.0),
        ]
    )
    health = {h.entity: h for h in assess_health(store, at)}
    bronze = health["bronze.orders_raw"]
    assert bronze.status is SignalStatus.FAIL
    dlq = next(s for s in bronze.signals if s.metric == "dlq_rate")
    assert dlq.measured == 0.2
    assert dlq.fail == 0.05
    assert bronze.score == 0.5  # one fail, one ok
    assert health["silver.orders"].status is SignalStatus.FAIL


def test_health_marks_missing_measurements_unknown(store: OperationalStore) -> None:
    at = T0 + timedelta(hours=1)
    store.record_metrics([MetricPoint(entity="bronze.orders_raw", metric="dlq_rate", ts=at, value=0.0)])
    bronze = assess_health(store, at)[0]
    lag = next(s for s in bronze.signals if s.metric == "consumer_lag")
    assert lag.status is SignalStatus.UNKNOWN
    assert lag.measured is None
    assert bronze.score == 1.0  # unknown signals do not count either way


def test_referential_rule_handles_children_partitioned_by_a_later_date(
    lakehouse: Lakehouse, clock: SimulatedClock
) -> None:
    """Regression: shipments are partitioned by promised date, days after their order.

    The rule used to read parents only one day back from the child partitions, so on the fault-free
    30-day baseline it failed in 628 of 720 hours.
    """
    order_day = date(2026, 1, 1)
    silver(
        lakehouse,
        "silver.orders",
        [
            {"id": "o1", "order_id": "o1", "order_ts": T0 - timedelta(days=4), "event_date": order_day},
        ],
        "order_ts",
    )
    silver(
        lakehouse,
        "silver.shipments",
        [
            # created recently, promised four days after the order
            {
                "id": "s1",
                "order_id": "o1",
                "shipment_ts": T0 - timedelta(hours=3),
                "event_date": date(2026, 1, 5),
            },
        ],
        "shipment_ts",
    )
    base = {
        "name": "ship_ref",
        "kind": "referential",
        "table": "silver.shipments",
        "column": "order_id",
        "time_column": "shipment_ts",
        "parent_table": "silver.orders",
        "parent_column": "order_id",
        "max_orphan_rate": 0.01,
        "lookback_days": 2,
    }
    narrow = QualityChecks(
        lakehouse, QualityRules.model_validate({"rules": [base | {"parent_lookback_days": 1}]})
    )
    narrow(ctx_at(clock))
    assert narrow.last_results[0].measured == 1.0  # the old behaviour: a false orphan
    fixed = QualityChecks(
        lakehouse,
        QualityRules.model_validate(
            {"rules": [base | {"parent_lookback_days": 7, "partition_slack_days": 3}]}
        ),
    )
    fixed(ctx_at(clock))
    assert fixed.last_results[0].measured == 0.0
