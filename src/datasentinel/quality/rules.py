"""Cross-table quality rules: referential integrity, key uniqueness, freshness.

Rules are configuration (``rules.yaml``), evaluated by one DAG task after the silver builds. Each
rule produces a measured value (a metric point) and a pass/fail verdict against its threshold; the
detectors also watch the measured values, so a slow rise is visible before a threshold is crossed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from datasentinel.contracts import MetricPoint
from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.expressions import col_ge
from datasentinel.lakehouse.query import duck
from datasentinel.orchestration import TaskContext, TaskResult


class _Rule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    table: str


class ReferentialRule(_Rule):
    kind: Literal["referential"]
    column: str
    parent_table: str
    parent_column: str
    lookback_days: int = Field(default=2, ge=1)
    # Children younger than this may legitimately precede their parent (cross-topic arrival order).
    grace_minutes: int = Field(default=90, ge=0)
    max_orphan_rate: float = Field(ge=0, le=1)
    time_column: str
    # How far before a child its parent can be (a shipment can follow its order by days).
    parent_lookback_days: int = Field(default=3, ge=1)
    # When the child table is partitioned by something other than its time column (shipments by
    # promised date), read this many extra days of partitions so no child in the window is missed.
    partition_slack_days: int = Field(default=0, ge=0)
    # Nodes upstream of the parent table (its raw table and tasks). An alert there also orphans the
    # children, so the detector treats it like an alert on the parent itself (symptom inhibition).
    parent_sources: list[str] = Field(default_factory=list)


class UniquenessRule(_Rule):
    kind: Literal["unique"]
    column: str
    lookback_days: int = Field(default=2, ge=1)


class FreshnessRule(_Rule):
    kind: Literal["freshness"]
    time_column: str
    sla_minutes: int = Field(ge=1)


Rule = ReferentialRule | UniquenessRule | FreshnessRule


class QualityRules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    rules: list[Rule]

    @classmethod
    def load(cls, path: Path) -> QualityRules:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class RuleResult:
    rule: str
    table: str
    measured: float
    threshold: float
    passed: bool


class QualityChecks:
    """Orchestrator task callable that evaluates every rule for the interval."""

    def __init__(self, lakehouse: Lakehouse, rules: QualityRules) -> None:
        self.lakehouse = lakehouse
        self.rules = rules
        self.last_results: list[RuleResult] = []

    def __call__(self, ctx: TaskContext) -> TaskResult:
        results = [self._evaluate(rule, ctx) for rule in self.rules.rules]
        self.last_results = results
        points = []
        for r in results:
            points.append(
                MetricPoint(entity=r.table, metric=f"rule.{r.rule}", ts=ctx.interval_end, value=r.measured)
            )
            points.append(
                MetricPoint(
                    entity=r.table,
                    metric=f"rule_failed.{r.rule}",
                    ts=ctx.interval_end,
                    value=0.0 if r.passed else 1.0,
                )
            )
        return TaskResult(metrics=tuple(points), meta={"failed": [r.rule for r in results if not r.passed]})

    def _evaluate(self, rule: Rule, ctx: TaskContext) -> RuleResult:
        if isinstance(rule, ReferentialRule):
            return self._referential(rule, ctx)
        if isinstance(rule, UniquenessRule):
            return self._unique(rule, ctx)
        return self._freshness(rule, ctx)

    def _referential(self, rule: ReferentialRule, ctx: TaskContext) -> RuleResult:
        # Children are selected by their own time column; partitions are read with slack because a
        # table may be partitioned by another date (shipments by promised date).
        window_start = ctx.interval_end - timedelta(days=rule.lookback_days)
        child = self.lakehouse.read(
            rule.table,
            row_filter=col_ge(
                "event_date", (window_start - timedelta(days=rule.partition_slack_days)).date()
            ),
            columns=[rule.column, rule.time_column],
        )
        parent = self.lakehouse.read(
            rule.parent_table,
            row_filter=col_ge(
                "event_date", (window_start - timedelta(days=rule.parent_lookback_days)).date()
            ),
            columns=[rule.parent_column],
        )
        con = duck()
        con.register("c", child)
        con.register("p", parent)
        cutoff = ctx.interval_end - timedelta(minutes=rule.grace_minutes)
        total, orphans = con.sql(
            f"""
            SELECT count(*), count(*) FILTER (WHERE p.k IS NULL)
            FROM c LEFT JOIN (SELECT DISTINCT "{rule.parent_column}" AS k FROM p) p
              ON c."{rule.column}" = p.k
            WHERE c."{rule.time_column}" < $cutoff AND c."{rule.time_column}" >= $window_start
            """,  # noqa: S608 - identifiers come from reviewed configuration
            params={"cutoff": cutoff, "window_start": window_start},
        ).fetchall()[0]
        rate = orphans / total if total else 0.0
        return RuleResult(rule.name, rule.table, rate, rule.max_orphan_rate, rate <= rule.max_orphan_rate)

    def _unique(self, rule: UniquenessRule, ctx: TaskContext) -> RuleResult:
        since = (ctx.interval_end - timedelta(days=rule.lookback_days)).date()
        data = self.lakehouse.read(rule.table, row_filter=col_ge("event_date", since), columns=[rule.column])
        con = duck()
        con.register("t", data)
        dupes = con.sql(
            f'SELECT count(*) - count(DISTINCT "{rule.column}") FROM t'  # noqa: S608 - configured identifier
        ).fetchall()[0][0]
        return RuleResult(rule.name, rule.table, float(dupes), 0.0, dupes == 0)

    def _freshness(self, rule: FreshnessRule, ctx: TaskContext) -> RuleResult:
        since = (ctx.interval_end - timedelta(days=3)).date()
        data = self.lakehouse.read(
            rule.table, row_filter=col_ge("event_date", since), columns=[rule.time_column]
        )
        con = duck()
        con.register("t", data)
        newest = con.sql(f'SELECT max("{rule.time_column}") FROM t').fetchall()[0][0]  # noqa: S608
        lag_minutes = (
            (ctx.interval_end - newest).total_seconds() / 60
            if newest is not None
            else float(rule.sla_minutes * 10)
        )
        return RuleResult(
            rule.name, rule.table, lag_minutes, float(rule.sla_minutes), lag_minutes <= rule.sla_minutes
        )
