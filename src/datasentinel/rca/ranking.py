"""Rank root-cause candidates for a detected incident.

Candidates are the nodes that can *originate* a fault in this platform: source topics, tasks and the
shared compute node. Every method returns hypotheses with the evidence that produced the score; none
treats correlation or temporal order as proof, which is why the output is a ranked list with
confidence, not a verdict.

Methods (compared in ``evaluation``):

``earliest``
    Baseline: candidates ordered by the earliest alert on a node they directly produce.
``coverage``
    Baseline: share of alert weight explained (candidate or its descendants), most specific first.
``pagerank``
    Personalised PageRank on the reversed lineage graph, seeded with alert weight.
``evidence``
    Coverage x specificity, plus local evidence: a task's own failure, latency or consumer-lag alerts,
    data-shape alerts directly below a topic with a healthy ingest task, and slowdowns across many
    tasks for compute.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path

import networkx as nx

from datasentinel.contracts import Alert
from datasentinel.incidents import DetectedIncident
from datasentinel.lineage import INFRA_NODE, LineageGraph, NodeKind, node_kind
from datasentinel.quality.rules import FreshnessRule, QualityRules

TASK_HEALTH_METRICS = ("failed", "attempts")
TASK_LATENCY_METRICS = ("duration_s", "finish_delay_s")
# Recorded on the bronze table an ingest task writes: records on its topic that it left unread.
# The source delivered them, so a growing lag is the consumer's symptom, not the source's.
CONSUMER_LAG_METRIC = "consumer_lag"
# Shared compute is blamed only when at least this many stressed tasks have no stressed task upstream
# of them. A crashed task makes every task downstream of it fail too; that cascade has one origin,
# while resource pressure stresses unrelated tasks at once (trial 17).
INFRA_MIN_STRESS_ORIGINS = 4
# Only these count towards the origins. A task that only finished late may just have waited for a
# crashed task's retries in the scheduler queue; resource pressure makes tasks fail or run long
# (trial 18).
STRESS_ORIGIN_METRICS = frozenset({"failed", "attempts", "duration_s"})
# When shared compute ranks first, the next places go to what explains the alerts compute does not:
# anything but task run outcomes and latency. Resource pressure stresses every task at once, and a
# data fault in the same window would otherwise rank below the tasks it made retry (trial 20).
EXPLAIN_AWAY_INFRA = True
# Some table metrics describe the records the producing task *read*, not what it computed: rows it
# rejected as breaking the contract, rows whose event time is old, how many event dates a batch
# spans, keys repeated in the batch, and freshness rules (the newest event time). When the producer
# itself ran normally, such an alert is evidence about its input, so it is ranked as if it were on
# the producer's input tables. Without this, a source sending invalid or shifted records is blamed
# on the build task that quarantined them (trial 25).
RELOCATE_INPUT_SYMPTOMS = True
# A task that only finished late, without running longer, failing or retrying, may just have waited
# behind a slow or crashed task in the scheduler queue: finishing late is not evidence that the task
# itself is at fault (the same reason as STRESS_ORIGIN_METRICS, trial 18). Without this a slowed task's
# sibling, which waited for it, is blamed whenever it explains slightly more alerts (trial 28).
WAITING_IS_NOT_LATENCY = True
# An independent source or task can be hidden by several hypotheses about the same lineage branch.
# Trial candidate: use the third slot for supported residual evidence when the first three all
# describe the primary branch. The primary diagnosis and the second hypothesis keep their ranks.
RESERVE_INDEPENDENT_CAUSE = False
# When a task that failed or retried ranks first, its failure explains its own alerts and everything
# below it, and the scheduler waits it caused elsewhere. Places 2-3 then go to the alerts it leaves,
# as for shared compute (EXPLAIN_AWAY_INFRA). Without this, a second, simultaneous fault is pushed
# out of the top three by the crashed task's own inputs, which explain the same alerts again
# (trial 31).
EXPLAIN_AWAY_FAILED_TASK = True
WAIT_METRICS = frozenset({"finish_delay_s"})
INPUT_SYMPTOM_METRICS = frozenset(
    {"rows_quarantined", "quarantine_rate", "late_rows", "partitions_touched", "duplicates_merged"}
)
# How many rows were read or kept: they follow the input, so they neither move nor pin an alert.
VOLUME_METRICS = frozenset({"profile.rows", "rows_valid", "bronze_rows_read"})
RULES_PATH = Path(__file__).resolve().parents[1] / "pipelines" / "rules.yaml"


@dataclass(frozen=True)
class Hypothesis:
    node: str
    score: float
    confidence: float
    evidence: tuple[str, ...] = field(default_factory=tuple)


def _candidates(lineage: LineageGraph) -> list[str]:
    return [n for n in lineage.graph.nodes if node_kind(n) in (NodeKind.TOPIC, NodeKind.TASK, NodeKind.INFRA)]


def _weights(incident: DetectedIncident) -> dict[str, float]:
    weights: dict[str, float] = defaultdict(float)
    for alert in incident.alerts:
        weights[alert.entity] = max(weights[alert.entity], min(alert.score, 10.0))
    return dict(weights)


def _normalise(scores: dict[str, float], evidence: dict[str, list[str]]) -> list[Hypothesis]:
    total = sum(max(v, 0.0) for v in scores.values()) or 1.0
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [
        Hypothesis(node, score, max(score, 0.0) / total, tuple(evidence.get(node, ())))
        for node, score in ranked
    ]


def _earliest(incident: DetectedIncident, lineage: LineageGraph) -> list[Hypothesis]:
    first: dict[str, Alert] = {}
    for alert in sorted(incident.alerts, key=lambda a: (a.ts, -a.score)):
        first.setdefault(alert.entity, alert)
    scores: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    origin = min(a.ts for a in incident.alerts)
    for candidate in _candidates(lineage):
        direct = {candidate, *lineage.graph.successors(candidate)}
        hits = [first[n] for n in direct if n in first]
        if hits:
            # `direct` is a set, so ties need a total order or the result depends on the hash seed.
            earliest = min(hits, key=lambda a: (a.ts, -a.score, a.entity))
            hours_late = (earliest.ts - origin).total_seconds() / 3600
            scores[candidate] = 1.0 / (1.0 + hours_late) + 1e-3 * earliest.score
            evidence[candidate] = [
                f"first alert {earliest.metric} on {earliest.entity} at {earliest.ts:%Y-%m-%d %H:%M}"
            ]
    return _normalise(scores, evidence)


def _coverage(incident: DetectedIncident, lineage: LineageGraph) -> list[Hypothesis]:
    weights = _weights(incident)
    total = sum(weights.values()) or 1.0
    scores: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    for candidate in _candidates(lineage):
        reach = lineage.downstream(candidate) | {candidate}
        covered = sum(w for e, w in weights.items() if e in reach)
        if covered:
            # Prefer the most specific explanation: same coverage, smaller blast radius ranks higher.
            scores[candidate] = covered / total - 1e-4 * len(reach)
            evidence[candidate] = [f"explains {covered / total:.0%} of alert weight"]
    return _normalise(scores, evidence)


def _pagerank(incident: DetectedIncident, lineage: LineageGraph) -> list[Hypothesis]:
    weights = {e: w for e, w in _weights(incident).items() if e in lineage.graph}
    if not weights:
        return []
    reversed_graph = lineage.graph.reverse(copy=True)
    rank = nx.pagerank(reversed_graph, alpha=0.85, personalization=weights)
    candidates = set(_candidates(lineage))
    scores = {n: v for n, v in rank.items() if n in candidates and v > 0}
    return _normalise(scores, {n: [f"pagerank {v:.3f}"] for n, v in scores.items()})


def _lagging(task: str, lineage: LineageGraph, by_entity: dict[str, set[str]]) -> bool:
    return any(CONSUMER_LAG_METRIC in by_entity.get(t, set()) for t in lineage.graph.successors(task))


def _task_evidence(
    candidate: str, lineage: LineageGraph, by_entity: dict[str, set[str]], weights: dict[str, float]
) -> tuple[float, str | None]:
    own = by_entity.get(candidate, set())
    if own & set(TASK_HEALTH_METRICS):
        return 2.0, f"own failures/retries: {sorted(own & set(TASK_HEALTH_METRICS))}"
    latency = own & set(TASK_LATENCY_METRICS)
    if WAITING_IS_NOT_LATENCY and latency and latency <= WAIT_METRICS:
        return 1.0, "only finished late: may have waited for another task"
    if latency:
        return 1.5, f"own latency: {sorted(own & set(TASK_LATENCY_METRICS))}"
    if _lagging(candidate, lineage, by_entity):
        return 1.5, "own consumer lag: records on its topic left unread"
    inputs = set(lineage.graph.predecessors(candidate)) - {INFRA_NODE}
    descendants_abnormal = any(e in weights for e in lineage.downstream(candidate))
    if descendants_abnormal and not inputs & set(weights):
        # Clean inputs, broken outputs or descendants: the transformation itself is suspect.
        return 1.3, "inputs normal, outputs or descendants abnormal"
    return 1.0, None


def _topic_evidence(
    candidate: str, lineage: LineageGraph, by_entity: dict[str, set[str]], weights: dict[str, float]
) -> tuple[float, str | None]:
    ingest = list(lineage.graph.successors(candidate))
    bronze = {b for t in ingest for b in lineage.graph.successors(t)}
    ingest_failing = any(
        by_entity.get(t, set()) & set(TASK_HEALTH_METRICS) or _lagging(t, lineage, by_entity) for t in ingest
    )
    if bronze & set(weights) and not ingest_failing:
        return 1.5, "data-shape alerts directly below the source with a healthy ingest task"
    return 1.0, None


def _stress_origins(stressed: set[str], lineage: LineageGraph) -> set[str]:
    """Stressed tasks with no other stressed task upstream of them."""
    known = [t for t in stressed if t in lineage.graph]
    below = set().union(*(lineage.downstream(t) for t in known)) if known else set()
    return stressed - below


@cache
def _freshness_metrics() -> frozenset[str]:
    rules = QualityRules.load(RULES_PATH)
    return frozenset(f"rule.{r.name}" for r in rules.rules if isinstance(r, FreshnessRule))


def _input_symptom(metric: str) -> bool:
    return metric in INPUT_SYMPTOM_METRICS or metric in _freshness_metrics()


def relocate_input_symptoms(incident: DetectedIncident, lineage: LineageGraph) -> DetectedIncident:
    """Move input-describing alerts from a table to its producer's input tables.

    Only when the producing task has no failure, retry or latency alert in the incident: a task that
    crashed and caught up also reads old or repeated records, and that is its own doing.
    """
    stressed = {
        a.entity
        for a in incident.alerts
        if a.entity.startswith("task:") and a.metric in TASK_HEALTH_METRICS + TASK_LATENCY_METRICS
    }
    # A table whose committed values also moved keeps its alerts: its producer may have changed them.
    computed = {
        a.entity for a in incident.alerts if not _input_symptom(a.metric) and a.metric not in VOLUME_METRICS
    }
    moved: list[Alert] = []
    changed = False
    for alert in incident.alerts:
        graph = lineage.graph
        producers = (
            [p for p in graph.predecessors(alert.entity) if node_kind(p) is NodeKind.TASK]
            if alert.entity in graph and _input_symptom(alert.metric)
            else []
        )
        inputs = sorted(
            {i for p in producers for i in graph.predecessors(p) if node_kind(i) is NodeKind.TABLE}
        )
        if producers and inputs and not stressed & set(producers) and alert.entity not in computed:
            moved.extend(
                alert.model_copy(update={"entity": table, "alert_id": f"{alert.alert_id}@{table}"})
                for table in inputs
            )
            changed = True
        else:
            moved.append(alert)
    return DetectedIncident(incident.incident_id, tuple(moved)) if changed else incident


def _evidence(incident: DetectedIncident, lineage: LineageGraph, beta: float = 0.5) -> list[Hypothesis]:
    if RELOCATE_INPUT_SYMPTOMS:
        incident = relocate_input_symptoms(incident, lineage)
    weights = _weights(incident)
    total = sum(weights.values()) or 1.0
    observable = {n for n in lineage.graph.nodes if node_kind(n) in (NodeKind.TABLE, NodeKind.TASK)}
    by_entity: dict[str, set[str]] = defaultdict(set)
    for alert in incident.alerts:
        by_entity[alert.entity].add(alert.metric)
    task_signals = set(TASK_LATENCY_METRICS + TASK_HEALTH_METRICS)
    stressed_tasks = {
        e for e, metrics in by_entity.items() if e.startswith("task:") and metrics & task_signals
    }
    origins = _stress_origins({t for t in stressed_tasks if by_entity[t] & STRESS_ORIGIN_METRICS}, lineage)
    scores: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    for candidate in _candidates(lineage):
        reach = lineage.downstream(candidate) | {candidate}
        covered = sum(w for e, w in weights.items() if e in reach)
        if not covered:
            continue
        coverage = covered / total
        reach_observable = reach & observable
        alerted = {e for e in weights if e in reach_observable}
        specificity = len(alerted) / max(len(reach_observable), 1)
        score = coverage * specificity**beta
        notes = [
            f"explains {coverage:.0%} of alert weight",
            f"{len(alerted)}/{len(reach_observable)} reachable nodes alerting",
        ]
        kind = node_kind(candidate)
        if kind is NodeKind.INFRA:
            tasks = set(lineage.graph.successors(candidate))
            share = len(stressed_tasks & tasks) / max(len(tasks), 1)
            if share >= 0.25 and len(origins & tasks) >= INFRA_MIN_STRESS_ORIGINS:
                score = max(score, coverage) * (1 + 2 * share)
                notes.append(f"{share:.0%} of tasks show latency or retry alerts at once")
            else:
                score *= 0.1
        else:
            local = _task_evidence if kind is NodeKind.TASK else _topic_evidence
            factor, note = local(candidate, lineage, by_entity, weights)
            score *= factor
            if note:
                notes.append(note)
        scores[candidate] = score
        evidence[candidate] = notes
    return _normalise(scores, evidence)


def _explain_away(
    incident: DetectedIncident, lineage: LineageGraph, ranked: list[Hypothesis]
) -> list[Hypothesis]:
    """Keep the first hypothesis; if it is shared compute or a failed task, rank the rest on the
    alerts it leaves."""
    if not ranked:
        return ranked
    lead = ranked[0].node
    if EXPLAIN_AWAY_INFRA and node_kind(lead) is NodeKind.INFRA:
        task_signals = set(TASK_HEALTH_METRICS + TASK_LATENCY_METRICS)
        left = tuple(
            a for a in incident.alerts if not (a.entity.startswith("task:") and a.metric in task_signals)
        )
    elif EXPLAIN_AWAY_FAILED_TASK and _failed_task(incident, lead):
        reach = lineage.downstream(lead) | {lead}
        left = tuple(a for a in incident.alerts if a.entity not in reach and a.metric not in WAIT_METRICS)
    else:
        return ranked
    if not left:
        return ranked
    residual = [h for h in _evidence(DetectedIncident(incident.incident_id, left), lineage) if h.node != lead]
    order = [lead] + [h.node for h in residual[:2]]
    by_node = {h.node: h for h in ranked}
    first = [by_node[n] for n in order if n in by_node]
    return first + [h for h in ranked if h.node not in order]


def _failed_task(incident: DetectedIncident, node: str) -> bool:
    return node_kind(node) is NodeKind.TASK and any(
        a.entity == node and a.metric in TASK_HEALTH_METRICS for a in incident.alerts
    )


def _evidence_explained(incident: DetectedIncident, lineage: LineageGraph) -> list[Hypothesis]:
    ranked = _explain_away(incident, lineage, _evidence(incident, lineage))
    if not RESERVE_INDEPENDENT_CAUSE or len(ranked) < 4:
        return ranked
    return _reserve_independent_cause(incident, lineage, ranked)


def _reserve_independent_cause(
    incident: DetectedIncident, lineage: LineageGraph, ranked: list[Hypothesis]
) -> list[Hypothesis]:
    lead = ranked[0].node
    if node_kind(lead) is NodeKind.INFRA:
        return ranked
    primary_branch = lineage.upstream(lead) | lineage.downstream(lead) | {lead}
    if any(h.node not in primary_branch for h in ranked[1:3]):
        return ranked

    residual = tuple(
        a for a in incident.alerts if a.entity not in primary_branch and a.metric not in WAIT_METRICS
    )
    if not residual:
        return ranked
    by_node = {h.node: h for h in ranked[3:] if h.node not in primary_branch}
    for candidate in _evidence(DetectedIncident(incident.incident_id, residual), lineage):
        if candidate.node in by_node:
            hypothesis = by_node[candidate.node]
            promoted = replace(
                hypothesis, evidence=(*hypothesis.evidence, f"evidence outside {lead}'s lineage")
            )
            return [*ranked[:2], promoted, *(h for h in ranked[2:] if h.node != promoted.node)]
    return ranked


METHODS: dict[str, Callable[[DetectedIncident, LineageGraph], list[Hypothesis]]] = {
    "earliest": _earliest,
    "coverage": _coverage,
    "pagerank": _pagerank,
    "evidence": _evidence_explained,
}


def rank_root_causes(
    incident: DetectedIncident, lineage: LineageGraph, method: str = "evidence"
) -> list[Hypothesis]:
    return METHODS[method](incident, lineage)
