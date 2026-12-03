"""Evaluate detector and RCA configurations on a finished campaign."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from datasentinel.core.config import Settings
from datasentinel.detection import AlertEngine, default_inhibitions
from datasentinel.detection.calendar import load_platform_series
from datasentinel.detection.multivariate import isolation_forest_alerts
from datasentinel.evaluation.scoring import DetectionReport, bootstrap_ci, score
from datasentinel.incidents import Grouping, build_incidents
from datasentinel.lineage.graph import observed_lineage
from datasentinel.pipelines.dag import CONSUMERS
from datasentinel.simulation.ground_truth import GroundTruthStore
from datasentinel.storage import OperationalStore

UNDIRECTED = Grouping()


@dataclass(frozen=True)
class DetectorConfig:
    name: str
    detectors: tuple[str, ...]
    min_votes: int = 1
    per_series: bool = True
    false_alerts_per_series_day: float = 0.05
    # Platform-wide false-incident budget per day; None keeps only the per-series budget.
    incidents_per_day: float | None = None
    # Fixed platform-wide threshold multiplier (trial 14), the alternative to a budget.
    threshold_multiplier: float = 1.0
    # Trial 15: batch-size weighting of column-profile scores; referential symptom inhibition.
    batch_weighting: bool = False
    inhibit_symptoms: bool = False
    # Trial 16: extra detectors on volume series only.
    volume_detectors: tuple[str, ...] = ()
    volume_own_thresholds: bool = False
    # Trial 16: incidents join only upstream/downstream alerts; trial 17: the refinements.
    grouping: Grouping = UNDIRECTED


TRIAL15_MULTIPLIERS = (1.0, 1.25, 1.5, 1.75, 2.0, 2.5)
# Trial 17 corroboration thresholds (minimum strength of an incident's only alert).
TRIAL17_CORROBORATE = (1.25, 1.5)
# Trial 18: a weak part folds only into a part at least this many times its alert weight.
TRIAL18_FOLD_RATIO = 3.0
# Trial 16 volume-detector candidates, added to the trial 15 primary (rolling_z_bwi_x1.5).
TRIAL16_VOLUME = {
    "vsr": ("seasonal_robust_z",),
    "vsw": ("seasonal_window_z",),
    "vsrw": ("seasonal_robust_z", "seasonal_window_z"),
}

DEFAULT_CONFIGS = (
    DetectorConfig("rolling_z", ("rolling_z",)),
    DetectorConfig("robust_z", ("robust_z",)),
    DetectorConfig("seasonal_robust_z", ("seasonal_robust_z",)),
    DetectorConfig("ewma", ("ewma",)),
    DetectorConfig("cusum", ("cusum",)),
    DetectorConfig("iqr", ("iqr",)),
    DetectorConfig("ensemble_any", ("seasonal_robust_z", "robust_z", "cusum")),
    DetectorConfig("ensemble_2of3", ("seasonal_robust_z", "robust_z", "cusum"), min_votes=2),
    DetectorConfig("seasonal_pooled_only", ("seasonal_robust_z",), per_series=False),
    DetectorConfig("isolation_forest", ("isolation_forest",)),
    DetectorConfig("seasonal_budget_0.5", ("seasonal_robust_z",), incidents_per_day=0.5),
    DetectorConfig("seasonal_budget_0.25", ("seasonal_robust_z",), incidents_per_day=0.25),
    DetectorConfig("seasonal_budget_0.1", ("seasonal_robust_z",), incidents_per_day=0.1),
    DetectorConfig("rolling_budget_0.5", ("rolling_z",), incidents_per_day=0.5),
    DetectorConfig("rolling_budget_0.25", ("rolling_z",), incidents_per_day=0.25),
    # Trial 14 candidates for the fixed multiplier (rolling_z itself is the 1.0 candidate).
    *(
        DetectorConfig(f"rolling_z_x{m:g}", ("rolling_z",), threshold_multiplier=m)
        for m in (1.25, 1.5, 1.75, 2.0, 2.5, 3.0)
    ),
    # Trial 15 candidates: batch weighting (bw), inhibition (inh), both (bwi), at each multiplier.
    *(
        DetectorConfig(
            f"rolling_z_{tag}_x{m:g}",
            ("rolling_z",),
            threshold_multiplier=m,
            batch_weighting=bw,
            inhibit_symptoms=inh,
        )
        for tag, bw, inh in (("bw", True, False), ("inh", False, True), ("bwi", True, True))
        for m in TRIAL15_MULTIPLIERS
    ),
    # Trial 16 candidates: the trial 15 primary with volume detectors (pooled or own thresholds) and
    # directed grouping (dg). The trial 15 primary itself is rolling_z_bwi_x1.5.
    *(
        DetectorConfig(
            f"rolling_z_bwi_x1.5{'_' + tag if tag else ''}{'_own' if own else ''}{'_dg' if dg else ''}",
            ("rolling_z",),
            threshold_multiplier=1.5,
            batch_weighting=True,
            inhibit_symptoms=True,
            volume_detectors=volume,
            volume_own_thresholds=own,
            grouping=Grouping(directed=dg),
        )
        for dg in (False, True)
        for own in (False, True)
        for tag, volume in (("", ()), *TRIAL16_VOLUME.items())
        if (tag or not own) and (tag or dg)
    ),
    # Trial 17 candidates: the round-5 primary (rolling_z_bwi_x1.5_vsrw_dg) with bridge splitting
    # (br), weak-fragment folding (fw) and corroboration of lone weak alerts (c<k>).
    *(
        DetectorConfig(
            f"rolling_z_bwi_x1.5_vsrw_dg{suffix}",
            ("rolling_z",),
            threshold_multiplier=1.5,
            batch_weighting=True,
            inhibit_symptoms=True,
            volume_detectors=TRIAL16_VOLUME["vsrw"],
            grouping=Grouping(directed=True, split_bridges=br, fold_weak=fw, corroborate=k),
        )
        for suffix, br, fw, k in (
            ("_br", True, False, 0.0),
            ("_fw", False, True, 0.0),
            ("_br_fw", True, True, 0.0),
            *((f"_br_fw_c{k:g}", True, True, k) for k in TRIAL17_CORROBORATE),
        )
    ),
    # Trial 18 candidates: folding only into a part at least three times heavier (fw3), with and
    # without bridge splitting, with and without corroboration at 1.25.
    *(
        DetectorConfig(
            f"rolling_z_bwi_x1.5_vsrw_dg{suffix}",
            ("rolling_z",),
            threshold_multiplier=1.5,
            batch_weighting=True,
            inhibit_symptoms=True,
            volume_detectors=TRIAL16_VOLUME["vsrw"],
            grouping=Grouping(
                directed=True, split_bridges=br, fold_weak=True, fold_ratio=TRIAL18_FOLD_RATIO, corroborate=k
            ),
        )
        for suffix, br, k in (
            ("_fw3", False, 0.0),
            ("_fw3_c1.25", False, 1.25),
            ("_br_fw3", True, 0.0),
            ("_br_fw3_c1.25", True, 1.25),
        )
    ),
    # Trial 29 candidate: bridge splitting with tasks that only waited kept in the heaviest group.
    DetectorConfig(
        "rolling_z_bwi_x1.5_vsrw_dg_brw_fw3_c1.25",
        ("rolling_z",),
        threshold_multiplier=1.5,
        batch_weighting=True,
        inhibit_symptoms=True,
        volume_detectors=TRIAL16_VOLUME["vsrw"],
        grouping=Grouping(
            directed=True,
            split_bridges=True,
            fold_weak=True,
            fold_ratio=TRIAL18_FOLD_RATIO,
            corroborate=1.25,
            waiting_joins=True,
        ),
    ),
    # Phase 12 research tier: reported against the statistical tier, not eligible as the primary.
    DetectorConfig("mlp_forecast", ("mlp_forecast",)),
)


def overlapping(faults: Sequence[Any]) -> set[str]:
    """Ids of faults whose window overlaps another fault's (two simultaneous root causes)."""
    out = set()
    for a in faults:
        for b in faults:
            if a.fault_id != b.fault_id and a.start < b.end and b.start < a.end:
                out.add(a.fault_id)
    return out


