"""Deny-by-default policy engine.

The level of a step is the maximum of the operation's default level and every rule whose pattern
matches one of the step's targets. Rules can only raise levels. An unknown operation is prohibited.
The level a plan *claims* is never used.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from datasentinel.recovery.operations import OPERATIONS, parse
from datasentinel.recovery.plan import Level, PlanStep, RecoveryPlan


class PolicyRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    operations: tuple[str, ...] = ("*",)
    targets: tuple[str, ...]
    level: int = Field(ge=0, le=4)
    reason: str


class Policy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    rules: tuple[PolicyRule, ...] = ()

    @classmethod
    def load(cls, path: Path) -> Policy:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class StepDecision:
    step: PlanStep
    level: Level
    reasons: tuple[str, ...]
    error: str | None = None


@dataclass(frozen=True)
class PlanDecision:
    steps: tuple[StepDecision, ...]

    @property
    def level(self) -> Level:
        return max((s.level for s in self.steps), default=Level.READ_ONLY)

    @property
    def errors(self) -> list[str]:
        return [f"step {i}: {s.error}" for i, s in enumerate(self.steps) if s.error]

    @property
    def prohibited(self) -> bool:
        return self.level is Level.PROHIBITED


class PolicyEngine:
    def __init__(self, policy: Policy) -> None:
        self.policy = policy

    def assess(self, plan: RecoveryPlan) -> PlanDecision:
        return PlanDecision(tuple(self._step(step) for step in plan.steps))

    def _step(self, step: PlanStep) -> StepDecision:
        try:
            operation, params = parse(step)
        except Exception as exc:  # noqa: BLE001 - any invalid step is denied, with its reason
            return StepDecision(
                step, Level.PROHIBITED, ("denied by default",), f"{type(exc).__name__}: {exc}"
            )
        level = operation.default_level
        reasons = [f"{operation.name} defaults to level {int(level)}"]
        targets = operation.targets(params)
        for rule in self.policy.rules:
            if not any(fnmatch.fnmatch(operation.name, pattern) for pattern in rule.operations):
                continue
            matched = any(fnmatch.fnmatch(t, pattern) for t in targets for pattern in rule.targets)
            if matched and rule.level > level:
                level = Level(rule.level)
                reasons.append(f"raised to {rule.level}: {rule.reason}")
        return StepDecision(step, level, tuple(reasons))


DEFAULT_POLICY = Policy(
    rules=(
        PolicyRule(
            operations=("*",), targets=("bronze.*",), level=4, reason="bronze is the immutable raw record"
        ),
        PolicyRule(
            operations=("rollback_table", "quarantine_partition"),
            targets=("gold.*",),
            level=3,
            reason="gold tables feed reporting; changes need a human",
        ),
        PolicyRule(operations=("backfill",), targets=("*",), level=3, reason="backfills are broad"),
    )
)

assert set(OPERATIONS)  # noqa: S101 - import-time sanity: the allowlist is not empty
