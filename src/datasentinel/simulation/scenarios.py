"""Fault campaigns: one long run with spaced, non-overlapping incidents.

A campaign starts after a fault-free warm-up (so detectors have history), then injects one incident
every ``gap`` hours, each lasting ``duration`` hours, cycling through fault kinds so every kind is
covered. Held-out campaigns use a different seed and can add *combined* incidents: two simultaneous
faults with different root causes, a pattern never seen during tuning.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from datasentinel.lakehouse import Lakehouse
from datasentinel.simulation.chaos import (
    BadTransformation,
    CategoryShift,
    DuplicateEvents,
    Fault,
    InvalidValues,
    LateArrival,
    NullInjection,
    ResourcePressure,
    SchemaDrift,
    StuckPartition,
    TaskCrash,
    TaskSlowdown,
    TimestampShift,
    ValueDrift,
    VolumeDrop,
)

TOPICS = ("orders", "payments", "inventory", "shipments")
TASKS = (
    *(f"ingest_{t}" for t in TOPICS),
    *(f"silver_{t}" for t in TOPICS),
    "gold_daily_revenue",
    "gold_customer_features",
    "gold_inventory_position",
    "gold_shipment_sla",
)


@dataclass(frozen=True)
class FaultEnv:
    """Live objects some faults act through (absent when a campaign is only planned)."""

    lakehouse: Lakehouse | None = None
    ingestion: Mapping[str, Any] = field(default_factory=dict)  # topic -> BronzeIngestion


Factory = Callable[[random.Random, str, datetime, datetime, FaultEnv], Fault]


def _schema_drift(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    topic, field, new = rng.choice(
        [
            ("orders", "customer_id", "customerId"),
            ("payments", "amount", "amount_cents"),
            ("inventory", "warehouse_id", "warehouse"),
            ("shipments", "carrier", "carrier_name"),
        ]
    )
    return SchemaDrift(fid, start, end, severity=1.0, topic=topic, field_name=field, new_name=new)


def _nulls(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    topic, field = rng.choice(
        [("orders", "customer_id"), ("payments", "order_id"), ("inventory", "product_id")]
    )
    return NullInjection(fid, start, end, severity=rng.uniform(0.2, 0.8), topic=topic, field_name=field)


def _duplicates(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    return DuplicateEvents(
        fid, start, end, severity=rng.uniform(0.3, 0.9), topic=rng.choice(TOPICS), copies=rng.randint(2, 4)
    )


def _volume(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    return VolumeDrop(fid, start, end, severity=rng.choice([0.5, 0.8, 1.0]), topic=rng.choice(TOPICS))


def _value_drift(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    topic, field, factor = rng.choice(
        [
            ("orders", "unit_price", rng.uniform(2.5, 10)),
            ("orders", "unit_price", 0.1),
            ("payments", "amount", 100.0),
            ("orders", "quantity", 5.0),
        ]
    )
    return ValueDrift(
        fid, start, end, severity=rng.uniform(0.6, 1.0), topic=topic, field_name=field, factor=factor
    )


def _category(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    topic, field, value = rng.choice(
        [
            ("orders", "channel", "store"),
            ("orders", "currency", "EUR"),
            ("payments", "method", "wallet"),
            ("shipments", "carrier", "singpost"),
        ]
    )
    return CategoryShift(
        fid, start, end, severity=rng.uniform(0.5, 0.9), topic=topic, field_name=field, value=value
    )


def _invalid(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    topic, field, value = rng.choice(
        [
            ("orders", "quantity", 0),
            ("orders", "currency", "JPY"),
            ("payments", "status", "pending"),
            ("inventory", "warehouse_id", "WH-XX9"),
        ]
    )
    return InvalidValues(
        fid, start, end, severity=rng.uniform(0.2, 0.7), topic=topic, field_name=field, value=value
    )


def _timestamps(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    topic, field = rng.choice(
        [("orders", "order_ts"), ("payments", "payment_ts"), ("inventory", "movement_ts")]
    )
    return TimestampShift(
        fid,
        start,
        end,
        severity=rng.uniform(0.5, 1.0),
        topic=topic,
        field_name=field,
        shift_hours=rng.choice([-30 * 24, -8.0, 24 * 7]),
    )


def _late(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    return LateArrival(
        fid,
        start,
        end,
        severity=rng.uniform(0.4, 0.9),
        topic=rng.choice(TOPICS),
        delay_hours=rng.uniform(4, 12),
    )


def _crash(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    return TaskCrash(fid, start, end, severity=1.0, task_id=rng.choice(TASKS), permanent=rng.random() < 0.4)


def _slowdown(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    return TaskSlowdown(fid, start, end, severity=1.0, task_id=rng.choice(TASKS), factor=rng.uniform(5, 20))


def _pressure(rng: random.Random, fid: str, start: datetime, end: datetime, _: FaultEnv) -> Fault:
    return ResourcePressure(
        fid, start, end, severity=1.0, factor=rng.uniform(3, 6), failure_rate=rng.uniform(0.2, 0.5)
    )


def _bad_transform(rng: random.Random, fid: str, start: datetime, end: datetime, env: FaultEnv) -> Fault:
    task, table, column, factor = rng.choice(
        [
            ("silver_orders", "silver.orders", "unit_price", 10.0),
            ("silver_payments", "silver.payments", "amount", 0.01),
        ]
    )
    return BadTransformation(
        fid,
        start,
        end,
        severity=1.0,
        task_id=task,
        table=table,
        column=column,
        factor=factor,
        lakehouse=env.lakehouse,
    )


def _stuck(rng: random.Random, fid: str, start: datetime, end: datetime, env: FaultEnv) -> Fault:
    topic = rng.choice(TOPICS)
    return StuckPartition(
        fid,
        start,
        end,
        severity=1.0,
        task_id=f"ingest_{topic}",
        partition=rng.randrange(4),
        ingestion=env.ingestion.get(topic),
    )


FACTORIES: dict[str, Factory] = {
    "schema_drift": _schema_drift,
    "null_injection": _nulls,
    "duplicate_events": _duplicates,
    "volume_drop": _volume,
    "value_drift": _value_drift,
    "category_shift": _category,
    "invalid_values": _invalid,
    "timestamp_shift": _timestamps,
    "late_arrival": _late,
    "task_crash": _crash,
    "task_slowdown": _slowdown,
    "resource_pressure": _pressure,
    "bad_transformation": _bad_transform,
    "stuck_partition": _stuck,
}
# Kinds added after the evidence RCA ranker was designed. They are left out of campaigns by default
# (so out of tuning) and named explicitly for held-out campaigns, to test the ranker on failure modes
# it was not built around.
HELD_OUT_KINDS = frozenset({"stuck_partition"})
DEFAULT_KINDS = tuple(k for k in FACTORIES if k not in HELD_OUT_KINDS)


@dataclass(frozen=True)
class CampaignPlan:
    name: str
    faults: tuple[Fault, ...]
    combined_ids: tuple[str, ...]  # faults that share their window with another fault

    @property
    def end(self) -> datetime:
        return max(f.end for f in self.faults)


def plan_campaign(
    name: str,
    seed: int,
    start: datetime,
    *,
    warmup: timedelta = timedelta(days=14),
    incidents: int = 26,
    gap_hours: tuple[float, float] = (30, 54),
    duration_hours: tuple[float, float] = (2, 8),
    kinds: Sequence[str] | None = None,
    combined_rate: float = 0.0,
    lakehouse: Lakehouse | None = None,
    ingestion: Mapping[str, Any] | None = None,
) -> CampaignPlan:
    rng = random.Random(seed)
    env = FaultEnv(lakehouse, dict(ingestion or {}))
    chosen = list(kinds or DEFAULT_KINDS)
    unknown = set(chosen) - set(FACTORIES)
    if unknown:
        raise ValueError(f"unknown fault kinds: {sorted(unknown)}")
    order: list[str] = []
    while len(order) < incidents:
        block = chosen[:]
        rng.shuffle(block)
        order += block
    faults: list[Fault] = []
    combined: list[str] = []
    cursor = start + warmup
    for i, kind in enumerate(order[:incidents]):
        begin = cursor.replace(minute=0, second=0, microsecond=0) + timedelta(hours=rng.randint(0, 23))
        length = timedelta(hours=round(rng.uniform(*duration_hours)))
        fault = FACTORIES[kind](rng, f"{name}-{i:03d}-{kind}", begin, begin + length, env)
        faults.append(fault)
        if combined_rate and rng.random() < combined_rate:
            partner_kind = rng.choice([k for k in chosen if k != kind])
            partner = FACTORIES[partner_kind](
                rng, f"{name}-{i:03d}b-{partner_kind}", begin, begin + length, env
            )
            if partner.root_cause != fault.root_cause:
                faults.append(partner)
                combined += [fault.fault_id, partner.fault_id]
        cursor = begin + length + timedelta(hours=rng.uniform(*gap_hours))
    return CampaignPlan(name=name, faults=tuple(faults), combined_ids=tuple(combined))
