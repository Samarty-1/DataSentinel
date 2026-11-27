"""A seeded synthetic e-commerce and logistics enterprise.

Each simulated hour produces orders, payments, inventory movements and shipment updates on the event
log. Everything derives from ``(seed, hour index)``, so any hour regenerates identically regardless of
what ran before it. Events whose time falls after the current hour (a payment two minutes after a
23:59 order, a delivery three days later) wait in a schedule until their hour comes; a configurable
fraction is delivered late, hours after its event time.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np

from datasentinel.core.clock import ensure_utc
from datasentinel.core.ids import stable_id
from datasentinel.eventlog import OutgoingRecord
from datasentinel.eventlog.base import EventLog
from datasentinel.ingestion import envelope

TOPICS = ("orders", "payments", "inventory", "shipments")
HOUR = timedelta(hours=1)

# Relative order volume by hour of day (UTC+8 business, shown in UTC) and by weekday (Mon..Sun).
HOURLY_SHAPE = (
    0.9, 1.0, 1.1, 1.3, 1.5, 1.4, 1.2, 1.1, 1.0, 1.1, 1.3, 1.5,
    1.6, 1.4, 1.0, 0.7, 0.45, 0.3, 0.2, 0.2, 0.25, 0.35, 0.5, 0.7,
)  # fmt: skip
WEEKLY_SHAPE = (0.95, 0.9, 0.95, 1.0, 1.1, 1.3, 1.2)
CARRIERS = ("ninjavan", "dhl", "singpost")
CARRIER_DAYS = {"ninjavan": 2, "dhl": 3, "singpost": 4}
WAREHOUSES = ("WH-SG1", "WH-SG2", "WH-MY1")
CURRENCIES = ("SGD", "USD", "EUR")


@dataclass(frozen=True)
class Delay:
    """Transform outcome: publish this event ``by`` later than scheduled (at most once per event)."""

    by: timedelta


@dataclass(frozen=True)
class Duplicate:
    """Transform outcome: publish ``copies`` identical copies (same event id) of this event."""

    copies: int


# A transform may rewrite a payload, drop it (None), delay it or duplicate it. Used by the chaos engine.
TransformResult = dict[str, Any] | Delay | Duplicate | None
PayloadTransform = Callable[[str, datetime, dict[str, Any]], TransformResult]


@dataclass(frozen=True)
class PeakEvent:
    start: datetime
    end: datetime
    multiplier: float


@dataclass(frozen=True)
class EnterpriseConfig:
    seed: int = 42
    start: datetime = datetime(2026, 1, 5, tzinfo=UTC)
    customers: int = 2_000
    products: int = 200
    base_orders_per_hour: float = 120.0
    growth_per_day: float = 0.002
    cancel_rate: float = 0.04
    payment_failure_rate: float = 0.03
    payment_retry_rate: float = 0.7
    late_fraction: float = 0.02
    late_delay_hours: tuple[float, float] = (1.0, 6.0)
    peaks: tuple[PeakEvent, ...] = ()

    def __post_init__(self) -> None:
        if self.start.tzinfo is None:
            raise ValueError("EnterpriseConfig.start must be timezone-aware")


@dataclass(order=True)
class _Scheduled:
    publish_at: datetime
    seq: int
    topic: str = field(compare=False)
    key: str = field(compare=False)
    event_id: str = field(compare=False)
    event_time: datetime = field(compare=False)
    payload: dict[str, Any] = field(compare=False)


class Enterprise:
    def __init__(self, config: EnterpriseConfig) -> None:
        self.config = config
        self.origin = ensure_utc(config.start)
        master = np.random.default_rng(np.random.SeedSequence([config.seed, 0xC0FFEE]))
        self.customer_ids = [f"C{i:06d}" for i in range(config.customers)]
        self.customer_weights = _power_law(master, config.customers, 1.1)
        self.customer_currency = master.choice(len(CURRENCIES), size=config.customers, p=[0.8, 0.15, 0.05])
        self.customer_warehouse = master.choice(len(WAREHOUSES), size=config.customers, p=[0.5, 0.3, 0.2])
        self.product_ids = [f"P{i:05d}" for i in range(config.products)]
        self.product_weights = _power_law(master, config.products, 1.0)
        self.product_price = np.round(np.exp(master.normal(3.2, 0.8, size=config.products)), 2)
        self._schedule: list[_Scheduled] = []
        self._seq = 0
        self._delayed: set[int] = set()
        self.transforms: list[PayloadTransform] = []
        self.published: dict[str, int] = dict.fromkeys(TOPICS, 0)

    # volume ----------------------------------------------------------------------------------

    def expected_orders(self, hour_start: datetime) -> float:
        hour_start = ensure_utc(hour_start)
        days = (hour_start - self.origin).total_seconds() / 86_400
        rate = self.config.base_orders_per_hour * math.exp(self.config.growth_per_day * days)
        rate *= HOURLY_SHAPE[hour_start.hour] * WEEKLY_SHAPE[hour_start.weekday()]
        for peak in self.config.peaks:
            if peak.start <= hour_start < peak.end:
                rate *= peak.multiplier
        return rate

    def hour_index(self, hour_start: datetime) -> int:
        return int((ensure_utc(hour_start) - self.origin) // HOUR)

    # generation ------------------------------------------------------------------------------

    def step(self, event_log: EventLog, hour_start: datetime) -> dict[str, int]:
        """Generate the hour starting at ``hour_start`` and publish everything due before its end."""
        hour_start = ensure_utc(hour_start)
        self._generate(hour_start)
        return self._publish_due(event_log, hour_start + HOUR)

    def _rng(self, hour_start: datetime) -> np.random.Generator:
        return np.random.default_rng(np.random.SeedSequence([self.config.seed, self.hour_index(hour_start)]))

    def _generate(self, hour_start: datetime) -> None:
        rng = self._rng(hour_start)
        count = int(rng.poisson(self.expected_orders(hour_start)))
        offsets = np.sort(rng.uniform(0, 3600, size=count))
        customers = rng.choice(len(self.customer_ids), size=count, p=self.customer_weights)
        products = rng.choice(len(self.product_ids), size=count, p=self.product_weights)
        quantities = 1 + rng.poisson(0.6, size=count)
        for i in range(count):
            self._order(
                rng,
                hour_start + timedelta(seconds=float(offsets[i])),
                int(customers[i]),
                int(products[i]),
                int(quantities[i]),
            )
        if hour_start.hour % 6 == 0:
            self._restock(rng, hour_start)

    def _order(self, rng: np.random.Generator, ts: datetime, customer: int, product: int, qty: int) -> None:
        order_id = stable_id("order", self.config.seed, ts.isoformat(), customer, product)[:20]
        currency = CURRENCIES[int(self.customer_currency[customer])]
        price = float(self.product_price[product])
        cancelled = rng.random() < self.config.cancel_rate
        hour = ts.hour
        channel_p = [0.55, 0.35, 0.10] if 1 <= hour <= 13 else [0.6, 0.4, 0.0]
        channel = ("web", "app", "store")[int(rng.choice(3, p=channel_p))]
        self._emit(
            rng,
            "orders",
            order_id,
            ts,
            {
                "order_id": order_id,
                "customer_id": self.customer_ids[customer],
                "product_id": self.product_ids[product],
                "quantity": qty,
                "unit_price": price,
                "currency": currency,
                "channel": channel,
                "status": "cancelled" if cancelled else "placed",
                "order_ts": ts.isoformat(),
            },
            version="v1",
        )
        if cancelled:
            return
        warehouse = WAREHOUSES[int(self.customer_warehouse[customer])]
        self._emit(
            rng,
            "inventory",
            f"M-{order_id}",
            ts + timedelta(minutes=1),
            {
                "movement_id": f"M-{order_id}",
                "product_id": self.product_ids[product],
                "warehouse_id": warehouse,
                "delta": -qty,
                "reason": "sale",
                "movement_ts": (ts + timedelta(minutes=1)).isoformat(),
            },
        )
        amount = round(price * qty, 2)
        pay_ts = ts + timedelta(minutes=float(rng.uniform(0.5, 10)))
        captured = rng.random() >= self.config.payment_failure_rate
        self._payment(rng, order_id, 1, pay_ts, amount, currency, captured)
        if not captured:
            if rng.random() >= self.config.payment_retry_rate:
                return
            pay_ts += timedelta(minutes=5)
            self._payment(rng, order_id, 2, pay_ts, amount, currency, True)
        self._shipment(rng, order_id, ts, pay_ts)

    def _payment(
        self,
        rng: np.random.Generator,
        order_id: str,
        attempt: int,
        ts: datetime,
        amount: float,
        currency: str,
        captured: bool,
    ) -> None:
        payment_id = f"PAY-{order_id}-{attempt}"
        method = ("card", "paynow", "wallet")[int(rng.choice(3, p=[0.6, 0.3, 0.1]))]
        self._emit(
            rng,
            "payments",
            payment_id,
            ts,
            {
                "payment_id": payment_id,
                "order_id": order_id,
                "amount": amount,
                "currency": currency,
                "method": method,
                "status": "captured" if captured else "failed",
                "payment_ts": ts.isoformat(),
            },
        )

    def _shipment(
        self, rng: np.random.Generator, order_id: str, order_ts: datetime, pay_ts: datetime
    ) -> None:
        shipment_id = f"SHP-{order_id}"
        carrier = CARRIERS[int(rng.choice(3, p=[0.5, 0.3, 0.2]))]
        created = pay_ts + timedelta(minutes=float(rng.uniform(10, 60)))
        promised = order_ts + timedelta(days=CARRIER_DAYS[carrier])
        transit = created + timedelta(hours=float(rng.uniform(4, 12)))
        delivered = promised + timedelta(hours=float(rng.normal(-12, 10)))
        delivered = max(delivered, transit + timedelta(hours=2))
        base = {
            "shipment_id": shipment_id,
            "order_id": order_id,
            "carrier": carrier,
            "promised_ts": promised.isoformat(),
        }
        for status, ts, delivered_ts in (
            ("created", created, None),
            ("in_transit", transit, None),
            ("delivered", delivered, delivered.isoformat()),
        ):
            self._emit(
                rng,
                "shipments",
                shipment_id,
                ts,
                base | {"status": status, "delivered_ts": delivered_ts, "shipment_ts": ts.isoformat()},
                version=status,
            )

    def _restock(self, rng: np.random.Generator, hour_start: datetime) -> None:
        for p in np.flatnonzero(rng.random(len(self.product_ids)) < 0.15):
            warehouse = WAREHOUSES[int(rng.integers(len(WAREHOUSES)))]
            ts = hour_start + timedelta(minutes=float(rng.uniform(0, 59)))
            movement_id = stable_id("restock", self.config.seed, hour_start.isoformat(), int(p))[:24]
            self._emit(
                rng,
                "inventory",
                movement_id,
                ts,
                {
                    "movement_id": movement_id,
                    "product_id": self.product_ids[int(p)],
                    "warehouse_id": warehouse,
                    "delta": int(rng.integers(50, 200)),
                    "reason": "receipt",
                    "movement_ts": ts.isoformat(),
                },
            )

    def _emit(
        self,
        rng: np.random.Generator,
        topic: str,
        key: str,
        event_time: datetime,
        payload: dict[str, Any],
        version: str = "v1",
    ) -> None:
        publish_at = event_time
        if rng.random() < self.config.late_fraction:
            low, high = self.config.late_delay_hours
            publish_at = event_time + timedelta(hours=float(rng.uniform(low, high)))
        self._seq += 1
        heapq.heappush(
            self._schedule,
            _Scheduled(
                publish_at=publish_at,
                seq=self._seq,
                topic=topic,
                key=key,
                event_id=stable_id(topic, key, version),
                event_time=event_time,
                payload=payload,
            ),
        )

    def _publish_due(self, event_log: EventLog, until: datetime) -> dict[str, int]:
        batches: dict[str, list[OutgoingRecord]] = {t: [] for t in TOPICS}
        while self._schedule and self._schedule[0].publish_at < until:
            item = heapq.heappop(self._schedule)
            outcome: TransformResult = dict(item.payload)
            for transform in self.transforms:
                if not isinstance(outcome, dict):
                    break
                outcome = transform(item.topic, item.publish_at, outcome)
            if outcome is None:
                continue
            copies = 1
            if isinstance(outcome, Delay):
                if item.seq not in self._delayed:
                    self._delayed.add(item.seq)
                    item.publish_at += outcome.by
                    heapq.heappush(self._schedule, item)
                    continue
                outcome = dict(item.payload)
            if isinstance(outcome, Duplicate):
                copies = max(1, outcome.copies)
                outcome = dict(item.payload)
            record = OutgoingRecord(
                key=item.key,
                value=envelope(item.event_id, f"{item.topic}-service", item.event_time, outcome),
                timestamp=item.publish_at,
            )
            batches[item.topic].extend([record] * copies)
        for topic, records in batches.items():
            if records:
                event_log.produce(topic, records)
                self.published[topic] += len(records)
        return {t: len(r) for t, r in batches.items()}

    def pending(self) -> int:
        return len(self._schedule)


def _power_law(rng: np.random.Generator, n: int, exponent: float) -> np.ndarray:
    ranks = rng.permutation(n) + 1
    weights = 1.0 / ranks.astype(float) ** exponent
    return weights / weights.sum()
