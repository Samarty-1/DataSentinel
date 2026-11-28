"""Controlled fault injection.

Faults act only on the simulated enterprise: data faults rewrite events before they reach the event
log (through :class:`~datasentinel.simulation.enterprise.Enterprise` transforms), pipeline faults
act through orchestrator hooks, and :class:`BadTransformation` corrupts a table right after its task
writes it. Every fault is written to the ground-truth store when installed. Randomness is derived
from ``(fault_id, event content)`` so a campaign replays identically.

Kill switch: :meth:`ChaosEngine.stop` disables every fault immediately.
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, ClassVar

import pyarrow as pa
import pyarrow.compute as pc

from datasentinel.core.errors import PermanentError, TransientError
from datasentinel.core.ids import stable_id
from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.expressions import col_in
from datasentinel.lineage import INFRA_NODE, LineageGraph
from datasentinel.orchestration import Task, TaskContext, TaskResult
from datasentinel.simulation.enterprise import Delay, Duplicate, TransformResult
from datasentinel.simulation.ground_truth import FaultRecord, GroundTruthStore


class InjectedFault(TransientError):
    """Raised by a transient crash fault."""


class InjectedPermanentFault(PermanentError):
    """Raised by a permanent crash fault."""


def _coin(*parts: object) -> float:
    return random.Random(stable_id(*parts)).random()


@dataclass(frozen=True)
class Fault:
    fault_id: str
    start: datetime
    end: datetime
    severity: float = 1.0

    kind: ClassVar[str] = "fault"
    symptoms: ClassVar[tuple[str, ...]] = ()
    recoveries: ClassVar[tuple[str, ...]] = ("escalate",)

    def active(self, moment: datetime) -> bool:
        return self.start <= moment < self.end

    @property
    def root_cause(self) -> str:
        raise NotImplementedError

    def params(self) -> dict[str, Any]:
        skip = {"fault_id", "start", "end", "severity"}
        return {k: v for k, v in self.__dict__.items() if k not in skip}


# Data faults ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class DataFault(Fault):
    topic: str = "orders"

    @property
    def root_cause(self) -> str:
        return f"topic:{self.topic}"

    def hit(self, payload: dict[str, Any], rate: float) -> bool:
        return _coin(self.fault_id, json.dumps(payload, sort_keys=True)) < rate

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        raise NotImplementedError


@dataclass(frozen=True)
class SchemaDrift(DataFault):
    """The producer renames a field."""

    field_name: str = "customer_id"
    new_name: str = "customerId"
    kind: ClassVar[str] = "schema_drift"
    symptoms: ClassVar[tuple[str, ...]] = ("dlq_rate", "rows_valid", "profile.rows")
    recoveries: ClassVar[tuple[str, ...]] = ("pause_pipeline", "escalate")

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        if self.field_name in payload and self.hit(payload, self.severity):
            payload[self.new_name] = payload.pop(self.field_name)
        return payload


@dataclass(frozen=True)
class NullInjection(DataFault):
    field_name: str = "customer_id"
    kind: ClassVar[str] = "null_injection"
    symptoms: ClassVar[tuple[str, ...]] = ("dlq_rate", "rows_valid")
    recoveries: ClassVar[tuple[str, ...]] = ("escalate",)

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        if self.field_name in payload and self.hit(payload, self.severity):
            payload[self.field_name] = None
        return payload


@dataclass(frozen=True)
class DuplicateEvents(DataFault):
    copies: int = 3
    kind: ClassVar[str] = "duplicate_events"
    symptoms: ClassVar[tuple[str, ...]] = ("records_polled", "duplicates_merged")
    recoveries: ClassVar[tuple[str, ...]] = ("none",)

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        return Duplicate(self.copies) if self.hit(payload, self.severity) else payload


@dataclass(frozen=True)
class VolumeDrop(DataFault):
    """A share of events never reaches the log; severity 1.0 is a full source outage."""

    kind: ClassVar[str] = "volume_drop"
    symptoms: ClassVar[tuple[str, ...]] = ("records_polled", "rows_valid", "profile.rows", "rule.")
    recoveries: ClassVar[tuple[str, ...]] = ("escalate",)

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        return None if self.hit(payload, self.severity) else payload


@dataclass(frozen=True)
class ValueDrift(DataFault):
    """A numeric field is scaled (e.g. prices sent in cents, or a currency mix-up)."""

    field_name: str = "unit_price"
    factor: float = 2.5
    kind: ClassVar[str] = "value_drift"
    symptoms: ClassVar[tuple[str, ...]] = ("profile.mean.", "profile.p50.", "profile.p95.")
    recoveries: ClassVar[tuple[str, ...]] = ("quarantine_partition", "escalate")

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        value = payload.get(self.field_name)
        if (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            and self.hit(payload, self.severity)
        ):
            scaled = value * self.factor
            payload[self.field_name] = round(scaled, 2) if isinstance(value, float) else int(scaled)
        return payload


@dataclass(frozen=True)
class CategoryShift(DataFault):
    """A categorical field collapses towards one value (a broken default upstream)."""

    field_name: str = "channel"
    value: str = "store"
    kind: ClassVar[str] = "category_shift"
    symptoms: ClassVar[tuple[str, ...]] = ("profile.share.",)
    recoveries: ClassVar[tuple[str, ...]] = ("escalate",)

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        if self.field_name in payload and self.hit(payload, self.severity):
            payload[self.field_name] = self.value
        return payload


@dataclass(frozen=True)
class InvalidValues(DataFault):
    """Values that pass the structure check but break the contract's semantics."""

    field_name: str = "quantity"
    value: Any = 0
    kind: ClassVar[str] = "invalid_values"
    symptoms: ClassVar[tuple[str, ...]] = ("quarantine_rate", "rows_quarantined", "rows_valid")
    recoveries: ClassVar[tuple[str, ...]] = ("reprocess_quarantine", "escalate")

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        if self.field_name in payload and self.hit(payload, self.severity):
            payload[self.field_name] = self.value
        return payload


