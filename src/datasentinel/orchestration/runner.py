"""Runs one DAG interval: topological order, retries, upstream-failure propagation, run records.

Task timing is laid out on a virtual timeline that starts at the interval end (when an hourly batch
can first run), so durations, retry backoff and SLA breaches are reproducible under simulated time.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from datasentinel.contracts import MetricPoint, RunStatus, TaskRun
from datasentinel.core.clock import Clock, ensure_utc
from datasentinel.core.errors import PermanentError
from datasentinel.core.ids import stable_id
from datasentinel.core.logging import get_logger
from datasentinel.core.metrics import Telemetry
from datasentinel.orchestration.dag import DAG, Task, TaskContext, TaskResult
from datasentinel.storage import OperationalStore

log = get_logger(__name__)


class RunHook(Protocol):
    """Extension point used by the chaos engine and by tests."""

    def before_attempt(self, task: Task, ctx: TaskContext) -> None:
        """May raise to fail the attempt."""
        ...

    def after_attempt(self, task: Task, ctx: TaskContext, result: TaskResult) -> TaskResult:
        """May replace the result (for example, to stretch its duration)."""
        ...


@dataclass
class DagRunResult:
    dag_id: str
    interval_start: datetime
    runs: list[TaskRun] = field(default_factory=list)
    results: dict[str, TaskResult] = field(default_factory=dict)

    def final(self, task_id: str) -> TaskRun:
        return [r for r in self.runs if r.task_id == task_id][-1]

    @property
    def succeeded(self) -> bool:
        finals = {r.task_id: r for r in self.runs}
        return all(r.status is RunStatus.SUCCESS for r in finals.values())


class Orchestrator:
    def __init__(
        self,
        store: OperationalStore,
        clock: Clock,
        *,
        default_retries: int = 2,
        hooks: Sequence[RunHook] = (),
        telemetry: Telemetry | None = None,
    ) -> None:
        self.store = store
        self.clock = clock
        self.default_retries = default_retries
        self.hooks = list(hooks)
        self.telemetry = telemetry or Telemetry()
        self._runs = self.telemetry.counter("task_runs_total", "task attempts", ("dag", "task", "status"))
        self._paused: set[str] = set()
        # Sequence continues from the store so re-running an interval never reuses a run id.
        self._seq = store.count_runs()

    def _next_run_id(self, dag_id: str, task_id: str, interval_start: datetime, attempt: int) -> str:
        self._seq += 1
        return stable_id(dag_id, task_id, interval_start.isoformat(), attempt, self._seq)

    def pause(self, dag_id: str) -> None:
        self._paused.add(dag_id)

    def resume(self, dag_id: str) -> None:
        self._paused.discard(dag_id)

    def is_paused(self, dag_id: str) -> bool:
        return dag_id in self._paused

    def run(
        self,
        dag: DAG,
        interval_start: datetime,
        only: set[str] | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> DagRunResult:
        """Run one interval of ``dag``.

        ``only`` restricts the run to a subset of tasks and ``params`` reaches every task context; both
        exist for backfills and recovery reruns.
        """
        interval_start = ensure_utc(interval_start)
        interval_end = interval_start + dag.schedule
        result = DagRunResult(dag.dag_id, interval_start)
        if self.is_paused(dag.dag_id):
            log.info("dag paused; skipping", extra={"dag": dag.dag_id})
            return result
        cursor = interval_end
        status: dict[str, RunStatus] = {}
        for task in dag.tasks:
            if only is not None and task.task_id not in only:
                continue
            blocked = [u for u in task.upstream if status.get(u, RunStatus.SUCCESS) is not RunStatus.SUCCESS]
            if blocked:
                run = self._record(
                    self._next_run_id(dag.dag_id, task.task_id, interval_start, 1),
                    dag,
                    task,
                    interval_start,
                    interval_end,
                    1,
                    RunStatus.UPSTREAM_FAILED,
                    cursor,
                    cursor,
                    TaskResult(),
                    f"upstream failed: {', '.join(blocked)}",
                )
                result.runs.append(run)
                status[task.task_id] = run.status
                self.store.record_metrics(_task_metrics(run, failed=True))
                continue
            run, task_result, cursor = self._run_task(
                dag, task, interval_start, interval_end, cursor, result, dict(params or {})
            )
            status[task.task_id] = run.status
            if task_result is not None:
                result.results[task.task_id] = task_result
        return result

    def _run_task(
        self,
        dag: DAG,
        task: Task,
        interval_start: datetime,
        interval_end: datetime,
        cursor: datetime,
        result: DagRunResult,
        params: dict[str, Any],
    ) -> tuple[TaskRun, TaskResult | None, datetime]:
        retries = self.default_retries if task.retries is None else task.retries
        upstream = {u: result.results[u] for u in task.upstream if u in result.results}
        for attempt in range(1, retries + 2):
            ctx = TaskContext(
                dag_id=dag.dag_id,
                task_id=task.task_id,
                run_id=self._next_run_id(dag.dag_id, task.task_id, interval_start, attempt),
                interval_start=interval_start,
                interval_end=interval_end,
                attempt=attempt,
                clock=self.clock,
                upstream=upstream,
                params=params,
            )
            wall_start = time.perf_counter()
            try:
                for hook in self.hooks:
                    hook.before_attempt(task, ctx)
                outcome = task.fn(ctx)
                for hook in self.hooks:
                    outcome = hook.after_attempt(task, ctx, outcome)
            except Exception as exc:  # noqa: BLE001 - every task failure is recorded, never swallowed
                elapsed = timedelta(seconds=time.perf_counter() - wall_start)
                permanent = isinstance(exc, PermanentError)
                run = self._record(
                    ctx.run_id,
                    dag,
                    task,
                    interval_start,
                    interval_end,
                    attempt,
                    RunStatus.FAILED,
                    cursor,
                    cursor + elapsed,
                    TaskResult(),
                    f"{type(exc).__name__}: {exc}",
                )
                result.runs.append(run)
                log.warning(
                    "task attempt failed",
                    extra={"dag": dag.dag_id, "task": task.task_id, "attempt": attempt, "error": run.error},
                )
                cursor = run.ended_at + task.retry_delay * 2 ** (attempt - 1)
                if permanent or attempt == retries + 1:
                    self.store.record_metrics(_task_metrics(run, failed=True))
                    return run, None, cursor
                continue
            duration = timedelta(
                seconds=outcome.duration_s
                if outcome.duration_s is not None
                else time.perf_counter() - wall_start
            )
            run = self._record(
                ctx.run_id,
                dag,
                task,
                interval_start,
                interval_end,
                attempt,
                RunStatus.SUCCESS,
                cursor,
                cursor + duration,
                outcome,
                None,
            )
            result.runs.append(run)
            self.store.record_metrics((*outcome.metrics, *_task_metrics(run, failed=False)))
            return run, outcome, run.ended_at
        raise AssertionError("unreachable")  # pragma: no cover

    def _record(
        self,
        run_id: str,
        dag: DAG,
        task: Task,
        interval_start: datetime,
        interval_end: datetime,
        attempt: int,
        status: RunStatus,
        started: datetime,
        ended: datetime,
        outcome: TaskResult,
        error: str | None,
    ) -> TaskRun:
        run = TaskRun(
            run_id=run_id,
            dag_id=dag.dag_id,
            task_id=task.task_id,
            interval_start=interval_start,
            interval_end=interval_end,
            attempt=attempt,
            status=status,
            started_at=started,
            ended_at=ended,
            rows_in=outcome.rows_in,
            rows_out=outcome.rows_out,
            inputs=tuple(task.inputs),
            outputs=tuple(task.outputs),
            error=error,
        )
        self.store.record_run(run)
        self._runs.labels(dag=dag.dag_id, task=task.task_id, status=status.value).inc()
        return run


def task_entity(task_id: str) -> str:
    return f"task:{task_id}"


def _task_metrics(run: TaskRun, *, failed: bool) -> tuple[MetricPoint, ...]:
    """Per-task telemetry, timestamped at the interval end like every other pipeline metric."""
    entity = task_entity(run.task_id)
    ts = run.interval_end
    return (
        MetricPoint(entity=entity, metric="duration_s", ts=ts, value=run.duration_s),
        MetricPoint(entity=entity, metric="attempts", ts=ts, value=float(run.attempt)),
        MetricPoint(entity=entity, metric="failed", ts=ts, value=1.0 if failed else 0.0),
        MetricPoint(
            entity=entity,
            metric="finish_delay_s",
            ts=ts,
            value=(run.ended_at - run.interval_end).total_seconds(),
        ),
    )
