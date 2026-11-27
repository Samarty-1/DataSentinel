"""Sandbox validation of a plan before it touches real tables.

Lakehouse-only steps (``rollback_table``, ``quarantine_partition``) are simulated exactly on copies of
the affected tables in a throwaway catalog, and the plan's checks run on those copies. Steps that run
pipelines (reruns, backfills, replays) are not simulated; their preconditions are checked instead
(tasks exist, the interval is not in the future, inputs hold data). Checks on tables the sandbox
does not hold are reported as deferred, to be evaluated after execution. Nothing is reported as
passing that was not evaluated.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.expressions import col_in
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
    result = SandboxResult()
    root = Path(tempfile.mkdtemp(prefix="ds-sandbox-"))
    sandbox = Lakehouse(f"sqlite:///{(root / 'catalog.db').as_posix()}", root / "warehouse")
    try:
        copied: set[str] = set()

        def copy(table: str) -> None:
            if table in copied:
                return
            source = ctx.lakehouse.table(table)
            spec_fields = [f.name for f in source.spec().fields]
            sandbox.ensure_table(
                table, source.schema().as_arrow(), partition_by=spec_fields[0] if spec_fields else None
            )
            sandbox.append(table, ctx.lakehouse.read(table))
            copied.add(table)

        for index, step in enumerate(plan.steps):
            try:
                _, params = parse(step)
            except Exception as exc:  # noqa: BLE001 - reported as a sandbox problem
                result.problems.append(f"step {index}: {exc}")
                continue
            if isinstance(params, RollbackParams):
                if params.snapshot_id not in {s.snapshot_id for s in ctx.lakehouse.snapshots(params.table)}:
                    result.problems.append(
                        f"step {index}: {params.table} has no snapshot {params.snapshot_id}"
                    )
                    continue
                copy(params.table)
                sandbox.overwrite_all(
                    params.table, ctx.lakehouse.read(params.table, snapshot_id=params.snapshot_id)
                )
                result.simulated_steps.append(index)
            elif isinstance(params, QuarantineParams):
                copy(params.table)
                empty = sandbox.arrow_schema(params.table).empty_table()
                sandbox.replace_partitions(params.table, empty, "event_date", list(params.dates))
                result.simulated_steps.append(index)
            elif isinstance(params, RerunParams):
                result.problems += _rerun_preconditions(index, params, ctx)
                result.precondition_steps.append(index)
            elif isinstance(params, ReplayParams):
                try:
                    ctx.event_log.end_offsets(params.topic)
                except KeyError:
                    result.problems.append(f"step {index}: unknown topic {params.topic}")
                result.precondition_steps.append(index)
            else:
                result.precondition_steps.append(index)
        for check in plan.checks:
            if check.table is not None and check.table not in copied:
                result.checks.append(
                    CheckResult(check, None, None, f"{check.table} not in sandbox; deferred")
                )
                continue
            result.checks.append(evaluate(check, sandbox, ctx.clock, quality))
    finally:
        sandbox.close()
        shutil.rmtree(root, ignore_errors=True)
    return result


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
