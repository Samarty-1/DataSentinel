"""Lineage graph.

Nodes are named ``topic:<name>``, ``<namespace>.<table>``, ``task:<id>``, ``dashboard:<name>``,
``model:<name>`` and one infrastructure node, ``infra:compute``, that every task runs on. Edges point
in the direction data flows: topic → ingest task → bronze table → silver task → silver table → …,
plus ``infra:compute`` → every task.

The graph is built from what tasks *record* about their inputs and outputs (observed lineage), and
can be built from the DAG definition before any run (declared lineage); both use the same rules.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

import networkx as nx

from datasentinel.contracts import TaskRun

INFRA_NODE = "infra:compute"


class NodeKind(StrEnum):
    TOPIC = "topic"
    TABLE = "table"
    TASK = "task"
    CONSUMER = "consumer"
    INFRA = "infra"


def node_kind(node: str) -> NodeKind:
    prefix = node.split(":", 1)[0] if ":" in node else ""
    return {
        "topic": NodeKind.TOPIC,
        "task": NodeKind.TASK,
        "dashboard": NodeKind.CONSUMER,
        "model": NodeKind.CONSUMER,
        "infra": NodeKind.INFRA,
    }.get(prefix, NodeKind.TABLE)


@dataclass(frozen=True)
class TaskEdges:
    task_id: str
    inputs: Sequence[str]
    outputs: Sequence[str]


class LineageGraph:
    def __init__(self, graph: nx.DiGraph) -> None:
        self.graph = graph

    @property
    def nodes(self) -> list[str]:
        return sorted(self.graph.nodes)

    def upstream(self, node: str) -> set[str]:
        return set(nx.ancestors(self.graph, node))

    def downstream(self, node: str) -> set[str]:
        return set(nx.descendants(self.graph, node))

    def depth(self, node: str) -> int:
        """Longest path from any source to ``node``."""
        return int(max((len(p) - 1 for p in _paths_to(self.graph, node)), default=0))

    def has_cycle(self) -> bool:
        return not nx.is_directed_acyclic_graph(self.graph)

    def data_downstream(self, node: str) -> set[str]:
        """Descendants that hold data (tables and consumers), excluding tasks and infra."""
        return {n for n in self.downstream(node) if node_kind(n) in (NodeKind.TABLE, NodeKind.CONSUMER)}

    def consumers_affected(self, node: str) -> set[str]:
        return {n for n in self.downstream(node) if node_kind(n) is NodeKind.CONSUMER}


def _paths_to(graph: nx.DiGraph, node: str) -> Iterable[list[str]]:
    sources = [n for n in nx.ancestors(graph, node) if graph.in_degree(n) == 0] or [node]
    for source in sources:
        yield from nx.all_simple_paths(graph, source, node) if source != node else [[node]]


def build_lineage(
    tasks: Iterable[TaskEdges],
    consumers: Mapping[str, Sequence[str]],
    *,
    criticality: Mapping[str, float] | None = None,
    task_edge_source: str = "declared",
) -> LineageGraph:
    """Edges carry ``source``: ``observed`` (recorded by task runs) or ``declared`` (configuration)."""
    graph = nx.DiGraph()
    graph.add_node(INFRA_NODE, kind=NodeKind.INFRA.value)
    for task in tasks:
        task_node = f"task:{task.task_id}"
        graph.add_node(task_node, kind=NodeKind.TASK.value)
        graph.add_edge(INFRA_NODE, task_node, source="declared")
        for source in task.inputs:
            graph.add_node(source, kind=node_kind(source).value)
            graph.add_edge(source, task_node, source=task_edge_source)
        for target in task.outputs:
            graph.add_node(target, kind=node_kind(target).value)
            graph.add_edge(task_node, target, source=task_edge_source)
    for consumer, tables in consumers.items():
        graph.add_node(consumer, kind=NodeKind.CONSUMER.value)
        for table in tables:
            graph.add_edge(table, consumer, source="declared")
    for node, weight in (criticality or {}).items():
        if node in graph:
            graph.nodes[node]["criticality"] = weight
    return LineageGraph(graph)


def observed_lineage(runs: Iterable[TaskRun], consumers: Mapping[str, Sequence[str]]) -> LineageGraph:
    """Lineage from the inputs and outputs that task runs actually recorded."""
    edges = {run.task_id: TaskEdges(run.task_id, run.inputs, run.outputs) for run in runs}
    return build_lineage(edges.values(), consumers, task_edge_source="observed")
