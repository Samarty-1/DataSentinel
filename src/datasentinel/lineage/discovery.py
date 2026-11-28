"""Causal discovery of table dependencies from telemetry alone (phase 12 research).

The question is whether a platform without lineage instrumentation could recover which tables feed
which from their hourly activity series. Three standard estimators are compared with the observed
lineage, projected to table-to-table edges:

``granger``
    Directed. A → B if A's past improves an AR(p) forecast of B (F-test, Bonferroni over pairs).
``correlation``
    Undirected. |Pearson r| of the first differences above a threshold.
``partial_correlation``
    Undirected. Gaussian graphical model: partial correlations from the inverse covariance, which
    should remove indirect links (bronze → gold through silver).

Series are log1p-transformed and first-differenced so trend and growth do not create spurious
links. Nothing here knows the lineage; the evaluation compares the result with it afterwards.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence

import numpy as np
from scipy import stats

from datasentinel.lineage.graph import LineageGraph, NodeKind, node_kind


def table_edges(lineage: LineageGraph) -> set[tuple[str, str]]:
    """Table → table edges through one task (the lineage the estimators try to recover)."""
    graph = lineage.graph
    out = set()
    for task in graph.nodes:
        if node_kind(task) is not NodeKind.TASK:
            continue
        inputs = [n for n in graph.predecessors(task) if node_kind(n) is NodeKind.TABLE]
        outputs = [n for n in graph.successors(task) if node_kind(n) is NodeKind.TABLE]
        out |= {(a, b) for a in inputs for b in outputs if a != b}
    return out


def _prepare(values: np.ndarray) -> np.ndarray:
    x = np.log1p(np.abs(np.nan_to_num(values, nan=0.0)))
    return np.diff(x)


def granger_p(cause: np.ndarray, effect: np.ndarray, lags: int = 3) -> float:
    """p-value that ``cause``'s past adds nothing to an AR(``lags``) model of ``effect``."""
    n = len(effect)
    if n <= 3 * lags + 10:
        return 1.0
    y = effect[lags:]
    own = np.column_stack([effect[lags - k : n - k] for k in range(1, lags + 1)])
    other = np.column_stack([cause[lags - k : n - k] for k in range(1, lags + 1)])
    ones = np.ones((len(y), 1))
    restricted = np.hstack([ones, own])
    full = np.hstack([ones, own, other])
    rss_r = float(np.sum((y - restricted @ np.linalg.lstsq(restricted, y, rcond=None)[0]) ** 2))
    rss_f = float(np.sum((y - full @ np.linalg.lstsq(full, y, rcond=None)[0]) ** 2))
    dof = len(y) - full.shape[1]
    if rss_f <= 0 or dof <= 0:
        return 1.0
    f = ((rss_r - rss_f) / lags) / (rss_f / dof)
    return float(stats.f.sf(f, lags, dof))


def discover(
    activity: Mapping[str, np.ndarray],
    *,
    alpha: float = 0.01,
    lags: int = 3,
    corr_threshold: float = 0.5,
    pcorr_threshold: float = 0.2,
) -> dict[str, set[tuple[str, str]]]:
    """Edges found by each estimator over the given activity series (one per table)."""
    names = sorted(activity)
    data = {n: _prepare(activity[n]) for n in names}
    pairs = list(itertools.permutations(names, 2))
    granger = {(a, b) for a, b in pairs if granger_p(data[a], data[b], lags) < alpha / max(len(pairs), 1)}
    matrix = np.vstack([data[n] for n in names])
    corr = np.corrcoef(matrix)
    correlation = {
        (names[i], names[j])
        for i, j in itertools.combinations(range(len(names)), 2)
        if abs(corr[i, j]) > corr_threshold
    }
    precision = np.linalg.pinv(np.cov(matrix))
    d = np.sqrt(np.abs(np.diag(precision)))
    pcorr = -precision / np.outer(d, d)
    partial = {
        (names[i], names[j])
        for i, j in itertools.combinations(range(len(names)), 2)
        if abs(pcorr[i, j]) > pcorr_threshold
    }
    return {"granger": granger, "correlation": correlation, "partial_correlation": partial}


def edge_scores(
    found: set[tuple[str, str]], truth: set[tuple[str, str]], nodes: Sequence[str], *, directed: bool
) -> dict[str, float]:
    """Precision and recall of ``found`` against ``truth`` restricted to ``nodes``."""
    keep = set(nodes)
    truth = {(a, b) for a, b in truth if a in keep and b in keep}
    if not directed:
        truth = {tuple(sorted(e)) for e in truth}  # type: ignore[misc]
        found = {tuple(sorted(e)) for e in found}  # type: ignore[misc]
    hits = len(found & truth)
    return {
        "found": len(found),
        "true_edges": len(truth),
        "precision": hits / len(found) if found else float("nan"),
        "recall": hits / len(truth) if truth else float("nan"),
    }
