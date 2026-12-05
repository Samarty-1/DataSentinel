"""Alerts → incidents.

Alerts that follow each other within ``max_gap`` form one time cluster; each cluster is then split into
lineage-connected components (ignoring the shared infrastructure node, which connects every task), so
two simultaneous but unrelated faults become two incidents.

With ``directed=True`` two alerting entities join only when one is upstream of the other. The default
joins them through any lineage path, and every source feeds the shared gold tables and consumers, so
nearly all simultaneous alerts become one incident: the root-cause ranking of a fault then competes
with another fault's alerts, and with unrelated noise alerts (trial 16).

Three refinements (trial 17), each optional (``Grouping``):

- ``split_bridges``: an alert downstream of two otherwise separate groups (a quality check or gold
  table fed by both) no longer joins them; it goes to the group with more alert weight. Applied only
  when the split gives exactly two groups: two simultaneous faults, not a platform-wide problem.
- ``fold_weak``: directed grouping turns noise alerts that used to sit inside a real incident into
  small incidents of their own. A part of an undirected component with at most two alerts, none
  stronger than twice its threshold, is folded back into the strongest part of that component.
- ``corroborate``: an incident made of one alert weaker than this many times its threshold is not
  raised; a lone, barely-over-threshold alert is the commonest false incident.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import networkx as nx

from datasentinel.contracts import Alert
from datasentinel.core.ids import stable_id
from datasentinel.lineage import INFRA_NODE, LineageGraph

# A fragment folded back by ``fold_weak`` has at most this many alerts, all below this strength.
FOLD_MAX_ALERTS = 2
FOLD_MAX_STRENGTH = 2.0
# The round 17 primary suppresses fully explained queue delays and keeps mixed incidents intact.
SUPPRESS_EXPLAINED_WAIT_INCIDENTS = True
# Historical median finish delays and durations are estimated independently. Allow 5% slack.
WAIT_EXPLAINED_FRACTION = 0.95


@dataclass(frozen=True)
class Grouping:
    directed: bool = False
    split_bridges: bool = False
    fold_weak: bool = False
    # A weak part folds only into a part at least this many times its alert weight; 0 = any (trial 18).
    fold_ratio: float = 0.0
    # Minimum strength (score / threshold) of an incident's only alert; 0 raises every incident.
    corroborate: float = 0.0


# Chosen by the trial 18 rule (scripts/select_trial18.py) on tune7 and the ten seen campaigns,
# before heldout7 was scored.
PRIMARY_GROUPING = Grouping(directed=True, fold_weak=True, fold_ratio=3.0, corroborate=1.25)


@dataclass(frozen=True)
class DetectedIncident:
    incident_id: str
    alerts: tuple[Alert, ...]

    @property
    def start(self) -> datetime:
        return min(a.ts for a in self.alerts)

    @property
    def end(self) -> datetime:
        return max(a.ts for a in self.alerts)

    @property
    def entities(self) -> set[str]:
        return {a.entity for a in self.alerts}


def build_incidents(
    alerts: Sequence[Alert],
    lineage: LineageGraph,
    grouping: Grouping = PRIMARY_GROUPING,
    *,
    suppress_explained_wait_incidents: bool | None = None,
) -> tuple[list[Alert], list[DetectedIncident]]:
    """Return the alerts and incidents raised after grouping and suppression."""
    incidents = group_alerts(
        alerts,
        lineage,
        directed=grouping.directed,
        split_bridges=grouping.split_bridges,
        fold_weak=grouping.fold_weak,
        fold_ratio=grouping.fold_ratio,
    )
    dropped = {
        i.incident_id
        for i in incidents
        if grouping.corroborate and len(i.alerts) == 1 and i.alerts[0].score < grouping.corroborate
    }
    if suppress_explained_wait_incidents is None:
        suppress_explained_wait_incidents = SUPPRESS_EXPLAINED_WAIT_INCIDENTS and grouping == PRIMARY_GROUPING
    if suppress_explained_wait_incidents:
        dropped.update(_explained_wait_incidents([i for i in incidents if i.incident_id not in dropped]))
    if not dropped:
        return list(alerts), incidents
    dropped_alerts = {a.alert_id for i in incidents if i.incident_id in dropped for a in i.alerts}
    return [a for a in alerts if a.alert_id not in dropped_alerts], [
        i for i in incidents if i.incident_id not in dropped
    ]


def _explained_wait_incidents(incidents: Sequence[DetectedIncident]) -> set[str]:
    """Identify wait-only incidents explained by an earlier-finishing task in each affected hour."""
    task_alerts = [a for incident in incidents for a in incident.alerts if a.entity.startswith("task:")]
    finishes = {(a.ts, a.entity): a.value for a in task_alerts if a.metric == "finish_delay_s"}
    slow_runs: dict[datetime, list[tuple[str, float, float]]] = defaultdict(list)
    for a in task_alerts:
        finish = finishes.get((a.ts, a.entity))
        if (
            a.metric == "duration_s"
            and finish is not None
            and a.expected is not None
            and a.value > a.expected
        ):
            slow_runs[a.ts].append((a.entity, finish, a.value - a.expected))

    def explained(a: Alert) -> bool:
        if a.metric != "finish_delay_s" or a.expected is None or a.value <= a.expected:
            return False
        excess = a.value - a.expected
        return a.entity.startswith("task:") and any(
            entity != a.entity and finish < a.value and overtime >= WAIT_EXPLAINED_FRACTION * excess
            for entity, finish, overtime in slow_runs.get(a.ts, ())
        )

    return {i.incident_id for i in incidents if all(explained(a) for a in i.alerts)}


def group_alerts(
    alerts: Sequence[Alert],
    lineage: LineageGraph,
    max_gap: timedelta = timedelta(hours=3),
    *,
    directed: bool = False,
    split_bridges: bool = False,
    fold_weak: bool = False,
    fold_ratio: float = 0.0,
) -> list[DetectedIncident]:
    ordered = sorted(alerts, key=lambda a: a.ts)
    clusters: list[list[Alert]] = []
    for alert in ordered:
        if clusters and alert.ts - clusters[-1][-1].ts <= max_gap:
            clusters[-1].append(alert)
        else:
            clusters.append([alert])
    undirected = lineage.graph.to_undirected(as_view=False)
    if INFRA_NODE in undirected:
        undirected.remove_node(INFRA_NODE)
    out = []
    for cluster in clusters:
        entities = {a.entity for a in cluster}
        components = _lineage_components(entities, undirected)
        if directed:
            stats = _EntityStats(cluster)
            refined = []
            for component in components:
                parts = _directed_components(component, lineage)
                if split_bridges:
                    parts = [p for part in parts for p in _split_bridges(part, lineage, stats)]
                if fold_weak:
                    parts = _fold_weak(parts, stats, fold_ratio)
                refined.extend(parts)
            components = refined
        unknown = entities - set().union(*components) if components else entities
        if unknown:
            components.append(unknown)
        for component in components:
            members = tuple(a for a in cluster if a.entity in component)
            first = members[0]
            out.append(
                DetectedIncident(stable_id("incident", first.ts.isoformat(), sorted(component)), members)
            )
    out.sort(key=lambda i: i.start)
    return out


def _lineage_components(entities: set[str], undirected: nx.Graph) -> list[set[str]]:
    """Group the entities that a lineage path joins; entities unknown to the lineage are left out."""
    known = [e for e in entities if e in undirected]
    if not known:
        return []
    # Entities are connected when a lineage path joins them; consumers and intermediate tables
    # count, so payments and orders alerts meet at the gold tables they both feed.
    sub = undirected.subgraph(set().union(*(nx.node_connected_component(undirected, e) for e in known)))
    components: list[set[str]] = []
    seen: set[str] = set()
    for entity in known:
        if entity in seen:
            continue
        reach = nx.node_connected_component(sub, entity) & entities
        seen |= reach
        components.append(reach)
    return components


class _EntityStats:
    """Per-entity alert weight (summed strength), strongest alert and alert count in one cluster."""

    def __init__(self, cluster: Sequence[Alert]) -> None:
        self.weight: dict[str, float] = {}
        self.strongest: dict[str, float] = {}
        self.count: dict[str, int] = {}
        for a in cluster:
            self.weight[a.entity] = self.weight.get(a.entity, 0.0) + a.score
            self.strongest[a.entity] = max(self.strongest.get(a.entity, 0.0), a.score)
            self.count[a.entity] = self.count.get(a.entity, 0) + 1

    def total(self, entities: set[str]) -> float:
        return sum(self.weight.get(e, 0.0) for e in entities)


def _directed_components(entities: set[str], lineage: LineageGraph) -> list[set[str]]:
    """Split ``entities`` into groups joined by upstream/downstream relations between members."""
    graph = nx.Graph()
    graph.add_nodes_from(entities)
    downstream = {e: lineage.downstream(e) for e in entities}
    for a in entities:
        for b in entities:
            if a != b and b in downstream[a]:
                graph.add_edge(a, b)
    # Sorted, so incidents that start at the same hour come out in a fixed order.
    return sorted((set(c) for c in nx.connected_components(graph)), key=min)


def _split_bridges(entities: set[str], lineage: LineageGraph, stats: _EntityStats) -> list[set[str]]:
    """Separate two groups that only an alert downstream of both (a bridge) joins."""
    if len(entities) < 3:
        return [entities]
    down = {e: lineage.downstream(e) & entities for e in entities}
    # Origins: alerting entities with no alerting entity upstream of them.
    origins = sorted(e for e in entities if not any(e in down[o] for o in entities if o != e))
    reached = {e: [o for o in origins if e in down[o]] for e in entities}
    graph = nx.Graph()
    graph.add_nodes_from(origins)
    for e, sources in reached.items():
        if len(sources) == 1:
            graph.add_edge(sources[0], e)
    groups = sorted((set(c) for c in nx.connected_components(graph)), key=min)
    group_of = {e: i for i, g in enumerate(groups) for e in g}
    bridges = []
    for e in sorted(entities - set(group_of)):
        in_groups = {group_of[o] for o in reached[e]}
        if len(in_groups) == 1:
            index = in_groups.pop()
            groups[index].add(e)
            group_of[e] = index
        else:
            bridges.append(e)
    if len(groups) != 2:
        return [entities]
    totals = [stats.total(g) for g in groups]
    for e in bridges:
        candidates = sorted({group_of[o] for o in reached[e]})
        groups[max(candidates, key=lambda i: totals[i])].add(e)
    return groups


def _fold_weak(parts: list[set[str]], stats: _EntityStats, ratio: float = 0.0) -> list[set[str]]:
    """Fold small, weak parts of one undirected component into its strongest part.

    With ``ratio``, only into a part at least ``ratio`` times as heavy: a noise alert folded into an
    incident not much stronger than itself can outrank the real cause there (trial 18).
    """
    if len(parts) < 2:
        return parts
    totals = [stats.total(p) for p in parts]
    main = max(range(len(parts)), key=lambda i: (totals[i], -i))
    merged = set(parts[main])
    kept = []
    for i, part in enumerate(parts):
        if i == main:
            continue
        weak = (
            sum(stats.count.get(e, 0) for e in part) <= FOLD_MAX_ALERTS
            and all(stats.strongest.get(e, 0.0) < FOLD_MAX_STRENGTH for e in part)
            and totals[main] >= ratio * totals[i]
        )
        if weak:
            merged |= part
        else:
            kept.append(part)
    return sorted([merged, *kept], key=min)