@dataclass(frozen=True)
class TimestampShift(DataFault):
    """Event timestamps arrive shifted (a timezone or clock bug at the producer)."""

    field_name: str = "order_ts"
    shift_hours: float = -30 * 24
    kind: ClassVar[str] = "timestamp_shift"
    symptoms: ClassVar[tuple[str, ...]] = ("late_rows", "partitions_touched", "rule.")
    recoveries: ClassVar[tuple[str, ...]] = ("quarantine_partition", "escalate")

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        value = payload.get(self.field_name)
        if isinstance(value, str) and self.hit(payload, self.severity):
            shifted = datetime.fromisoformat(value) + timedelta(hours=self.shift_hours)
            payload[self.field_name] = shifted.isoformat()
        return payload


@dataclass(frozen=True)
class LateArrival(DataFault):
    delay_hours: float = 6.0
    kind: ClassVar[str] = "late_arrival"
    symptoms: ClassVar[tuple[str, ...]] = ("records_polled", "late_rows", "rule.")
    recoveries: ClassVar[tuple[str, ...]] = ("none", "rerun_downstream")

    def apply(self, payload: dict[str, Any]) -> TransformResult:
        return Delay(timedelta(hours=self.delay_hours)) if self.hit(payload, self.severity) else payload


# Pipeline faults ------------------------------------------------------------------------------


@dataclass(frozen=True)
class PipelineFault(Fault):
    task_id: str = "silver_orders"

    @property
    def root_cause(self) -> str:
        return f"task:{self.task_id}"

    def applies(self, task: Task, ctx: TaskContext) -> bool:
        # Active by *execution* time: a rerun of an old interval after the fault has ended runs the
        # fixed code. In scheduled runs the clock equals the interval end, so both readings agree.
        return task.task_id == self.task_id and self.active(ctx.clock.now())

    def before_attempt(self, task: Task, ctx: TaskContext) -> None:
        return None

    def after_attempt(self, task: Task, ctx: TaskContext, result: TaskResult) -> TaskResult:
        return result


