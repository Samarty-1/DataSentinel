"""Evaluate plan verification checks against a lakehouse (real or sandbox)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import pyarrow.compute as pc

from datasentinel.core.clock import Clock
from datasentinel.lakehouse import Lakehouse
from datasentinel.lakehouse.expressions import col_in
from datasentinel.orchestration import TaskContext
from datasentinel.quality import QualityChecks
from datasentinel.recovery.plan import Check


@dataclass(frozen=True)
class CheckResult:
    check: Check
    passed: bool | None  # None: could not be evaluated here (deferred)
    measured: float | None
    detail: str


def evaluate(
    check: Check, lakehouse: Lakehouse, clock: Clock, quality: QualityChecks | None = None
) -> CheckResult:
    if check.kind == "quality_rule_passes":
        if quality is None:
            return CheckResult(check, None, None, "no quality engine available here")
        rules = [r for r in quality.rules.rules if r.name == check.rule]
        if not rules:
            return CheckResult(check, False, None, f"unknown rule {check.rule}")
        engine = QualityChecks(lakehouse, type(quality.rules)(rules=rules))
        now = clock.now()
        engine(TaskContext("recovery", "verify", "verify", now - timedelta(hours=1), now, 1, clock, {}))
        result = engine.last_results[0]
        return CheckResult(check, result.passed, result.measured, f"{check.rule}: {result.measured:.4g}")
    if check.table is None or not lakehouse.exists(check.table):
        return CheckResult(check, None, None, f"{check.table} not available here")
    data = (
        lakehouse.read(check.table, row_filter=col_in("event_date", check.dates))
        if check.dates
        else (lakehouse.read(check.table))
    )
    if check.kind == "row_count_between":
        measured = float(data.num_rows)
    else:
        if check.column is None or check.column not in data.column_names:
            return CheckResult(check, False, None, f"column {check.column} missing")
        values = pc.drop_null(data.column(check.column))
        if len(values) == 0:
            return CheckResult(check, False, None, "no values")
        measured = float(pc.quantile(values, q=check.quantile).to_pylist()[0])
    ok = (check.low is None or measured >= check.low) and (check.high is None or measured <= check.high)
    return CheckResult(
        check, ok, measured, f"{check.kind} on {check.table}: {measured:.4g} in [{check.low}, {check.high}]"
    )
