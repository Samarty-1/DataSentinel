"""DAG and task definitions."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from graphlib import CycleError, TopologicalSorter
from typing import Any

from datasentinel.contracts import MetricPoint
from datasentinel.core.clock import Clock


@dataclass(frozen=True)
class TaskResult:
    rows_in: int = 0
    rows_out: int = 0
    metrics: tuple[MetricPoint, ...] = ()
    meta: Mapping[str, Any] = field(default_factory=dict)
    # Simulated duration; when None the orchestrator records measured wall time.
    duration_s: float | None = None


@dataclass(frozen=True)
class TaskContext:
    dag_id: str
    task_id: str
    run_id: str
    interval_start: datetime
    interval_end: datetime
    attempt: int
    clock: Clock
    upstream: Mapping[str, TaskResult]
    # Run parameters, for backfills and recovery reruns (for example ``{"dates": ["2026-01-20"]}``).
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Task:
    task_id: str
    fn: Callable[[TaskContext], TaskResult]
    upstream: Sequence[str] = ()
    inputs: Sequence[str] = ()
    outputs: Sequence[str] = ()
    retries: int | None = None
    retry_delay: timedelta = timedelta(minutes=1)
    sla: timedelta | None = None


class DAG:
    def __init__(self, dag_id: str, tasks: Sequence[Task], schedule: timedelta = timedelta(hours=1)) -> None:
        ids = [t.task_id for t in tasks]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"duplicate task ids: {sorted(duplicates)}")
        known = set(ids)
        for task in tasks:
            unknown = set(task.upstream) - known
            if unknown:
                raise ValueError(f"{task.task_id} depends on unknown tasks {sorted(unknown)}")
        sorter = TopologicalSorter({t.task_id: set(t.upstream) for t in tasks})
        try:
            order = list(sorter.static_order())
        except CycleError as exc:
            raise ValueError(f"cycle in {dag_id}: {exc.args[1]}") from exc
        self.dag_id = dag_id
        self.schedule = schedule
        self._tasks = {t.task_id: t for t in tasks}
        self.order: tuple[str, ...] = tuple(order)

    def task(self, task_id: str) -> Task:
        return self._tasks[task_id]

    @property
    def tasks(self) -> list[Task]:
        return [self._tasks[i] for i in self.order]

    def downstream(self, task_id: str) -> set[str]:
        """All transitive descendants of ``task_id``."""
        children: dict[str, set[str]] = {i: set() for i in self._tasks}
        for task in self._tasks.values():
            for parent in task.upstream:
                children[parent].add(task.task_id)
        seen: set[str] = set()
        stack = [task_id]
        while stack:
            for child in children[stack.pop()]:
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return seen
