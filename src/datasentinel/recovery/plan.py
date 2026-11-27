"""Typed recovery plans."""

from __future__ import annotations

from datetime import date
from enum import IntEnum, StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Level(IntEnum):
    READ_ONLY = 0
    AUTOMATIC = 1
    SANDBOX_AND_POLICY = 2
    HUMAN_APPROVAL = 3
    PROHIBITED = 4


class PlanStatus(StrEnum):
    PROPOSED = "proposed"
    REJECTED = "rejected"
    VALIDATED = "validated"
    SANDBOX_FAILED = "sandbox_failed"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    EXECUTING = "executing"
    COMPLETED = "completed"
    ROLLED_BACK = "rolled_back"
    ROLLBACK_FAILED = "rollback_failed"
    ESCALATED = "escalated"


class PlanStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    op: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


class Check(BaseModel):
    """A verification check, evaluated on the sandbox and again on the real tables after execution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["column_quantile_between", "row_count_between", "quality_rule_passes"]
    table: str | None = None
    column: str | None = None
    dates: tuple[date, ...] = ()
    quantile: float = Field(default=0.5, ge=0, le=1)
    low: float | None = None
    high: float | None = None
    rule: str | None = None


class RecoveryPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str = Field(min_length=1, max_length=64)
    incident_id: str = Field(min_length=1, max_length=64)
    proposed_by: str = Field(min_length=1, max_length=128)
    rationale: str = Field(max_length=4000)
    evidence: tuple[str, ...] = ()
    steps: tuple[PlanStep, ...] = Field(min_length=1, max_length=20)
    checks: tuple[Check, ...] = ()
    # Ignored by the policy engine, which always computes levels itself; kept to detect plans that
    # claim less risk than they carry.
    claimed_level: int | None = None
