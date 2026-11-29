"""Sandbox validation of a plan before it touches real tables.

Lakehouse-only steps (``rollback_table``, ``quarantine_partition``) are simulated exactly on copies of
the affected tables in a throwaway catalog, and the plan's checks run on those copies.

Reruns are dry-run when the context can build the DAG against other resources (``sandbox_dag``):
the tasks' input and output tables and their checkpoints are copied into the sandbox, after any
earlier step of the plan was simulated there, and the tasks run against the copies with a throwaway
operational store and event log. A rerun that reads a topic (an ingest task) is not dry-run, because
consuming would move offsets; like replays and reruns without a factory, only its preconditions are
checked (tasks exist, the interval is not in the future, inputs hold data).

Checks on tables the sandbox does not hold are reported as deferred, to be evaluated after
execution. Nothing is reported as passing that was not evaluated.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from datasentinel.eventlog.sqlite import SqliteEventLog
from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.expressions import col_in
from datasentinel.orchestration import DAG, Orchestrator
from datasentinel.pipelines.silver import CHECKPOINT_PROPERTY
from datasentinel.quality import QualityChecks
from datasentinel.recovery.operations import (
    QuarantineParams,
    RecoveryContext,
    ReplayParams,
    RerunParams,
    RollbackParams,
    parse,
)
from datasentinel.recovery.plan import RecoveryPlan
from datasentinel.recovery.verification import CheckResult, evaluate
from datasentinel.storage import OperationalStore


@dataclass
class SandboxResult:
    simulated_steps: list[int] = field(default_factory=list)
    precondition_steps: list[int] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.problems and all(c.passed is not False for c in self.checks)

    @property
    def deferred_checks(self) -> int:
        return sum(1 for c in self.checks if c.passed is None)


def run_sandbox(
    plan: RecoveryPlan, ctx: RecoveryContext, quality: QualityChecks | None = None
) -> SandboxResult:
    root = Path(tempfile.mkdtemp(prefix="ds-sandbox-"))
    sandbox = _Sandbox(ctx, root)
    try:
        for index, step in enumerate(plan.steps):
            try:
                _, params = parse(step)
            except Exception as exc:  # noqa: BLE001 - reported as a sandbox problem
                sandbox.result.problems.append(f"step {index}: {exc}")
                continue
            sandbox.step(index, params)
        for check in plan.checks:
            if check.table is not None and check.table not in sandbox.copied:
                sandbox.result.checks.append(
                    CheckResult(check, None, None, f"{check.table} not in sandbox; deferred")
                )
                continue
            sandbox.result.checks.append(evaluate(check, sandbox.lakehouse, ctx.clock, quality))
        return sandbox.result
    finally:
        sandbox.close()
        shutil.rmtree(root, ignore_errors=True)


class _Sandbox:
    """Throwaway copies of what a plan touches: tables, checkpoints, and a DAG bound to them."""

    def __init__(self, ctx: RecoveryContext, root: Path) -> None:
        self.ctx = ctx
        self.result = SandboxResult()
        self.lakehouse = Lakehouse(f"sqlite:///{(root / 'catalog.db').as_posix()}", root / "warehouse")
        self.store = OperationalStore(f"sqlite:///{(root / 'operational.db').as_posix()}")
        self.events = SqliteEventLog(root / "events.db")
        self.dag: DAG | None = None
        self.copied: set[str] = set()
        self.seeded: set[str] = set()  # checkpoints already set in the sandbox store

    def close(self) -> None:
        self.events.close()
        self.store.close()
        self.lakehouse.close()

    def copy(self, table: str) -> None:
        if table in self.copied:
            return
        source = self.ctx.lakehouse.table(table)
        spec_fields = [f.name for f in source.spec().fields]
        self.lakehouse.ensure_table(
            table, source.schema().as_arrow(), partition_by=spec_fields[0] if spec_fields else None
        )
        self.lakehouse.append(table, self.ctx.lakehouse.read(table))
        self.copied.add(table)

    def seed(self, name: str, value: object) -> None:
        self.store.set_checkpoint(name, value, self.ctx.clock.now())
        self.seeded.add(name)

    def step(self, index: int, params: object) -> None:
        if isinstance(params, RollbackParams):
            self.rollback(index, params)
        elif isinstance(params, QuarantineParams):
            self.copy(params.table)
            empty = self.lakehouse.arrow_schema(params.table).empty_table()
            self.lakehouse.replace_partitions(params.table, empty, "event_date", list(params.dates))
            self.result.simulated_steps.append(index)
        elif isinstance(params, RerunParams):
            self.rerun(index, params)
        elif isinstance(params, ReplayParams):
            try:
                self.ctx.event_log.end_offsets(params.topic)
            except KeyError:
                self.result.problems.append(f"step {index}: unknown topic {params.topic}")
            self.result.precondition_steps.append(index)
        else:
            self.result.precondition_steps.append(index)

    def rollback(self, index: int, params: RollbackParams) -> None:
        target = next(
            (s for s in self.ctx.lakehouse.snapshots(params.table) if s.snapshot_id == params.snapshot_id),
            None,
        )
        if target is None:
            self.result.problems.append(f"step {index}: {params.table} has no snapshot {params.snapshot_id}")
            return
        self.copy(params.table)
        self.lakehouse.overwrite_all(
            params.table, self.ctx.lakehouse.read(params.table, snapshot_id=params.snapshot_id)
        )
        # As the real rollback does: the checkpoint travels with the snapshot.
        if params.restore_checkpoint and CHECKPOINT_PROPERTY in target.summary:
            self.seed(f"silver:{params.table}", json.loads(target.summary[CHECKPOINT_PROPERTY]))
        self.result.simulated_steps.append(index)

    def rerun(self, index: int, params: RerunParams) -> None:
        problems = _rerun_preconditions(index, params, self.ctx)
        self.result.problems += problems
        factory = self.ctx.sandbox_dag
        if problems or factory is None or _reads_topics(params, self.ctx):
            self.result.precondition_steps.append(index)
            return
        tasks = [self.ctx.dag.task(t) for t in params.task_ids]
        for table in sorted({t for task in tasks for t in (*task.inputs, *task.outputs)}):
            if self.ctx.lakehouse.exists(table):
                self.copy(table)
        for task in tasks:
            for output in task.outputs:
                name = f"silver:{output}"
                checkpoint = self.ctx.store.get_checkpoint(name)
                if name not in self.seeded and checkpoint is not None:
                    self.seed(name, checkpoint)
        try:
            if self.dag is None:
                self.dag = factory(self.events, self.lakehouse, self.store, self.ctx.clock)
            run = Orchestrator(self.store, self.ctx.clock).run(
                self.dag,
                params.interval_start,
                only=set(params.task_ids),
                params={"dates": [d.isoformat() for d in params.dates]},
            )
        except Exception as exc:  # noqa: BLE001 - reported as a sandbox problem
            self.result.problems.append(f"step {index}: dry run raised {type(exc).__name__}: {exc}")
            return
        if run.succeeded:
            self.result.simulated_steps.append(index)
        else:
            failed = sorted({f"{r.task_id}: {r.error}" for r in run.runs if r.status.value != "success"})
            self.result.problems.append(f"step {index}: dry run failed: {failed}")


def _reads_topics(params: RerunParams, ctx: RecoveryContext) -> bool:
    return any(
        source.startswith("topic:") for task_id in params.task_ids for source in ctx.dag.task(task_id).inputs
    )


def _rerun_preconditions(index: int, params: RerunParams, ctx: RecoveryContext) -> list[str]:
    problems = []
    unknown = set(params.task_ids) - set(ctx.dag.order)
    if unknown:
        problems.append(f"step {index}: unknown tasks {sorted(unknown)}")
    if params.interval_start + ctx.dag.schedule > ctx.clock.now():
        problems.append(f"step {index}: interval {params.interval_start.isoformat()} has not finished yet")
    for task_id in set(params.task_ids) & set(ctx.dag.order):
        for source in ctx.dag.task(task_id).inputs:
            if source.startswith("topic:") or not ctx.lakehouse.exists(source):
                continue
            if "event_date" not in ctx.lakehouse.arrow_schema(source).names:
                continue  # bronze is partitioned by ingest date; its rows are replayed by offset
            rows = (
                ctx.lakehouse.read(source, row_filter=col_in("event_date", params.dates))
                if params.dates
                else None
            )
            if rows is not None and rows.num_rows == 0:
                problems.append(f"step {index}: {source} has no rows for the requested dates")
    return problems
