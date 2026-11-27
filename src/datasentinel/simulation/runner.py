"""Drives the synthetic enterprise and its pipelines hour by hour under simulated time."""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from datasentinel.core.clock import SimulatedClock, ensure_utc
from datasentinel.core.config import Settings
from datasentinel.core.ids import stable_id
from datasentinel.eventlog import SqliteEventLog
from datasentinel.lakehouse import Lakehouse
from datasentinel.lineage import LineageGraph, build_lineage
from datasentinel.lineage.graph import TaskEdges
from datasentinel.orchestration import DagRunResult, Orchestrator, RunHook, Task, TaskContext, TaskResult
from datasentinel.pipelines.dag import CONSUMERS, EnterprisePipelines, build_enterprise_dag
from datasentinel.simulation.enterprise import HOUR, Enterprise, EnterpriseConfig
from datasentinel.storage import OperationalStore

_BASE_SECONDS = {"ingest": 20.0, "silver": 45.0, "gold": 30.0}


@dataclass(frozen=True)
class CapacityModel:
    """Assigns each successful attempt a simulated duration: fixed cost + per-row cost, with noise.

    Runs as the first hook so later hooks (chaos slowdowns) scale the modelled duration.
    """

    seed: int
    per_row_seconds: float = 0.004
    noise_sigma: float = 0.15

    def before_attempt(self, task: Task, ctx: TaskContext) -> None:
        return None

    def after_attempt(self, task: Task, ctx: TaskContext, result: TaskResult) -> TaskResult:
        base = _BASE_SECONDS.get(task.task_id.split("_", 1)[0], 30.0)
        rng = random.Random(stable_id(self.seed, task.task_id, ctx.interval_start.isoformat(), ctx.attempt))
        noise = math.exp(rng.gauss(0.0, self.noise_sigma))
        rows = max(result.rows_in, result.rows_out)
        return replace(result, duration_s=(base + rows * self.per_row_seconds) * noise)


class Simulation:
    def __init__(
        self,
        settings: Settings,
        config: EnterpriseConfig,
        *,
        hooks: Sequence[RunHook] = (),
    ) -> None:
        settings.ensure_dirs()
        self.settings = settings
        self.config = config
        self.clock = SimulatedClock(config.start)
        self.event_log = SqliteEventLog(settings.event_log_path)
        self.lakehouse = Lakehouse(settings.catalog_uri, settings.warehouse_path)
        self.store = OperationalStore(settings.operational_db_url)
        self.enterprise = Enterprise(config)
        self.pipelines: EnterprisePipelines = build_enterprise_dag(
            self.event_log,
            self.lakehouse,
            self.store,
            self.clock,
            partitions=settings.event_log_partitions,
            batch_size=settings.ingestion_batch_size,
        )
        self.capacity = CapacityModel(config.seed)
        self.orchestrator = Orchestrator(
            self.store, self.clock, hooks=[self.capacity, *hooks], default_retries=settings.max_task_retries
        )
        self.hour = ensure_utc(config.start)

    def step(self) -> DagRunResult:
        """Generate one hour of business activity, then run that hour's pipelines."""
        self.enterprise.step(self.event_log, self.hour)
        self.clock.set(self.hour + HOUR)
        result = self.orchestrator.run(self.pipelines.dag, self.hour)
        self.hour += HOUR
        return result

    def run(self, hours: int, on_hour: Callable[[DagRunResult], None] | None = None) -> list[DagRunResult]:
        results = []
        for _ in range(hours):
            result = self.step()
            results.append(result)
            if on_hour is not None:
                on_hour(result)
        return results

    def declared_lineage(self) -> LineageGraph:
        """Lineage from the DAG definition (before any run has recorded observed lineage)."""
        edges = [TaskEdges(t.task_id, tuple(t.inputs), tuple(t.outputs)) for t in self.pipelines.dag.tasks]
        return build_lineage(edges, CONSUMERS)

    @property
    def now(self) -> datetime:
        return self.clock.now()

    def close(self) -> None:
        self.event_log.close()
        self.lakehouse.close()
        self.store.close()
