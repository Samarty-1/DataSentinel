"""Alerts → incidents.

Alerts that follow each other within ``max_gap`` form one time cluster; each cluster is then split into
lineage-connected components (ignoring the shared infrastructure node, which connects every task), so
two simultaneous but unrelated faults become two incidents.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import networkx as nx

from datasentinel.contracts import Alert
from datasentinel.core.ids import stable_id
from datasentinel.lineage import INFRA_NODE, LineageGraph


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
    alerts: Sequence[Alert], lineage: LineageGraph, max_gap: timedelta = timedelta(hours=3)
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