def _overlap_split(report: DetectionReport) -> dict[str, Any]:
    """Recall and RCA accuracy for faults that ran alone vs alongside another fault."""
    shared = overlapping([o.fault for o in report.outcomes])
    split: dict[str, Any] = {}
    for group, members in (
        ("single", [o for o in report.outcomes if o.fault.fault_id not in shared]),
        ("overlapping", [o for o in report.outcomes if o.fault.fault_id in shared]),
    ):
        detected = [o for o in members if o.detected]
        entry: dict[str, Any] = {"faults": len(members), "detected": len(detected)}
        for method in ("evidence", "pagerank", "coverage", "earliest"):
            for k in (1, 3):
                hits = sum(1 for o in detected if (r := o.rca_rank.get(method)) is not None and r <= k)
                entry[f"{method}_top{k}"] = hits / len(detected) if detected else float("nan")
        split[group] = entry
    return split


def _report_dict(config: DetectorConfig, report: DetectionReport, seconds: float) -> dict[str, Any]:
    detected = [1.0 if o.detected else 0.0 for o in report.outcomes]
    out: dict[str, Any] = {
        "config": config.name,
        "detectors": list(config.detectors),
        "min_votes": config.min_votes,
        "per_series_thresholds": config.per_series,
        "faults": report.faults,
        "detected": report.detected_faults,
        "recall": report.recall,
        "recall_ci95": bootstrap_ci(detected),
        "alerts": report.alerts,
        "alert_precision": report.alert_precision,
        "incidents": report.incidents,
        "incident_precision": report.incident_precision,
        "false_alerts_per_series_day": report.false_alerts_per_series_day,
        "false_incidents_per_day": report.false_incidents_per_day,
        "median_latency_hours": report.median_latency_hours,
        "seconds": round(seconds, 2),
        "rca": {},
        "per_kind": {},
    }
    for method in ("earliest", "coverage", "pagerank", "evidence"):
        top1 = [1.0 if (r := o.rca_rank.get(method)) == 1 else 0.0 for o in report.outcomes if o.detected]
        top3 = [
            1.0 if (r := o.rca_rank.get(method)) is not None and r <= 3 else 0.0
            for o in report.outcomes
            if o.detected
        ]
        out["rca"][method] = {
            "top1": report.top_k(method, 1),
            "top3": report.top_k(method, 3),
            "top1_ci95": bootstrap_ci(top1),
            "top3_ci95": bootstrap_ci(top3),
        }
    out["rca_by_overlap"] = _overlap_split(report)
    kinds: dict[str, dict[str, Any]] = {}
    for o in report.outcomes:
        entry = kinds.setdefault(
            o.fault.kind, {"faults": 0, "detected": 0, "latency": [], "evidence_top1": 0}
        )
        entry["faults"] += 1
        if o.detected:
            entry["detected"] += 1
            entry["latency"].append(o.latency_hours)
            if o.rca_rank.get("evidence") == 1:
                entry["evidence_top1"] += 1
    out["per_kind"] = {k: {**v, "latency": sorted(v["latency"])} for k, v in sorted(kinds.items())}
    return out


