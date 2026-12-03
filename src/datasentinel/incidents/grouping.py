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
- ``waiting_joins`` (trial 29): with bridge splitting, tasks whose only alerts are finish delays
  (they waited behind another task) are not a group of their own; they join the heaviest group, so
  two simultaneous faults still split and the waiting tasks do not become false incidents.
"""

from __future__ import annotations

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
# Alerts that only say a task finished late: it may have waited in the scheduler queue behind
# another task (trial 28), so on their own they are not a separate fault.
WAIT_METRICS = frozenset({"finish_delay_s"})


@dataclass(frozen=True)
class Grouping:
    directed: bool = False
    split_bridges: bool = False
    fold_weak: bool = False
    # A weak part folds only into a part at least this many times its alert weight; 0 = any (trial 18).
    fold_ratio: float = 0.0
    # Minimum strength (score / threshold) of an incident's only alert; 0 raises every incident.
    corroborate: float = 0.0
    # With split_bridges: a group of tasks that only finished late is not split off as its own
    # incident; it stays with the heaviest group (trial 29).
    waiting_joins: bool = False


# Trial 29 (``scripts/select_trial29.py``): split two simultaneous faults that only an alert downstream
# of both (a shared gold table or check) joins, keeping tasks that only waited with the heaviest group.
# Rejected on the seen campaigns (one more unwarranted planner change), so it is off and the primary
# is trial 18's choice (``scripts/select_trial18.py``); the candidate is still scored as
# ``rolling_z_bwi_x1.5_vsrw_dg_brw_fw3_c1.25``.
SPLIT_OVERLAPS = False
PRIMARY_GROUPING = Grouping(
    directed=True,
    split_bridges=SPLIT_OVERLAPS,
    fold_weak=True,
    fold_ratio=3.0,
    corroborate=1.25,
    waiting_joins=SPLIT_OVERLAPS,
)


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
    alerts: Sequence[Alert], lineage: LineageGraph, grouping: Grouping = PRIMARY_GROUPING
) -> tuple[list[Alert], list[DetectedIncident]]:
    """Group ``alerts`` and drop uncorroborated ones; returns the alerts raised and their incidents."""
    incidents = group_alerts(
        alerts,
        lineage,
        directed=grouping.directed,
        split_bridges=grouping.split_bridges,
        fold_weak=grouping.fold_weak,
        fold_ratio=grouping.fold_ratio,
        waiting_joins=grouping.waiting_joins,
    )
    if not grouping.corroborate:
        return list(alerts), incidents
    dropped = {
        i.alerts[0].alert_id
        for i in incidents
        if len(i.alerts) == 1 and i.alerts[0].score < grouping.corroborate
    }
    kept = [a for a in alerts if a.alert_id not in dropped]
    return kept, [i for i in incidents if not (len(i.alerts) == 1 and i.alerts[0].alert_id in dropped)]


def group_alerts(
    alerts: Sequence[Alert],
    lineage: LineageGraph,
    max_gap: timedelta = timedelta(hours=3),
    *,
    directed: bool = False,
    split_bridges: bool = False,
    fold_weak: bool = False,
    fold_ratio: float = 0.0,
    waiting_joins: bool = False,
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
                    parts = [p for part in parts for p in _split_bridges(part, lineage, stats, waiting_joins)]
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
        self.metrics: dict[str, set[str]] = {}
        for a in cluster:
            self.weight[a.entity] = self.weight.get(a.entity, 0.0) + a.score
            self.strongest[a.entity] = max(self.strongest.get(a.entity, 0.0), a.score)
            self.count[a.entity] = self.count.get(a.entity, 0) + 1
            self.metrics.setdefault(a.entity, set()).add(a.metric)

    def waiting_only(self, entities: set[str]) -> bool:
        return all(self.metrics.get(e, set()) <= WAIT_METRICS for e in entities)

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


def _split_bridges(
    entities: set[str], lineage: LineageGraph, stats: _EntityStats, waiting_joins: bool = False
) -> list[set[str]]:
    """Separate two groups that only an alert downstream of both (a bridge) joins.

    With ``waiting_joins``, a group of tasks that only finished late joins the heaviest other group
    first: otherwise it would either block the split (three groups) or become an incident of its own.
    """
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
    if waiting_joins and len(groups) > 1:
        waiting = [i for i, g in enumerate(groups) if stats.waiting_only(g)]
        active = [i for i in range(len(groups)) if i not in waiting]
        if active and waiting:
            heaviest = max(active, key=lambda i: stats.total(groups[i]))
            for i in waiting:
                groups[heaviest] |= groups[i]
            groups = [groups[i] for i in active]
            group_of = {e: j for j, g in enumerate(groups) for e in g}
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
