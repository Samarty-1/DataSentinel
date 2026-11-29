"""The allowlist: every action recovery can take, with typed parameters and an inverse.

There is no generic SQL, shell or infrastructure operation. Adding a capability means adding an entry
here, with its parameter model, default risk level, targets and inverse, and that change is reviewed.
Each ``apply`` returns the inverse step that undoes it, recorded before the next step runs.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import pyarrow as pa
from pydantic import BaseModel, ConfigDict, Field

from datasentinel.core.clock import Clock, ensure_utc
from datasentinel.eventlog.base import EventLog
from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.expressions import col_in
from datasentinel.orchestration import DAG, Orchestrator
from datasentinel.pipelines.silver import CHECKPOINT_PROPERTY, QUARANTINE_SCHEMA
from datasentinel.recovery.plan import Level, PlanStep
from datasentinel.storage import OperationalStore

# Builds the pipeline DAG against other resources, so the sandbox can dry-run reruns on copies.
DagFactory = Callable[[EventLog, Lakehouse, OperationalStore, Clock], DAG]


@dataclass
class RecoveryContext:
    lakehouse: Lakehouse
    event_log: EventLog
    store: OperationalStore
    orchestrator: Orchestrator
    dag: DAG
    clock: Clock
    # Without one, the sandbox can only check a rerun's preconditions.
    sandbox_dag: DagFactory | None = None


class _Params(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class NoParams(_Params):
    pass


class EscalateParams(_Params):
    reason: str = Field(min_length=1, max_length=2000)


class RerunParams(_Params):
    task_ids: tuple[str, ...] = Field(min_length=1, max_length=20)
    interval_start: datetime
    dates: tuple[date, ...] = ()


class RollbackParams(_Params):
    table: str
    snapshot_id: int
    restore_checkpoint: bool = True


class QuarantineParams(_Params):
    table: str
    dates: tuple[date, ...] = Field(min_length=1, max_length=31)
    reason: str = Field(default="quarantined by recovery", max_length=500)


class ReplayParams(_Params):
    topic: str
    group: str
    to: datetime | None = None
    offsets: dict[int, int] | None = None


class DagParams(_Params):
    dag_id: str


@dataclass(frozen=True)
class Operation:
    name: str
    params: type[_Params]
    default_level: Level
    targets: Callable[[Any], list[str]]
    apply: Callable[[RecoveryContext, Any], PlanStep | None]
    description: str


# implementations -----------------------------------------------------------------------------


def _noop(ctx: RecoveryContext, params: NoParams) -> None:
    return None


def _escalate(ctx: RecoveryContext, params: EscalateParams) -> None:
    ctx.store.audit("recovery", "escalated", None, {"reason": params.reason}, ctx.clock.now())


def _snapshot_state(ctx: RecoveryContext, tables: list[str]) -> list[dict[str, Any]]:
    state = []
    for table in tables:
        if not ctx.lakehouse.exists(table):
            continue
        snapshot = ctx.lakehouse.current_snapshot_id(table)
        if snapshot is None:
            continue
        entry: dict[str, Any] = {"table": table, "snapshot_id": snapshot}
        checkpoint = ctx.store.get_checkpoint(f"silver:{table}")
        if checkpoint is not None:
            entry["checkpoint"] = checkpoint
        state.append(entry)
    return state


def _rerun(ctx: RecoveryContext, params: RerunParams) -> PlanStep | None:
    unknown = set(params.task_ids) - set(ctx.dag.order)
    if unknown:
        raise ValueError(f"unknown tasks {sorted(unknown)}")
    outputs = [o for t in params.task_ids for o in ctx.dag.task(t).outputs if not o.startswith("topic:")]
    before = _snapshot_state(ctx, outputs)
    result = ctx.orchestrator.run(
        ctx.dag,
        params.interval_start,
        only=set(params.task_ids),
        params={"dates": [d.isoformat() for d in params.dates]},
    )
    if not result.succeeded:
        failed = [r.task_id for r in result.runs if r.status.value != "success"]
        raise RuntimeError(f"rerun failed for {sorted(set(failed))}")
    return PlanStep(op="_restore_snapshot", params={"tables": before}) if before else None


def _rollback(ctx: RecoveryContext, params: RollbackParams) -> PlanStep:
    snapshots = {s.snapshot_id: s for s in ctx.lakehouse.snapshots(params.table)}
    target = snapshots.get(params.snapshot_id)
    if target is None:
        raise ValueError(f"{params.table} has no snapshot {params.snapshot_id}")
    previous = ctx.lakehouse.current_snapshot_id(params.table)
    checkpoint_name = f"silver:{params.table}"
    previous_checkpoint = ctx.store.get_checkpoint(checkpoint_name)
    ctx.lakehouse.rollback(params.table, params.snapshot_id)
    if params.restore_checkpoint and CHECKPOINT_PROPERTY in target.summary:
        ctx.store.set_checkpoint(
            checkpoint_name, json.loads(target.summary[CHECKPOINT_PROPERTY]), ctx.clock.now()
        )
    if previous is None:
        raise RuntimeError(f"{params.table} had no current snapshot")
    inverse: dict[str, Any] = {"table": params.table, "snapshot_id": previous}
    if previous_checkpoint is not None:
        inverse["checkpoint"] = previous_checkpoint
    return PlanStep(op="_restore_snapshot", params={"tables": [inverse]})


def _restore_snapshot(ctx: RecoveryContext, params: dict[str, Any]) -> None:
    """Internal inverse of rollback, quarantine and reruns; never accepted in a submitted plan.

    ``params["tables"]`` lists ``{"table", "snapshot_id", "checkpoint"?}`` entries to restore.
    """
    for entry in params["tables"]:
        if ctx.lakehouse.current_snapshot_id(entry["table"]) != int(entry["snapshot_id"]):
            ctx.lakehouse.rollback(entry["table"], int(entry["snapshot_id"]))
        if "checkpoint" in entry:
            ctx.store.set_checkpoint(f"silver:{entry['table']}", entry["checkpoint"], ctx.clock.now())


def _quarantine(ctx: RecoveryContext, params: QuarantineParams) -> PlanStep:
    if not params.table.startswith("silver.") or params.table.endswith("_quarantine"):
        raise ValueError("only silver entity tables can be quarantined")
    quarantine_table = f"{params.table}_quarantine"
    previous = ctx.lakehouse.current_snapshot_id(params.table)
    previous_q = ctx.lakehouse.current_snapshot_id(quarantine_table)
    rows = ctx.lakehouse.read(params.table, row_filter=col_in("event_date", params.dates))
    now = ensure_utc(ctx.clock.now())
    moved = pa.Table.from_pylist(
        [
            {
                "_event_id": r["_event_id"],
                "_ingest_time": now,
                "event_date": r["event_date"],
                "reasons": params.reason,
                "payload": json.dumps(
                    {k: v for k, v in r.items() if not k.startswith("_") and k != "event_date"},
                    default=str,
                    sort_keys=True,
                ),
            }
            for r in rows.to_pylist()
        ],
        schema=QUARANTINE_SCHEMA,
    )
    ctx.lakehouse.append(quarantine_table, moved)
    empty = ctx.lakehouse.arrow_schema(params.table).empty_table()
    ctx.lakehouse.replace_partitions(params.table, empty, "event_date", list(params.dates))
    if previous is None:
        raise RuntimeError(f"{params.table} had no current snapshot")
    tables = [{"table": params.table, "snapshot_id": previous}]
    if previous_q is not None:
        tables.append({"table": quarantine_table, "snapshot_id": previous_q})
    return PlanStep(op="_restore_snapshot", params={"tables": tables})


def _replay(ctx: RecoveryContext, params: ReplayParams) -> PlanStep:
    if (params.to is None) == (params.offsets is None):
        raise ValueError("replay needs exactly one of 'to' or 'offsets'")
    target: Any = params.to if params.to is not None else params.offsets
    previous = ctx.event_log.seek(params.group, params.topic, target)
    return PlanStep(
        op="replay_topic",
        params={
            "topic": params.topic,
            "group": params.group,
            "offsets": {str(k): v for k, v in previous.items()},
        },
    )


def _pause(ctx: RecoveryContext, params: DagParams) -> PlanStep:
    ctx.orchestrator.pause(params.dag_id)
    return PlanStep(op="resume_pipeline", params={"dag_id": params.dag_id})


def _resume(ctx: RecoveryContext, params: DagParams) -> PlanStep:
    ctx.orchestrator.resume(params.dag_id)
    return PlanStep(op="pause_pipeline", params={"dag_id": params.dag_id})


def _rerun_targets(p: RerunParams) -> list[str]:
    return [f"task:{t}" for t in p.task_ids]


OPERATIONS: dict[str, Operation] = {
    op.name: op
    for op in (
        Operation("none", NoParams, Level.READ_ONLY, lambda p: [], _noop, "Take no action; keep monitoring."),
        Operation(
            "escalate",
            EscalateParams,
            Level.READ_ONLY,
            lambda p: [],
            _escalate,
            "Hand the incident to a human with the reason and evidence.",
        ),
        Operation(
            "pause_pipeline",
            DagParams,
            Level.AUTOMATIC,
            lambda p: [f"dag:{p.dag_id}"],
            _pause,
            "Stop scheduling a DAG.",
        ),
        Operation(
            "resume_pipeline",
            DagParams,
            Level.AUTOMATIC,
            lambda p: [f"dag:{p.dag_id}"],
            _resume,
            "Resume a paused DAG.",
        ),
        Operation(
            "retry_task",
            RerunParams,
            Level.AUTOMATIC,
            _rerun_targets,
            _rerun,
            "Re-run tasks for one interval (idempotent tasks only).",
        ),
        Operation(
            "rerun_tasks",
            RerunParams,
            Level.SANDBOX_AND_POLICY,
            _rerun_targets,
            _rerun,
            "Re-run tasks for one interval, optionally recomputing given dates.",
        ),
        Operation(
            "rollback_table",
            RollbackParams,
            Level.SANDBOX_AND_POLICY,
            lambda p: [p.table],
            _rollback,
            "Make an earlier Iceberg snapshot current, restoring its bronze checkpoint.",
        ),
        Operation(
            "quarantine_partition",
            QuarantineParams,
            Level.SANDBOX_AND_POLICY,
            lambda p: [p.table],
            _quarantine,
            "Move a silver table's partitions to its quarantine table.",
        ),
        Operation(
            "replay_topic",
            ReplayParams,
            Level.SANDBOX_AND_POLICY,
            lambda p: [f"topic:{p.topic}"],
            _replay,
            "Reset a consumer group's offsets so records are processed again.",
        ),
        Operation(
            "backfill",
            RerunParams,
            Level.HUMAN_APPROVAL,
            _rerun_targets,
            _rerun,
            "Recompute gold models for a list of dates.",
        ),
    )
}

# Inverse-only operation: produced by rollback and quarantine, rejected if it appears in a plan.
INTERNAL: dict[str, Callable[[RecoveryContext, dict[str, Any]], None]] = {
    "_restore_snapshot": _restore_snapshot
}


def parse(step: PlanStep) -> tuple[Operation, Any]:
    if step.op not in OPERATIONS:
        raise ValueError(f"operation {step.op!r} is not in the allowlist")
    operation = OPERATIONS[step.op]
    return operation, operation.params.model_validate(step.params)


def run_step(ctx: RecoveryContext, step: PlanStep) -> PlanStep | None:
    if step.op in INTERNAL:
        INTERNAL[step.op](ctx, step.params)
        return None
    operation, params = parse(step)
    return operation.apply(ctx, params)
