"""Symptom inhibition: drop an alert that only repeats a problem another alert already reported.

A referential rule measures the share of a child table's rows, over its look-back, whose parent row
is missing. When the parent table is itself broken (rows quarantined, late, dropped), its children
are orphaned for as long as the look-back still covers the gap. Every such orphan alert repeats the
parent's problem on another table. So an orphan alert is inhibited when its parent table raised an
alert within the rule's look-back before it. An orphan rate that rises while the parent is healthy
still alerts: that is a problem of the child table itself.

The parent's own upstream (its raw table, ingest and build tasks, ``parent_sources`` in the rule)
counts as the parent: a problem reported on the raw orders table orphans payments just the same,
whether or not the silver orders table alerted too (``INHIBIT_PARENT_UPSTREAM``, trial 23).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from datasentinel.contracts import Alert
from datasentinel.quality import QualityRules
from datasentinel.quality.rules import FreshnessRule, ReferentialRule

# The platform's packaged quality rules (the file the pipelines evaluate).
DEFAULT_RULES = Path(__file__).resolve().parents[1] / "pipelines" / "rules.yaml"

# Alerts upstream of the parent table also explain orphans (trial 23).
INHIBIT_PARENT_UPSTREAM = True


@dataclass(frozen=True)
class Inhibition:
    """An alert on ``entity``/``metric`` is a symptom if ``source`` alerted in the ``window`` before it."""

    entity: str
    metric: str
    source: str
    window: timedelta


def referential_inhibitions(rules: QualityRules) -> tuple[Inhibition, ...]:
    out: list[Inhibition] = []
    for rule in rules.rules:
        if not isinstance(rule, ReferentialRule):
            continue
        sources = [rule.parent_table, *(rule.parent_sources if INHIBIT_PARENT_UPSTREAM else ())]
        window = timedelta(days=rule.lookback_days)
        out.extend(Inhibition(rule.table, f"rule.{rule.name}", source, window) for source in sources)
    return tuple(out)


def default_inhibitions() -> tuple[Inhibition, ...]:
    return referential_inhibitions(QualityRules.load(DEFAULT_RULES))


def freshness_metrics(rules: QualityRules | None = None) -> frozenset[str]:
    """The metric names of the freshness rules (``rule.<name>``): minutes since the newest event."""
    rules = QualityRules.load(DEFAULT_RULES) if rules is None else rules
    return frozenset(f"rule.{r.name}" for r in rules.rules if isinstance(r, FreshnessRule))


def inhibit(alerts: Sequence[Alert], inhibitions: Sequence[Inhibition]) -> list[Alert]:
    """``alerts`` without the ones a matching inhibition explains (order kept)."""
    if not inhibitions:
        return list(alerts)
    rules: dict[tuple[str, str], list[Inhibition]] = defaultdict(list)
    for i in inhibitions:
        rules[(i.entity, i.metric)].append(i)
    sources: dict[str, list[datetime]] = defaultdict(list)
    for a in alerts:
        sources[a.entity].append(a.ts)
    kept = []
    for a in alerts:
        if any(
            a.ts - rule.window <= ts <= a.ts
            for rule in rules.get((a.entity, a.metric), ())
            for ts in sources.get(rule.source, ())
        ):
            continue
        kept.append(a)
    return kept
