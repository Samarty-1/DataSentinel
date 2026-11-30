"""Planned traffic events: sales, promotions, launches that the business schedules in advance.

A planned 3x sale looks exactly like a fault to a detector that only knows recent history. Teams
running real pipelines declare these events, so the platform accepts a calendar of them
(``calendar.json`` in the data directory) and reads volume series relative to the declared traffic
level: during a declared 3x event, a row count is divided by 3 before it is scored. Only volume
series are adjusted, and only by what was declared; anything else an event changes (slower tasks,
larger batches) is still scored as usual.

The calendar is operator input, not ground truth: it says when traffic is expected to change, never
whether something failed. Without a calendar nothing changes.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from datasentinel.core.clock import ensure_utc
from datasentinel.detection.engine import VOLUME_METRICS, Series, load_series
from datasentinel.storage import OperationalStore

CALENDAR_FILE = "calendar.json"
# Metrics are stamped when the run that measured them finishes, up to an hour after the traffic.
METRIC_LAG = timedelta(hours=1)


@dataclass(frozen=True)
class PlannedEvent:
    start: datetime
    end: datetime
    multiplier: float
    name: str = ""

    def __post_init__(self) -> None:
        if self.multiplier <= 0:
            raise ValueError("an event's traffic multiplier must be positive")
        if self.end <= self.start:
            raise ValueError("an event must end after it starts")


def save_calendar(path: Path, events: Sequence[PlannedEvent]) -> None:
    rows = [
        {"start": e.start.isoformat(), "end": e.end.isoformat(), "multiplier": e.multiplier, "name": e.name}
        for e in events
    ]
    path.write_text(json.dumps(rows, indent=2), encoding="utf-8")


def load_calendar(data_dir: Path) -> tuple[PlannedEvent, ...]:
    """The declared events in ``data_dir``; none if no calendar was declared."""
    path = Path(data_dir) / CALENDAR_FILE
    if not path.exists():
        return ()
    return tuple(
        PlannedEvent(
            ensure_utc(datetime.fromisoformat(r["start"])),
            ensure_utc(datetime.fromisoformat(r["end"])),
            float(r["multiplier"]),
            r.get("name", ""),
        )
        for r in json.loads(path.read_text(encoding="utf-8"))
    )


def traffic_factor(index: pd.DatetimeIndex, events: Sequence[PlannedEvent]) -> np.ndarray:
    """Declared traffic level at each metric timestamp (1 outside every event)."""
    factor = np.ones(len(index))
    for e in events:
        inside = (index > pd.Timestamp(e.start)) & (index <= pd.Timestamp(e.end + METRIC_LAG))
        factor[inside] *= e.multiplier
    return factor


def apply_calendar(series: Sequence[Series], events: Sequence[PlannedEvent]) -> list[Series]:
    """Volume series divided by the declared traffic level; every other series unchanged."""
    if not events:
        return list(series)
    out: list[Series] = []
    for s in series:
        if s.metric.startswith(VOLUME_METRICS):
            factor = traffic_factor(s.index, events)
            out.append(replace(s, values=np.asarray(s.values, dtype=float) / factor))
        else:
            out.append(s)
    return out


def load_platform_series(
    store: OperationalStore, data_dir: Path, until: datetime | None = None
) -> list[Series]:
    """Every metric series, with volume read against the calendar declared in ``data_dir``."""
    return apply_calendar(load_series(store, until), load_calendar(data_dir))