def evaluate_campaign(
    data_dir: Path,
    truth_path: Path,
    *,
    calibration_days: int = 14,
    configs: Sequence[DetectorConfig] = DEFAULT_CONFIGS,
    grace: timedelta = timedelta(hours=12),
) -> dict[str, Any]:
    settings = Settings(data_dir=data_dir)
    store = OperationalStore(settings.operational_db_url)
    truth = GroundTruthStore(truth_path)
    try:
        series = load_platform_series(store, settings.data_dir)
        if not series:
            raise ValueError(f"no metrics in {data_dir}")
        index = series[0].index
        calibration_end = index[0].to_pydatetime() + timedelta(days=calibration_days)
        eval_end = index[-1].to_pydatetime() + timedelta(hours=1)
        lineage = observed_lineage(store.runs(), CONSUMERS)
        faults = truth.faults()
        results = []
        scored_cache: dict[tuple[tuple[str, ...], bool, tuple[str, ...]], Any] = {}
        inhibitions = default_inhibitions()
        for config in configs:
            started = time.perf_counter()
            engine = AlertEngine(
                config.detectors if config.detectors != ("isolation_forest",) else ("robust_z",),
                calibration_end=calibration_end,
                false_alerts_per_series_day=config.false_alerts_per_series_day,
                per_series=config.per_series,
                min_votes=config.min_votes,
                incidents_per_day=config.incidents_per_day,
                threshold_multiplier=config.threshold_multiplier,
                batch_weighting=config.batch_weighting,
                inhibitions=inhibitions if config.inhibit_symptoms else (),
                volume_detectors=config.volume_detectors,
                volume_own_thresholds=config.volume_own_thresholds,
            )
            if config.detectors == ("isolation_forest",):
                alerts = isolation_forest_alerts(
                    series,
                    calibration_end=calibration_end,
                    false_alerts_per_entity_day=config.false_alerts_per_series_day,
                )
            else:
                key = (config.detectors, config.batch_weighting, config.volume_detectors)
                if key not in scored_cache:
                    scored_cache[key] = engine.score(series)
                scored = scored_cache[key]
                engine.fit(scored)
                alerts = engine.alerts(scored)
            alerts, incidents = build_incidents(alerts, lineage, config.grouping)
            report = score(
                alerts,
                incidents,
                faults,
                lineage,
                series=len(series),
                eval_start=calibration_end,
                eval_end=eval_end,
                grace=grace,
            )
            entry = _report_dict(config, report, time.perf_counter() - started)
            entry["incidents_per_day_budget"] = config.incidents_per_day
            entry["threshold_multiplier"] = engine.multiplier
            entry["batch_weighting"] = config.batch_weighting
            entry["inhibit_symptoms"] = config.inhibit_symptoms
            entry["volume_detectors"] = list(config.volume_detectors)
            entry["volume_own_thresholds"] = config.volume_own_thresholds
            entry["directed_grouping"] = config.grouping.directed
            entry["grouping"] = asdict(config.grouping)
            results.append(entry)
        return {
            "data_dir": str(data_dir),
            "series": len(series),
            "hours": len(index),
            "calibration_end": calibration_end.isoformat(),
            "eval_end": eval_end.isoformat(),
            "grace_hours": grace.total_seconds() / 3600,
            "faults_in_eval": sum(1 for f in faults if calibration_end <= f.start < eval_end),
            "held_out_faults": sum(1 for f in faults if f.held_out),
            "results": results,
        }
    finally:
        store.close()
        truth.close()
