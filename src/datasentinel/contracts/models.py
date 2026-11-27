"""Core contracts. All timestamps are timezone-aware UTC."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from datasentinel.core.clock import ensure_utc


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _utc(value: datetime) -> datetime:
    return ensure_utc(value)


class RawRecord(_Frozen):
    """A record as produced by a source, before any validation."""

    event_id: str = Field(min_length=1, max_length=128)
    source: str = Field(min_length=1, max_length=128)
    key: str = Field(min_length=1, max_length=256)
    event_time: datetime
    payload: dict[str, Any]

    _v_event_time = field_validator("event_time")(_utc)


class LogRecord(_Frozen):
    """A record stored in the event log, with its log coordinates."""

    topic: str
    partition: int
    offset: int
    key: str
    value: bytes
    headers: dict[str, str]
    timestamp: datetime

    _v_timestamp = field_validator("timestamp")(_utc)


class RunStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    UPSTREAM_FAILED = "upstream_failed"


class TaskRun(_Frozen):
    run_id: str
    dag_id: str
    task_id: str
    interval_start: datetime
    interval_end: datetime
    attempt: int = Field(ge=1)
    status: RunStatus
    started_at: datetime
    ended_at: datetime
    rows_in: int = Field(default=0, ge=0)
    rows_out: int = Field(default=0, ge=0)
    inputs: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    error: str | None = None

    _v_times = field_validator("interval_start", "interval_end", "started_at", "ended_at")(_utc)

    @property
    def duration_s(self) -> float:
        return (self.ended_at - self.started_at).total_seconds()


class MetricPoint(_Frozen):
    """One observation of one metric on one entity (a table, task, topic or connector)."""

    entity: str
    metric: str
    ts: datetime
    value: float
    labels: dict[str, str] = Field(default_factory=dict)

    _v_ts = field_validator("ts")(_utc)


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class Alert(_Frozen):
    alert_id: str
    entity: str
    metric: str
    ts: datetime
    value: float
    expected: float | None
    score: float
    detector: str
    severity: Severity
    message: str

    _v_ts = field_validator("ts")(_utc)
