"""Phase 12 research evaluation: learned RCA, failure prediction and causal lineage discovery.

Models are trained on earlier campaigns and tested on a later one that none of them saw. Each method
is reported next to the baseline it has to beat on the same cases:

* learned ranker vs the hand-built ``evidence`` ranker (paired over the test campaign's faults);
* failure predictor vs persistence and the training base rate (Brier score, AUC);
* telemetry-only causal discovery vs the observed lineage (edge precision and recall).

The neural detector is scored by ``evaluate`` like any other detector configuration.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np

from datasentinel.core.config import Settings
from datasentinel.detection import (
    PRIMARY_BATCH_WEIGHTING,
    PRIMARY_DETECTORS,
    PRIMARY_INCIDENTS_PER_DAY,
    PRIMARY_THRESHOLD_MULTIPLIER,
    PRIMARY_VOLUME_DETECTORS,
    PRIMARY_VOLUME_OWN_THRESHOLDS,
    AlertEngine,
    Series,
    primary_inhibitions,
)
from datasentinel.detection.calendar import load_platform_series
from datasentinel.detection.failure import FailureData, FailurePredictor, failure_dataset, score_predictions
from datasentinel.evaluation.challenger import paired_diff_ci
from datasentinel.evaluation.scoring import matches
from datasentinel.incidents import PRIMARY_GROUPING, DetectedIncident, build_incidents
from datasentinel.lineage import LineageGraph
from datasentinel.lineage.discovery import discover, edge_scores, table_edges
from datasentinel.lineage.graph import observed_lineage
from datasentinel.pipelines.dag import CONSUMERS
from datasentinel.rca import rank_root_causes
from datasentinel.rca.learned import LearnedRanker
from datasentinel.simulation.ground_truth import GroundTruthStore
from datasentinel.storage import OperationalStore

# Activity series that stand for a table in causal discovery.
ACTIVITY = (("bronze.", "records_written"), ("silver.", "rows_valid"), ("gold.", "rows_written"))


@dataclass(frozen=True)
class CampaignRef:
    data_dir: Path
    truth: Path
    calibration_days: int


@dataclass
class Loaded:
    ref: CampaignRef
    series: list[Series]
    lineage: LineageGraph
    examples: list[tuple[DetectedIncident, LineageGraph, str]]
    calibration_end: Any


def _load(
    ref: CampaignRef, detectors: tuple[str, ...], incidents_per_day: float | None, multiplier: float
) -> Loaded:
    settings = Settings(data_dir=ref.data_dir)
    store = OperationalStore(settings.operational_db_url)
    truth = GroundTruthStore(ref.truth)
    try:
        series = load_platform_series(store, ref.data_dir)
        index = series[0].index
        calibration_end = index[0].to_pydatetime() + timedelta(days=ref.calibration_days)
        eval_end = index[-1].to_pydatetime() + timedelta(hours=1)
        lineage = observed_lineage(store.runs(), CONSUMERS)
        engine = AlertEngine(
            detectors,
            calibration_end=calibration_end,
            incidents_per_day=incidents_per_day,
            threshold_multiplier=multiplier,
            batch_weighting=PRIMARY_BATCH_WEIGHTING,
            inhibitions=primary_inhibitions(),
            volume_detectors=PRIMARY_VOLUME_DETECTORS,
            volume_own_thresholds=PRIMARY_VOLUME_OWN_THRESHOLDS,
        )
        scored = engine.score(series)
        engine.fit(scored)
        alerts, incidents = build_incidents(engine.alerts(scored), lineage, PRIMARY_GROUPING)
        incident_of = {a.alert_id: inc for inc in incidents for a in inc.alerts}
        examples = []
        grace = timedelta(hours=12)
        for fault in truth.faults():
            if not calibration_end <= fault.start < eval_end:
                continue
            hits = sorted((a for a in alerts if matches(a, fault, grace)), key=lambda a: a.ts)
            incident = incident_of.get(hits[0].alert_id) if hits else None
            if incident is not None:
                examples.append((incident, lineage, fault.root_cause))
        return Loaded(ref, series, lineage, examples, calibration_end)
    finally:
        store.close()
        truth.close()


def _rank_of(hypotheses: list[Any], root: str) -> int | None:
    nodes = [h.node for h in hypotheses]
    return nodes.index(root) + 1 if root in nodes else None


def _learned_rca(train: list[Loaded], test: Loaded) -> dict[str, Any]:
    ranker = LearnedRanker.fit([e for c in train for e in c.examples])
    learned, evidence = [], []
    for incident, lineage, root in test.examples:
        learned.append(_rank_of(ranker.rank(incident, lineage), root))
        evidence.append(_rank_of(rank_root_causes(incident, lineage, "evidence"), root))

    def at(ranks: list[int | None], k: int) -> list[float]:
        return [1.0 if r is not None and r <= k else 0.0 for r in ranks]

    out: dict[str, Any] = {
        "train_incidents": sum(len(c.examples) for c in train),
        "test_incidents": len(test.examples),
        "coefficients": ranker.coefficients(),
    }
    for k in (1, 3):
        mean, lo, hi = paired_diff_ci(at(evidence, k), at(learned, k))
        out[f"top{k}"] = {
            "learned": float(np.mean(at(learned, k))) if learned else float("nan"),
            "evidence": float(np.mean(at(evidence, k))) if evidence else float("nan"),
            "difference": mean,
            "difference_ci95": [lo, hi],
        }
    return out


def _concat(parts: list[FailureData]) -> FailureData:
    return FailureData(
        np.vstack([p.x for p in parts]),
        np.concatenate([p.y for p in parts]),
        np.concatenate([p.task for p in parts]),
        np.concatenate([p.ts for p in parts]),
    )


def _failure(train: list[Loaded], test: Loaded) -> dict[str, Any]:
    train_data = _concat([failure_dataset(c.series, c.calibration_end) for c in train])
    test_data = failure_dataset(test.series, test.calibration_end)
    model = FailurePredictor.fit(train_data)
    base_rate = float(train_data.y.mean())
    return {
        "train_rows": len(train_data.y),
        "test": {
            "model": score_predictions(test_data.y, model.predict(test_data)),
            "persistence": score_predictions(test_data.y, test_data.x[:, 0]),
            "base_rate": score_predictions(test_data.y, np.full(len(test_data.y), base_rate)),
        },
    }


def _activity(series: list[Series]) -> dict[str, np.ndarray]:
    out = {}
    for s in series:
        for prefix, metric in ACTIVITY:
            if s.entity.startswith(prefix) and s.metric == metric:
                out[s.entity] = s.values
    return out


def _causal(campaign: Loaded) -> dict[str, Any]:
    activity = _activity(campaign.series)
    truth = table_edges(campaign.lineage)
    found = discover(activity)
    nodes = sorted(activity)
    return {
        "tables": nodes,
        "true_edges": sorted(f"{a} -> {b}" for a, b in truth if a in activity and b in activity),
        "methods": {
            name: {
                **edge_scores(edges, truth, nodes, directed=name == "granger"),
                "edges": sorted(f"{a} -> {b}" for a, b in edges),
            }
            for name, edges in found.items()
        },
    }


def evaluate_research(
    train: list[CampaignRef],
    test: CampaignRef,
    *,
    detectors: tuple[str, ...] = PRIMARY_DETECTORS,
    incidents_per_day: float | None = PRIMARY_INCIDENTS_PER_DAY,
    threshold_multiplier: float = PRIMARY_THRESHOLD_MULTIPLIER,
) -> dict[str, Any]:
    loaded_train = [_load(r, detectors, incidents_per_day, threshold_multiplier) for r in train]
    loaded_test = _load(test, detectors, incidents_per_day, threshold_multiplier)
    return {
        "train": [str(r.data_dir) for r in train],
        "test": str(test.data_dir),
        "detectors": list(detectors),
        "incidents_per_day": incidents_per_day,
        "threshold_multiplier": threshold_multiplier,
        "batch_weighting": PRIMARY_BATCH_WEIGHTING,
        "volume_detectors": list(PRIMARY_VOLUME_DETECTORS),
        "volume_own_thresholds": PRIMARY_VOLUME_OWN_THRESHOLDS,
        "grouping": asdict(PRIMARY_GROUPING),
        "inhibit_symptoms": bool(primary_inhibitions()),
        "learned_rca": _learned_rca(loaded_train, loaded_test),
        "failure_prediction": _failure(loaded_train, loaded_test),
        "causal_discovery": {str(c.ref.data_dir): _causal(c) for c in [*loaded_train, loaded_test]},
    }
