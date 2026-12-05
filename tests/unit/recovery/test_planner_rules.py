from __future__ import annotations

from datetime import timedelta

import pandas as pd
import pytest

from datasentinel.contracts import Alert, Severity
from datasentinel.evaluation.recovery_eval import outcome
from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import build_lineage
from datasentinel.lineage.graph import TaskEdges
from datasentinel.rca import Hypothesis
from datasentinel.recovery import planner
from datasentinel.recovery.plan import PlanStep, RecoveryPlan
from datasentinel.recovery.planner import (
    final_attempt_failed,
    late_records,
    only_missing_runs,
    repeated_records,
    returned_fraction,
    shortfall_only,
    task_scope,
    unexplained,
    with_remainder,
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


def test_a_crashed_task_is_judged_on_its_own_lineage_and_its_catch_up_batch() -> None:
    scope = task_scope(LINEAGE, "silver_orders")
    assert {"topic:orders", "bronze.orders_raw", "silver.orders"} <= scope
    assert "silver.payments" not in scope
    crash = (
        alert("task:silver_orders", "failed", 1, 0),
        # The resumed run reads hours of records at once: more keys repeat inside one batch.
        alert("silver.orders", "profile.rows", 600, 150),
        alert("silver.orders", "duplicates_merged", 12, 2),
        alert("bronze.orders_raw", "profile.rows", 600, 150),
        alert("bronze.orders_raw", "profile.distinct_ratio.order_id", 0.9, 1.0),
        # Another source's alert does not belong to this task.
        alert("silver.payments", "profile.mean.amount", 90, 50),
    )
    assert not only_missing_runs(incident(*crash))
    assert not only_missing_runs(incident(*crash), scope)
    assert only_missing_runs(incident(*crash), scope, catch_up=True)
    # Repeated keys without a larger batch are not a catch-up: the data itself changed.
    without_batch = tuple(a for a in crash if a.metric != "profile.rows")
    assert not only_missing_runs(incident(*without_batch), scope, catch_up=True)
    # Nor does the scope excuse changed values on the task's own table.
    changed = alert("silver.orders", "profile.mean.unit_price", 90, 50)
    assert not only_missing_runs(incident(*crash, changed), scope, catch_up=True)


def test_a_shortfall_is_only_rows_and_timing_on_the_source() -> None:
    short = incident(
        alert("bronze.orders_raw", "records_polled", 40, 150),
        alert("silver.orders", "rule.orders_fresh", 9, 0.5),
        alert("silver.payments", "profile.mean.amount", 90, 50),  # another source
    )
    assert shortfall_only(short, "topic:orders", LINEAGE)
    changed = incident(*short.alerts, alert("silver.orders", "profile.null_rate.amount", 0.4, 0.0))
    assert not shortfall_only(changed, "topic:orders", LINEAGE)
    more = incident(alert("bronze.orders_raw", "records_polled", 400, 150))
    assert not shortfall_only(more, "topic:orders", LINEAGE)


def _hourly(values: list[float]) -> pd.Series:
    return pd.Series(values, index=pd.date_range(T0, periods=len(values), freq="h"))


def test_returned_fraction_counts_records_that_came_back_after_the_shortfall() -> None:
    usual = [100.0] * 24 * 7
    # Hours 0-3 of day 8: half the records held back; hours 6-9: they arrive.
    rows = _hourly(usual + [50.0] * 4 + [100.0] * 2 + [150.0] * 4 + [100.0] * 14)
    start = rows.index[24 * 7].to_pydatetime()
    held = incident(
        alert("bronze.orders_raw", "records_polled", 50, 100).model_copy(update={"ts": start}),
        alert("bronze.orders_raw", "records_polled", 50, 100).model_copy(
            update={"ts": start + timedelta(hours=3), "alert_id": "b"}
        ),
    )
    assert returned_fraction(rows, held, start + timedelta(hours=18)) == pytest.approx(1.0)
    # Records that were lost never come back.
    lost = _hourly(usual + [50.0] * 4 + [100.0] * 20)
    assert returned_fraction(lost, held, start + timedelta(hours=18)) == pytest.approx(0.0)
    # The counts do not reach the decision time yet.
    assert returned_fraction(rows, held, start + timedelta(hours=40)) is None


def test_a_shortfall_that_outlasts_its_incident_is_counted_until_the_counts_recover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usual = [100.0] * 24 * 7
    # One alert at hour 0, but 60 records missing in each of 5 hours; all 300 arrive in hours 8-10.
    rows = _hourly(usual + [40.0] * 5 + [100.0] * 3 + [200.0] * 3 + [100.0] * 13)
    start = rows.index[24 * 7].to_pydatetime()
    short = incident(alert("bronze.orders_raw", "records_polled", 40, 100).model_copy(update={"ts": start}))
    monkeypatch.setattr(planner, "EXTEND_SHORTFALL", False)
    # Within the one-hour incident only 60 records are missing, under an hour's volume: no verdict.
    assert returned_fraction(rows, short, start + timedelta(hours=18)) is None
    monkeypatch.setattr(planner, "EXTEND_SHORTFALL", True)
    assert returned_fraction(rows, short, start + timedelta(hours=18)) == pytest.approx(1.0)
    # Lost records still do not come back.
    lost = _hourly(usual + [40.0] * 5 + [100.0] * 19)
    assert returned_fraction(lost, short, start + timedelta(hours=18)) == pytest.approx(0.0)


def test_recheck_expects_a_catchup_burst_when_counts_stayed_moderately_high(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = [100.0] * 24 * 7
    steady_increase = _hourly(history + [25.0] * 2 + [130.0] * 18)
    catchup = _hourly(history + [25.0] * 2 + [100.0] * 4 + [175.0] * 2 + [100.0] * 12)
    start = steady_increase.index[24 * 7].to_pydatetime()
    short = incident(
        alert("bronze.orders_raw", "records_polled", 25, 100).model_copy(update={"ts": start}),
        alert("silver.orders", "rows_valid", 25, 100).model_copy(update={"ts": start + timedelta(hours=1)}),
    )
    now = start + timedelta(hours=18)
    top = [Hypothesis(node="topic:orders", score=1.0, confidence=1.0)]

    def decide(rows: pd.Series) -> str:
        proposal = planner.plan_recovery(
            short,
            top,
            LINEAGE,
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            now,
            source_rows=lambda _: rows,
        )
        return proposal.steps[0].op

    monkeypatch.setattr(planner, "RECHECK_REQUIRES_BURST", False)
    assert decide(steady_increase) == "none"

    monkeypatch.setattr(planner, "RECHECK_REQUIRES_BURST", True)
    assert decide(steady_increase) == "escalate"
    assert decide(catchup) == "none"


def _rerun(task_id: str) -> RecoveryPlan:
    return RecoveryPlan(
        plan_id="p",
        incident_id="i",
        proposed_by="test",
        rationale=f"{task_id} failed",
        steps=(PlanStep(op="rerun_tasks", params={"task_ids": [task_id]}),),
    )


def test_a_repair_escalates_alerts_outside_the_repaired_task_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = (alert("task:silver_orders", "failed", 1, 0), alert("silver.orders", "profile.rows", 20, 150))
    other = alert("silver.payments", "profile.mean.amount", 90, 50)
    # Nothing outside the lineage: the repair is left as it is.
    assert with_remainder(_rerun("silver_orders"), incident(*own), "silver_orders", LINEAGE).steps == (
        _rerun("silver_orders").steps
    )
    split = with_remainder(_rerun("silver_orders"), incident(*own, other), "silver_orders", LINEAGE)
    assert [s.op for s in split.steps] == ["rerun_tasks", "escalate"]
    assert "silver.payments" in split.steps[-1].params["reason"]
    assert unexplained(incident(*own, other), "silver_orders", LINEAGE) == [other]
    # A composite plan counts as both a rerun and an escalation; strict scoring sees the rerun only.
    assert outcome(split, ["escalate"]) == "correct"
    assert outcome(split, ["escalate"], composite=False) == "unwarranted_change"
    assert outcome(split, ["none"]) == "unwarranted_change"
    monkeypatch.setattr(planner, "SPLIT_REMAINDER", False)
    kept = with_remainder(_rerun("silver_orders"), incident(*own, other), "silver_orders", LINEAGE)
    assert len(kept.steps) == 1


def test_alerts_on_a_repaired_task_inputs_are_escalated(monkeypatch: pytest.MonkeyPatch) -> None:
    own = (alert("task:silver_orders", "failed", 1, 0), alert("silver.orders", "profile.rows", 20, 150))
    # Fewer records read from the source: a silver crash cannot cause what was written before it ran.
    upstream = alert("bronze.orders_raw", "records_written", 10, 150)
    monkeypatch.setattr(planner, "UPSTREAM_UNEXPLAINED", False)
    assert unexplained(incident(*own, upstream), "silver_orders", LINEAGE) == []
    monkeypatch.setattr(planner, "UPSTREAM_UNEXPLAINED", True)
    assert unexplained(incident(*own, upstream), "silver_orders", LINEAGE) == [upstream]
    split = with_remainder(_rerun("silver_orders"), incident(*own, upstream), "silver_orders", LINEAGE)
    assert [s.op for s in split.steps] == ["rerun_tasks", "escalate"]
    assert "bronze.orders_raw" in split.steps[-1].params["reason"]
    # The task's own alerts and its outputs stay explained by the repair.
    assert unexplained(incident(*own), "silver_orders", LINEAGE) == []


def test_late_runs_on_the_source_lineage_count_as_timing(monkeypatch: pytest.MonkeyPatch) -> None:
    # Delayed records arrive in a burst; the tasks reading them run long and finish late.
    inc = incident(
        alert("bronze.orders_raw", "records_polled", 20, 150),
        alert("bronze.orders_raw", "records_polled", 300, 150),
        alert("task:silver_orders", "duration_s", 900, 60),
        alert("task:silver_orders", "finish_delay_s", 1800, 400),
    )
    monkeypatch.setattr(planner, "TASK_TIMING", False)
    assert not late_records(inc, "topic:orders", LINEAGE)
    monkeypatch.setattr(planner, "TASK_TIMING", True)
    assert late_records(inc, "topic:orders", LINEAGE)
    # A failed run is not timing: the interval's output is missing.
    failed = incident(*inc.alerts, alert("task:silver_orders", "failed", 1, 0))
    assert not late_records(failed, "topic:orders", LINEAGE)
    # Nor is a run-time alert on a task that is not on the source's lineage a reason to monitor it.
    slow = incident(alert("task:silver_orders", "duration_s", 900, 60))
    assert not shortfall_only(slow, "topic:orders", LINEAGE)


def test_a_return_is_measured_against_the_level_the_source_ran_at_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usual = [100.0] * 24 * 7
    # The source already ran 20% above usual; 4 hours lose 100 records each and are never resent,
    # and the counts go back to the same 20% above usual.
    rows = _hourly(usual + [120.0] * 6 + [20.0] * 4 + [120.0] * 20)
    start = rows.index[24 * 7 + 6].to_pydatetime()
    lost = incident(
        alert("bronze.orders_raw", "records_polled", 20, 100).model_copy(update={"ts": start}),
        alert("bronze.orders_raw", "records_polled", 20, 100).model_copy(
            update={"ts": start + timedelta(hours=3), "alert_id": "b"}
        ),
    )
    decide = start + timedelta(hours=18)
    monkeypatch.setattr(planner, "PRE_LEVEL", False)
    # Against usual, the level above it reads as records coming back.
    assert returned_fraction(rows, lost, decide) == pytest.approx(15 * 20 / 320)  # hours 4-18 after the start
    monkeypatch.setattr(planner, "PRE_LEVEL", True)
    assert returned_fraction(rows, lost, decide) == pytest.approx(0.0)
    # A source running below usual beforehand is not credited with extra returns (floored at usual).
    low = _hourly(usual + [80.0] * 6 + [20.0] * 4 + [100.0] * 20)
    monkeypatch.setattr(planner, "PRE_LEVEL", False)
    unadjusted = returned_fraction(low, lost, decide)
    monkeypatch.setattr(planner, "PRE_LEVEL", True)
    assert returned_fraction(low, lost, decide) == unadjusted


def test_a_task_hypothesis_gets_its_source_explanations(monkeypatch: pytest.MonkeyPatch) -> None:
    # Re-sent records: the ranker blames the silver task that collapsed them, not the source.
    resent = incident(
        alert("silver.orders", "duplicates_merged", 86, 0),
        alert("bronze.orders_raw", "records_polled", 300, 150),
        alert("silver.payments", "rule.payments_have_orders", 0.02, 0.001),  # not on the source
    )
    top = [Hypothesis("task:silver_orders", 1.0, 0.4)]
    assert planner.source_of("task:silver_orders", LINEAGE) == "topic:orders"
    plan = planner.plan_recovery(resent, top, LINEAGE, None, None, T0)  # type: ignore[arg-type]
    assert [s.op for s in plan.steps] == ["none"]
    assert "re-sent records" in plan.rationale
    # A task whose run failed is not excused by its source: its interval's output is missing.
    # It falls through to the task path, which needs the DAG (absent here).
    crashed = incident(*resent.alerts, alert("task:silver_orders", "failed", 1, 0))
    with pytest.raises(AttributeError):
        planner.plan_recovery(crashed, top, LINEAGE, None, None, T0)  # type: ignore[arg-type]
    # So does any task hypothesis without the flag.
    monkeypatch.setattr(planner, "TASK_SOURCE", False)
    with pytest.raises(AttributeError):
        planner.plan_recovery(resent, top, LINEAGE, None, None, T0)  # type: ignore[arg-type]
