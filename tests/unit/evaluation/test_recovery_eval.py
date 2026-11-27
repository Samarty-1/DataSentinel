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