@dataclass(frozen=True)
class TaskCrash(PipelineFault):
    permanent: bool = False
    kind: ClassVar[str] = "task_crash"
    symptoms: ClassVar[tuple[str, ...]] = ("failed", "attempts", "rule.", "consumer_lag")
    recoveries: ClassVar[tuple[str, ...]] = ("retry_task", "rerun_downstream")

    def before_attempt(self, task: Task, ctx: TaskContext) -> None:
        if self.applies(task, ctx) and _coin(self.fault_id, ctx.interval_start, ctx.attempt) < self.severity:
            error = InjectedPermanentFault if self.permanent else InjectedFault
            raise error(f"injected crash in {task.task_id}")


@dataclass(frozen=True)
class TaskSlowdown(PipelineFault):
    factor: float = 8.0
    kind: ClassVar[str] = "task_slowdown"
    symptoms: ClassVar[tuple[str, ...]] = ("duration_s", "finish_delay_s")
    recoveries: ClassVar[tuple[str, ...]] = ("none", "escalate")

    def after_attempt(self, task: Task, ctx: TaskContext, result: TaskResult) -> TaskResult:
        if not self.applies(task, ctx) or result.duration_s is None:
            return result
        return replace(result, duration_s=result.duration_s * self.factor)


@dataclass(frozen=True)
class ResourcePressure(PipelineFault):
    """Shared compute is saturated: every task slows down and some attempts fail."""

    task_id: str = "*"
    factor: float = 4.0
    failure_rate: float = 0.25
    kind: ClassVar[str] = "resource_pressure"
    symptoms: ClassVar[tuple[str, ...]] = ("duration_s", "finish_delay_s", "attempts")
    recoveries: ClassVar[tuple[str, ...]] = ("pause_pipeline", "escalate")

    @property
    def root_cause(self) -> str:
        return INFRA_NODE

    def applies(self, task: Task, ctx: TaskContext) -> bool:
        return self.active(ctx.clock.now())

    def before_attempt(self, task: Task, ctx: TaskContext) -> None:
        if self.applies(task, ctx) and _coin(self.fault_id, task.task_id, ctx.interval_start, ctx.attempt) < (
            self.failure_rate * self.severity
        ):
            raise InjectedFault(f"resource exhaustion in {task.task_id}")

    def after_attempt(self, task: Task, ctx: TaskContext, result: TaskResult) -> TaskResult:
        if not self.applies(task, ctx) or result.duration_s is None:
            return result
        return replace(result, duration_s=result.duration_s * (1 + (self.factor - 1) * self.severity))


@dataclass(frozen=True)
class BadTransformation(PipelineFault):
    """A buggy deploy of a silver task scales one column of the rows it writes.

    The task's input profile (on the bronze table) stays normal: only what it committed, and
    everything downstream, is wrong.
    """

    table: str = "silver.orders"
    column: str = "unit_price"
    factor: float = 10.0
    kind: ClassVar[str] = "bad_transformation"
    symptoms: ClassVar[tuple[str, ...]] = (
        "profile.mean.",
        "profile.p50.",
        "profile.p95.",
        "revenue_per_unit",
        "captured_per_order",
    )
    recoveries: ClassVar[tuple[str, ...]] = ("rollback_table", "rerun_downstream")
    lakehouse: Lakehouse | None = field(default=None, compare=False, repr=False)

    def params(self) -> dict[str, Any]:
        out = super().params()
        out.pop("lakehouse", None)
        return out

    def after_attempt(self, task: Task, ctx: TaskContext, result: TaskResult) -> TaskResult:
        dates = [datetime.fromisoformat(d).date() for d in result.meta.get("dates", [])]
        if not self.applies(task, ctx) or not dates or self.lakehouse is None:
            return result
        data = self.lakehouse.read(self.table, row_filter=col_in("event_date", dates))
        fresh = pc.equal(
            data.column("_ingest_time"), pa.scalar(ctx.interval_end, data.schema.field("_ingest_time").type)
        )
        scaled = pc.if_else(
            fresh, pc.multiply(data.column(self.column), self.factor), data.column(self.column)
        )
        index = data.schema.get_field_index(self.column)
        corrupted = data.set_column(
            index, data.schema.field(self.column), scaled.cast(data.schema.field(self.column).type)
        )
        self.lakehouse.replace_partitions(self.table, corrupted, "event_date", dates)
        return result


