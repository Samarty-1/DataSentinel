"""Learned root-cause ranker (phase 12): graph message-passing features and a logistic model.

The hand-built ``evidence`` ranker encodes its author's view of the fault catalogue. This ranker
learns how to weigh the same kind of raw evidence from labelled incidents. Each candidate gets a
feature vector built from the alerts on the candidate itself and on its direct and second-order
successors in the lineage graph (two rounds of message passing, aggregated with max and share). A
logistic regression scores each (incident, candidate) pair as root cause or not, and candidates are
ranked by that probability.

This is a "GNN-lite": fixed aggregations instead of learned ones. With a few dozen labelled
incidents, a trainable graph network would mostly memorise. The ranker sees nothing about the
injected faults except the labels it is trained on, and those come from other campaigns than the
one it is tested on.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import StandardScaler

from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import INFRA_NODE, LineageGraph, NodeKind, node_kind
from datasentinel.rca.ranking import (
    TASK_HEALTH_METRICS,
    TASK_LATENCY_METRICS,
    Hypothesis,
    _candidates,
    _normalise,
    _weights,
)

# Alert-type families aggregated over a candidate's successors.
FAMILIES = {
    "profile": ("profile.",),
    "volume": ("records_", "rows_", "bronze_rows_read"),
    "lag": ("consumer_lag", "late_rows"),
    "quality": ("quarantine", "rule.", "dlq_rate", "duplicates_merged"),
    "health": TASK_HEALTH_METRICS,
    "latency": TASK_LATENCY_METRICS,
    "value": ("revenue_per_unit", "captured_per_order", "unpriced_orders", "negative_positions"),
}
FEATURES = (
    "coverage",
    "specificity",
    "own_weight",
    "own_health",
    "own_latency",
    "child_max",
    "grandchild_max",
    "upstream_alerting",
    "first_alert_recency",
    "stressed_task_share",
    "is_topic",
    "is_task",
    "is_infra",
    *(f"child_{f}" for f in FAMILIES),
)


def _family(metric: str) -> str | None:
    for name, prefixes in FAMILIES.items():
        if metric.startswith(prefixes):
            return name
    return None


def candidate_features(incident: DetectedIncident, lineage: LineageGraph) -> dict[str, np.ndarray]:
    """Feature vector per candidate, in ``FEATURES`` order."""
    graph = lineage.graph
    weights = _weights(incident)
    total = sum(weights.values()) or 1.0
    observable = {n for n in graph.nodes if node_kind(n) in (NodeKind.TABLE, NodeKind.TASK)}
    metrics: dict[str, set[str]] = defaultdict(set)
    first_seen: dict[str, float] = {}
    origin = incident.start
    for alert in incident.alerts:
        metrics[alert.entity].add(alert.metric)
        hours = (alert.ts - origin).total_seconds() / 3600
        first_seen[alert.entity] = min(first_seen.get(alert.entity, hours), hours)
    tasks = [n for n in graph.nodes if node_kind(n) is NodeKind.TASK]
    stressed = sum(
        1 for t in tasks if metrics.get(t, set()) & set(TASK_HEALTH_METRICS + TASK_LATENCY_METRICS)
    ) / max(len(tasks), 1)
    out = {}
    for c in _candidates(lineage):
        reach = lineage.downstream(c) | {c}
        covered = sum(w for e, w in weights.items() if e in reach)
        reach_obs = reach & observable
        children = set(graph.successors(c))
        grandchildren = {g for ch in children for g in graph.successors(ch)} - children - {c}
        parents = set(graph.predecessors(c)) - {INFRA_NODE}
        child_metrics = [m for ch in children for m in metrics.get(ch, set())]
        families = [_family(m) for m in child_metrics]
        own = metrics.get(c, set())
        near = [first_seen[n] for n in children | {c} if n in first_seen]
        kind = node_kind(c)
        row = [
            covered / total,
            len({e for e in weights if e in reach_obs}) / max(len(reach_obs), 1),
            weights.get(c, 0.0) / 10.0,
            float(bool(own & set(TASK_HEALTH_METRICS))),
            float(bool(own & set(TASK_LATENCY_METRICS))),
            max((weights.get(n, 0.0) for n in children), default=0.0) / 10.0,
            max((weights.get(n, 0.0) for n in grandchildren), default=0.0) / 10.0,
            float(any(p in weights for p in parents)),
            1.0 / (1.0 + min(near)) if near else 0.0,
            stressed if kind is NodeKind.INFRA else 0.0,
            float(kind is NodeKind.TOPIC),
            float(kind is NodeKind.TASK),
            float(kind is NodeKind.INFRA),
            *(families.count(f) / max(len(families), 1) for f in FAMILIES),
        ]
        if covered or own:
            out[c] = np.asarray(row, dtype=float)
    return out


@dataclass
class LearnedRanker:
    model: Pipeline

    @classmethod
    def fit(cls, examples: Sequence[tuple[DetectedIncident, LineageGraph, str]]) -> LearnedRanker:
        """Train on (incident, lineage, true root cause) triples."""
        rows, labels = [], []
        for incident, lineage, root in examples:
            for node, features in candidate_features(incident, lineage).items():
                rows.append(features)
                labels.append(int(node == root))
        if not rows or len(set(labels)) < 2:
            raise ValueError("training needs incidents with both root-cause and other candidates")
        model = make_pipeline(
            StandardScaler(), LogisticRegression(C=1.0, class_weight="balanced", max_iter=2000)
        )
        model.fit(np.vstack(rows), np.asarray(labels))
        return cls(model)

    def rank(self, incident: DetectedIncident, lineage: LineageGraph) -> list[Hypothesis]:
        features = candidate_features(incident, lineage)
        if not features:
            return []
        nodes = sorted(features)
        probs = self.model.predict_proba(np.vstack([features[n] for n in nodes]))[:, 1]
        scores = {n: float(p) for n, p in zip(nodes, probs, strict=True)}
        return _normalise(scores, {n: [f"learned p={scores[n]:.2f}"] for n in nodes})

    def coefficients(self) -> dict[str, float]:
        lr = self.model[-1]
        return {name: round(float(c), 3) for name, c in zip(FEATURES, lr.coef_[0], strict=True)}
