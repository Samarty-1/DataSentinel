from __future__ import annotations

from datetime import timedelta

from datasentinel.contracts import Alert, Severity
from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import build_lineage
from datasentinel.lineage.graph import TaskEdges
from datasentinel.recovery.planner import repeated_records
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