@dataclass(frozen=True)
class StuckPartition(PipelineFault):
    """One partition of a topic stops being consumed: a stuck consumer or an unavailable leader.

    The other partitions flow normally, so volume drops by about one partition's share while consumer
    lag grows. When the fault ends the partition resumes and its backlog arrives at once.
    """

    task_id: str = "ingest_orders"
    partition: int = 0
    kind: ClassVar[str] = "stuck_partition"
    symptoms: ClassVar[tuple[str, ...]] = ("consumer_lag", "records_polled", "rows_valid", "profile.rows")
    recoveries: ClassVar[tuple[str, ...]] = ("retry_task", "escalate")
    ingestion: Any = field(default=None, compare=False, repr=False)  # the topic's BronzeIngestion

    def params(self) -> dict[str, Any]:
        out = super().params()
        out.pop("ingestion", None)
        return out

    def before_attempt(self, task: Task, ctx: TaskContext) -> None:
        if task.task_id != self.task_id or self.ingestion is None:
            return
        if self.active(ctx.clock.now()):
            self.ingestion.paused.add(self.partition)
        else:
            self.ingestion.paused.discard(self.partition)


DATA_FAULTS = (
    SchemaDrift,
    NullInjection,
    DuplicateEvents,
    VolumeDrop,
    ValueDrift,
    CategoryShift,
    InvalidValues,
    TimestampShift,
    LateArrival,
)
PIPELINE_FAULTS = (TaskCrash, TaskSlowdown, ResourcePressure, BadTransformation, StuckPartition)
ALL_FAULTS = DATA_FAULTS + PIPELINE_FAULTS


# Engine ---------------------------------------------------------------------------------------


class ChaosEngine:
    """Installs faults into a simulation and records them as ground truth."""

    def __init__(self, faults: Sequence[Fault], campaign: str, held_out: Sequence[str] = ()) -> None:
        ids = [f.fault_id for f in faults]
        if len(ids) != len(set(ids)):
            raise ValueError("fault ids must be unique")
        self.faults = list(faults)
        self.campaign = campaign
        self.held_out = set(held_out)
        self.stopped = False

    def stop(self) -> None:
        """Kill switch: every fault stops acting immediately."""
        self.stopped = True

    def record(self, store: GroundTruthStore, lineage: LineageGraph) -> None:
        for fault in self.faults:
            root = fault.root_cause
            affected = sorted(lineage.downstream(root)) if root in lineage.graph else []
            store.record(
                FaultRecord(
                    fault_id=fault.fault_id,
                    campaign=self.campaign,
                    kind=fault.kind,
                    root_cause=root,
                    start=fault.start,
                    end=fault.end,
                    severity=fault.severity,
                    params=fault.params(),
                    affected_nodes=tuple(affected),
                    affected_consumers=tuple(sorted(lineage.consumers_affected(root))) if affected else (),
                    expected_symptoms=fault.symptoms,
                    valid_recoveries=fault.recoveries,
                    held_out=fault.fault_id in self.held_out,
                )
            )

    # enterprise transform --------------------------------------------------------------------

    def transform(self, topic: str, publish_at: datetime, payload: dict[str, Any]) -> TransformResult:
        if self.stopped:
            return payload
        outcome: TransformResult = payload
        for fault in self.faults:
            if isinstance(fault, DataFault) and fault.topic == topic and fault.active(publish_at):
                if not isinstance(outcome, dict):
                    break
                outcome = fault.apply(outcome)
        return outcome

    # orchestrator hook -----------------------------------------------------------------------

    def before_attempt(self, task: Task, ctx: TaskContext) -> None:
        if self.stopped:
            return
        for fault in self.faults:
            if isinstance(fault, PipelineFault):
                fault.before_attempt(task, ctx)

    def after_attempt(self, task: Task, ctx: TaskContext, result: TaskResult) -> TaskResult:
        if self.stopped:
            return result
        for fault in self.faults:
            if isinstance(fault, PipelineFault):
                result = fault.after_attempt(task, ctx, result)
        return result
