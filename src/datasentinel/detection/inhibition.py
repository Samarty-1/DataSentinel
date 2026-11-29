"""Symptom inhibition: drop an alert that only repeats a problem another alert already reported.

A referential rule measures the share of a child table's rows, over its look-back, whose parent row
is missing. When the parent table is itself broken (rows quarantined, late, dropped), its children
are orphaned for as long as the look-back still covers the gap. Every such orphan alert repeats the
parent's problem on another table. So an orphan alert is inhibited when its parent table raised an
alert within the rule's look-back before it. An orphan rate that rises while the parent is healthy
still alerts: that is a problem of the child table itself.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from datasentinel.contracts import Alert
from datasentinel.quality import QualityRules
from datasentinel.quality.rules import ReferentialRule

# The platform's packaged quality rules (the file the pipelines evaluate).
DEFAULT_RULES = Path(__file__).resolve().parents[1] / "pipelines" / "rules.yaml"


@dataclass(frozen=True)
class Inhibition:
    """An alert on ``entity``/``metric`` is a symptom if ``source`` alerted in the ``window`` before it."""

    entity: str
    metric: str
    source: str
    window: timedelta


def referential_inhibitions(rules: QualityRules) -> tuple[Inhibition, ...]:
    return tuple(
        Inhibition(rule.table, f"rule.{rule.name}", rule.parent_table, timedelta(days=rule.lookback_days))
        for rule in rules.rules
        if isinstance(rule, ReferentialRule)
    )


def default_inhibitions() -> tuple[Inhibition, ...]:
    return referential_inhibitions(QualityRules.load(DEFAULT_RULES))


def inhibit(alerts: Sequence[Alert], inhibitions: Sequence[Inhibition]) -> list[Alert]:
    """``alerts`` without the ones a matching inhibition explains (order kept)."""
    if not inhibitions:
        return list(alerts)
    rules = {(i.entity, i.metric): i for i in inhibitions}
    sources: dict[str, list[datetime]] = defaultdict(list)
    for a in alerts:
        sources[a.entity].append(a.ts)
    kept = []
    for a in alerts:
        rule = rules.get((a.entity, a.metric))
        if rule is not None and any(a.ts - rule.window <= ts <= a.ts for ts in sources.get(rule.source, ())):
            continue
        kept.append(a)
    return kept
