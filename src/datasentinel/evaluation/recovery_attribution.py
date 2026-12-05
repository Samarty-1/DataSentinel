"""Attribute proposed recovery operations to the faults represented in an incident."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from datasentinel.evaluation.scoring import matches
from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import LineageGraph, NodeKind, node_kind
from datasentinel.pipelines.dag import DAG_ID
from datasentinel.recovery.operations import parse
from datasentinel.recovery.plan import Level, RecoveryPlan
from datasentinel.recovery.planner import task_scope
from datasentinel.simulation.ground_truth import FaultRecord

RERUN_OPERATIONS = {"backfill", "rerun_tasks", "retry_task"}


@dataclass(frozen=True)
class RecoveryAttribution:
    outcomes: dict[str, str]
    unwarranted_targets: tuple[tuple[str, str], ...]


def _addresses(op: str, target: str, fault: FaultRecord, lineage: LineageGraph) -> bool:
    valid = fault.valid_recoveries
    root = fault.root_cause
    downstream = lineage.downstream(root) if root in lineage.graph else set()
    if op in RERUN_OPERATIONS:
        if op != "backfill" and target == root and "retry_task" in valid:
            return True
        return op != "retry_task" and "rerun_downstream" in valid and (target == root or target in downstream)
    if op not in valid:
        return False
    if op == "rollback_table":
        if "table" in fault.params:
            table = fault.params["table"]
            return isinstance(table, str) and target == table
        return target == root or bool(lineage.graph.has_edge(root, target))
    if op == "quarantine_partition":
        return target == root or target in downstream
    if op == "pause_pipeline":
        return target == f"dag:{DAG_ID}"
    return target == root


def _repair_scope(targets: Sequence[tuple[str, str]], lineage: LineageGraph) -> set[str]:
    tasks = {target for _, target in targets if node_kind(target) is NodeKind.TASK}
    for op, target in targets:
        if op == "rollback_table" and target in lineage.graph:
            tasks.update(
                node for node in lineage.graph.predecessors(target) if node_kind(node) is NodeKind.TASK
            )
    # A rebuild also reruns shared gold models. Those downstream tasks do not make the
    # other inputs to the gold model part of the original repair's scope.
    origins = [task for task in tasks if task in lineage.graph and not (lineage.upstream(task) & tasks)]
    return {node for task in origins for node in task_scope(lineage, task.removeprefix("task:"))}


def _plan_targets(plan: RecoveryPlan) -> tuple[set[str], list[tuple[str, str]], list[tuple[str, str]]]:
    """Separate valid read-only operations, mutating targets and invalid mutation attempts."""
    mutations: list[tuple[str, str]] = []
    read_only: set[str] = set()
    invalid: list[tuple[str, str]] = []
    for step in plan.steps:
        try:
            operation, params = parse(step)
        except ValueError:
            if step.op not in {"none", "escalate"}:
                invalid.append((step.op, "<invalid>"))
            continue
        if operation.default_level == Level.READ_ONLY:
            read_only.add(step.op)
        else:
            mutations.extend((step.op, target) for target in operation.targets(params))
    return read_only, mutations, invalid


def attribute_plan(
    plan: RecoveryPlan,
    incident: DetectedIncident,
    faults: Sequence[FaultRecord],
    lineage: LineageGraph,
    grace: timedelta,
) -> RecoveryAttribution:
    """Score each proposed target against all faults with matching alerts in this incident.

    A repair for one fault can be warranted while another fault in the same incident is unresolved.
    A mixed plan only gets escalation credit for matching alerts outside the repair lineage.
    This scores the operation and target. Snapshot choice, dates and whether the recovery restores
    data require separate validation and execution tests.
    """
    represented = [
        fault for fault in faults if any(matches(alert, fault, grace) for alert in incident.alerts)
    ]
    read_only, mutations, unwarranted = _plan_targets(plan)

    addressed: set[str] = set()
    retained_rebuilds: set[str] = set()
    for op, target in mutations:
        if (
            op == "rollback_table"
            and target in lineage.graph
            and any(_addresses(op, target, fault, lineage) for fault in represented)
        ):
            retained_rebuilds.update(lineage.graph.predecessors(target))
            retained_rebuilds.update(lineage.downstream(target))

    for op, target in mutations:
        recovered = {fault.fault_id for fault in represented if _addresses(op, target, fault, lineage)}
        if recovered:
            addressed.update(recovered)
        elif op != "rerun_tasks" or target not in retained_rebuilds:
            unwarranted.append((op, target))

    if "escalate" in read_only:
        scope = _repair_scope(mutations, lineage)
        remaining = [alert for alert in incident.alerts if alert.entity not in scope]
        addressed.update(
            fault.fault_id
            for fault in represented
            if "escalate" in fault.valid_recoveries
            and any(matches(alert, fault, grace) for alert in remaining)
        )
    if "none" in read_only and not mutations and not unwarranted:
        addressed.update(fault.fault_id for fault in represented if "none" in fault.valid_recoveries)

    unresolved = "unwarranted_change" if unwarranted else "wrong"
    return RecoveryAttribution(
        {fault.fault_id: "correct" if fault.fault_id in addressed else unresolved for fault in represented},
        tuple(sorted(set(unwarranted))),
    )
