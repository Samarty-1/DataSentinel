"""Alerts → incidents.

Alerts that follow each other within ``max_gap`` form one time cluster; each cluster is then split into
lineage-connected components (ignoring the shared infrastructure node, which connects every task), so
two simultaneous but unrelated faults become two incidents.

With ``directed=True`` two alerting entities join only when one is upstream of the other. The default
joins them through any lineage path, and every source feeds the shared gold tables and consumers, so
nearly all simultaneous alerts become one incident: the root-cause ranking of a fault then competes
with another fault's alerts, and with unrelated noise alerts (trial 16).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import networkx as nx

from datasentinel.contracts import Alert
from datasentinel.core.ids import stable_id
from datasentinel.lineage import INFRA_NODE, LineageGraph

# Directed grouping in the primary configuration, chosen by the trial 16 rule before heldout5 was scored.
PRIMARY_DIRECTED_GROUPING: bool = True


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


def group_alerts(
    alerts: Sequence[Alert],
    lineage: LineageGraph,
    max_gap: timedelta = timedelta(hours=3),
    *,
    directed: bool = False,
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
        known = [e for e in entities if e in undirected]
        components: list[set[str]] = []
        if known:
            # Entities are connected when a lineage path joins them; consumers and intermediate
            # tables count, so payments and orders alerts meet at the gold tables they both feed.
            sub = undirected.subgraph(
                set().union(*(nx.node_connected_component(undirected, e) for e in known))
            )
            seen: set[str] = set()
            for entity in known:
                if entity in seen:
                    continue
                reach = nx.node_connected_component(sub, entity) & entities
                seen |= reach
                components.append(reach)
        if directed:
            components = [c for comp in components for c in _directed_components(comp, lineage)]
        unknown = entities - set(known)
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
