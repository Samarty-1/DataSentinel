"""Mapping recovery plans onto the ground-truth recovery labels."""

from __future__ import annotations

from datasentinel.evaluation.recovery_eval import MUTATING, plan_actions
from datasentinel.recovery.plan import PlanStep, RecoveryPlan


def plan(*ops: str) -> RecoveryPlan:
    return RecoveryPlan(
        plan_id="p1",
        incident_id="i1",
        proposed_by="test",
        rationale="r",
        evidence=(),
        steps=tuple(PlanStep(op=op) for op in ops),
    )


def test_rollback_with_rerun_counts_as_rollback() -> None:
    assert plan_actions(plan("rollback_table", "rerun_tasks")) == {"rollback_table"}


def test_rerun_is_both_retry_and_downstream_rerun() -> None:
    assert plan_actions(plan("rerun_tasks")) == {"retry_task", "rerun_downstream"}


def test_escalation_and_no_op() -> None:
    assert plan_actions(plan("escalate")) == {"escalate"}
    assert plan_actions(plan("none")) == {"none"}


def test_escalate_and_none_are_not_changes() -> None:
    assert not ({"escalate", "none"} & MUTATING)


def test_overlapping_faults_are_those_sharing_a_window() -> None:
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415
    from types import SimpleNamespace  # noqa: PLC0415

    from datasentinel.evaluation.run import overlapping  # noqa: PLC0415

    t = datetime(2026, 1, 1, tzinfo=UTC)
    h = timedelta(hours=1)
    faults = [
        SimpleNamespace(fault_id="a", start=t, end=t + 4 * h),
        SimpleNamespace(fault_id="b", start=t + 2 * h, end=t + 5 * h),
        SimpleNamespace(fault_id="c", start=t + 5 * h, end=t + 6 * h),  # touches b, does not overlap
    ]
    assert overlapping(faults) == {"a", "b"}
