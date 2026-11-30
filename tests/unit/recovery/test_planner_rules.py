from __future__ import annotations

from datetime import timedelta

from datasentinel.contracts import Alert, Severity
from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import build_lineage
from datasentinel.lineage.graph import TaskEdges
from datasentinel.recovery.planner import (
    final_attempt_failed,
    late_records,
    only_missing_runs,
    repeated_records,
)
from tests.conftest import T0

LINEAGE = build_lineage(
    [
        TaskEdges("ingest_orders", ("topic:orders",), ("bronze.orders_raw",)),
        TaskEdges("silver_orders", ("bronze.orders_raw",), ("silver.orders",)),
        TaskEdges("ingest_payments", ("topic:payments",), ("bronze.payments_raw",)),
        TaskEdges("silver_payments", ("bronze.payments_raw",), ("silver.payments",)),
    ],
    {},
)


def alert(entity: str, metric: str, value: float, expected: float) -> Alert:
    return Alert(
        alert_id=f"{entity}{metric}{value}",
        entity=entity,
        metric=metric,
        ts=T0 + timedelta(hours=1),
        value=value,
        expected=expected,
        score=3.0,
        detector="t",
        severity=Severity.WARNING,
        message="",
    )


def incident(*alerts: Alert) -> DetectedIncident:
    return DetectedIncident("i", alerts)


def test_repeated_records_more_rows_and_collapsed_keys_need_no_repair() -> None:
    inc = incident(
        alert("bronze.orders_raw", "records_written", 180, 150),
        alert("bronze.orders_raw", "profile.distinct_ratio.order_id", 0.8, 1.0),
        alert("silver.orders", "duplicates_merged", 30, 0),
        # Another fault's alert on a different source does not count against it.
        alert("silver.payments", "profile.mean.amount", 90, 50),
    )
    assert repeated_records(inc, "topic:orders", LINEAGE)


def test_repeated_records_needs_repeated_keys() -> None:
    assert not repeated_records(
        incident(alert("bronze.orders_raw", "records_written", 180, 150)), "topic:orders", LINEAGE
    )


def test_repeated_records_rejects_fewer_rows_or_changed_values() -> None:
    dup = alert("silver.orders", "duplicates_merged", 30, 0)
    fewer = alert("bronze.orders_raw", "records_written", 70, 150)
    assert not repeated_records(incident(dup, fewer), "topic:orders", LINEAGE)
    values = alert("silver.orders", "profile.mean.unit_price", 90, 50)
    assert not repeated_records(incident(dup, values), "topic:orders", LINEAGE)


def test_late_records_a_burst_after_a_shortfall_needs_no_repair() -> None:
    inc = incident(
        alert("bronze.orders_raw", "records_polled", 20, 150),
        alert("silver.orders", "rows_valid", 20, 150),
        alert("bronze.orders_raw", "records_polled", 300, 150),
        alert("silver.orders", "rule.orders_fresh", 9, 0.5),
        alert("silver.payments", "profile.mean.amount", 90, 50),
    )
    assert late_records(inc, "topic:orders", LINEAGE)


def test_late_records_rejects_a_shortfall_alone_or_changed_values() -> None:
    lost = alert("bronze.orders_raw", "records_polled", 20, 150)
    assert not late_records(incident(lost), "topic:orders", LINEAGE)
    small = alert("bronze.orders_raw", "records_polled", 160, 150)
    assert not late_records(incident(lost, small), "topic:orders", LINEAGE)
    burst = alert("bronze.orders_raw", "records_polled", 300, 150)
    values = alert("silver.orders", "profile.mean.unit_price", 90, 50)
    assert not late_records(incident(lost, burst, values), "topic:orders", LINEAGE)


def test_a_failed_task_is_rerun_only_when_nothing_but_runs_went_missing() -> None:
    crash = incident(
        alert("task:silver_orders", "failed", 1, 0),
        alert("silver.orders", "profile.rows", 20, 150),
        alert("silver.orders", "rule.orders_fresh", 9, 0.5),
    )
    assert final_attempt_failed(crash, "silver_orders")
    assert not final_attempt_failed(crash, "ingest_orders")
    assert only_missing_runs(crash)
    for changed in (
        alert("silver.payments", "profile.null_rate.amount", 0.4, 0.0),
        alert("silver.payments", "rows_quarantined", 40, 0),
        alert("gold.daily_revenue", "revenue_per_unit", 90, 50),
    ):
        assert not only_missing_runs(incident(*crash.alerts, changed))
