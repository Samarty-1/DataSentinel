"""Check that recovery scoring uses operation targets and incident evidence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from datasentinel.contracts import Alert, Severity
from datasentinel.evaluation.recovery_attribution import attribute_plan
from datasentinel.evaluation.recovery_eval import outcome
from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import build_lineage
from datasentinel.lineage.graph import TaskEdges
from datasentinel.recovery.plan import PlanStep, RecoveryPlan
from datasentinel.simulation.ground_truth import FaultRecord

START = datetime(2026, 1, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)
TASKS = (
    TaskEdges("silver_payments", ("topic:payments",), ("silver.payments",)),
    TaskEdges("silver_orders", ("topic:orders",), ("silver.orders",)),
    TaskEdges("gold_revenue", ("silver.payments", "silver.orders"), ("gold.revenue",)),
)


def fault(
    name: str, root: str, valid: tuple[str, ...], affected: tuple[str, ...] = (), **params: str
) -> FaultRecord:
    return FaultRecord(
        name, "test", name, root, START, START + 2 * HOUR, 1.0, params, affected, (), (), valid, False
    )


def incident(*entities: str) -> DetectedIncident:
    return DetectedIncident(
        "incident",
        tuple(
            Alert(
                alert_id=f"alert-{entity}",
                entity=entity,
                metric="duration_s",
                ts=START + HOUR,
                value=9.0,
                expected=1.0,
                score=9.0,
                detector="test",
                severity=Severity.WARNING,
                message="test",
            )
            for entity in entities
        ),
    )


def plan(*steps: PlanStep) -> RecoveryPlan:
    return RecoveryPlan(
        plan_id="plan", incident_id="incident", proposed_by="test", rationale="test", steps=steps
    )


def rollback(table: str) -> PlanStep:
    return PlanStep(op="rollback_table", params={"table": table, "snapshot_id": 1})


def rerun(*task_ids: str) -> PlanStep:
    return PlanStep(op="rerun_tasks", params={"task_ids": task_ids, "interval_start": START})


def test_concurrent_slowdown_does_not_make_a_valid_transformation_rollback_unwarranted() -> None:
    slowdown = fault("slowdown", "task:gold_revenue", ("none", "escalate"))
    transform = fault("transformation", "task:silver_payments", ("rollback_table",), table="silver.payments")
    proposal = plan(rollback("silver.payments"), rerun("silver_payments", "gold_revenue"))
    events = incident("task:gold_revenue", "task:silver_payments")

    attributed = attribute_plan(proposal, events, [slowdown, transform], build_lineage(TASKS, {}), HOUR)

    assert outcome(proposal, slowdown.valid_recoveries) == "unwarranted_change"
    assert attributed.outcomes == {"slowdown": "wrong", "transformation": "correct"}
    assert attributed.unwarranted_targets == ()


def test_same_kind_of_recovery_on_the_wrong_table_does_not_get_credit() -> None:
    transform = fault("transformation", "task:silver_payments", ("rollback_table",), table="silver.payments")
    proposal = plan(rollback("silver.orders"))
    events = incident("task:silver_payments")

    attributed = attribute_plan(proposal, events, [transform], build_lineage(TASKS, {}), HOUR)

    assert outcome(proposal, transform.valid_recoveries) == "correct"
    assert attributed.outcomes == {"transformation": "unwarranted_change"}
    assert attributed.unwarranted_targets == (("rollback_table", "silver.orders"),)


def test_extraneous_rerun_target_reported_even_when_rollback_is_valid() -> None:
    transform = fault("transformation", "task:silver_payments", ("rollback_table",), table="silver.payments")
    proposal = plan(rollback("silver.payments"), rerun("gold_revenue", "silver_orders"))

    attributed = attribute_plan(
        proposal, incident("task:silver_payments"), [transform], build_lineage(TASKS, {}), HOUR
    )

    assert attributed.outcomes == {"transformation": "correct"}
    assert attributed.unwarranted_targets == (("rerun_tasks", "task:silver_orders"),)


def test_mixed_plan_escalation_requires_matching_evidence_outside_the_repair_lineage() -> None:
    transform = fault("transformation", "task:silver_payments", ("rollback_table",), table="silver.payments")
    drift = fault("drift", "topic:orders", ("escalate",), ("gold.revenue",))
    proposal = plan(
        rollback("silver.payments"),
        rerun("silver_payments", "gold_revenue"),
        PlanStep(op="escalate", params={"reason": "unexplained alerts"}),
    )
    lineage = build_lineage(TASKS, {})
    shared_only = incident("task:silver_payments", "gold.revenue", "test.noise")
    separate_alert = incident("task:silver_payments", "gold.revenue", "topic:orders")

    assert attribute_plan(proposal, shared_only, [transform, drift], lineage, HOUR).outcomes == {
        "transformation": "correct",
        "drift": "wrong",
    }
    assert attribute_plan(proposal, separate_alert, [transform, drift], lineage, HOUR).outcomes == {
        "transformation": "correct",
        "drift": "correct",
    }
