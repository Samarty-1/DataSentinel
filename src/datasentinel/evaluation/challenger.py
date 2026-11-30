"""Champion-challenger comparison of two saved detector models on a campaign with ground truth.

Both models score the same series and are judged on the same faults, so the recall difference is
paired: the bootstrap resamples faults and takes both models' outcome for each, which is far tighter
than comparing two independent intervals.

Decision rule (fixed in code, so it cannot be bent after seeing a result): recommend promoting the
challenger only if

* its recall is not worse by more than ``recall_margin`` (lower end of the paired 95% interval of
  challenger minus champion recall above ``-recall_margin``), and
* it raises fewer false incidents per day, or the same number with a higher alert precision.

The recommendation is advisory; promotion is a separate, attributed registry action.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np

from datasentinel.core.config import Settings
from datasentinel.detection import AlertEngine
from datasentinel.detection.calendar import load_platform_series
from datasentinel.evaluation.scoring import DetectionReport, score
from datasentinel.incidents import PRIMARY_GROUPING, build_incidents
from datasentinel.lineage.graph import observed_lineage
from datasentinel.pipelines.dag import CONSUMERS
from datasentinel.simulation.ground_truth import GroundTruthStore
from datasentinel.storage import OperationalStore


def paired_diff_ci(
    a: list[float], b: list[float], *, n: int = 2000, seed: int = 0
) -> tuple[float, float, float]:
    """Mean of b - a and its percentile bootstrap 95% interval, resampling pairs."""
    x = np.asarray(a, dtype=float)
    y = np.asarray(b, dtype=float)
    if len(x) != len(y) or len(x) == 0:
        raise ValueError("paired samples must be non-empty and the same length")
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(x), size=(n, len(x)))
    diffs = (y[idx] - x[idx]).mean(axis=1)
    return float((y - x).mean()), float(np.quantile(diffs, 0.025)), float(np.quantile(diffs, 0.975))


def _summary(report: DetectionReport) -> dict[str, Any]:
    return {
        "recall": report.recall,
        "alert_precision": report.alert_precision,
        "incident_precision": report.incident_precision,
        "false_incidents_per_day": report.false_incidents_per_day,
        "alerts": report.alerts,
        "incidents": report.incidents,
        "evidence_top3": report.top_k("evidence", 3),
    }


def compare_models(
    data_dir: Path,
    truth_path: Path,
    champion: dict[str, Any],
    challenger: dict[str, Any],
    *,
    grace: timedelta = timedelta(hours=12),
    recall_margin: float = 0.05,
) -> dict[str, Any]:
    settings = Settings(data_dir=data_dir)
    store = OperationalStore(settings.operational_db_url)
    truth = GroundTruthStore(truth_path)
    try:
        series = load_platform_series(store, settings.data_dir)
        if not series:
            raise ValueError(f"no metrics in {data_dir}")
        eval_end = series[0].index[-1].to_pydatetime() + timedelta(hours=1)
        lineage = observed_lineage(store.runs(), CONSUMERS)
        faults = truth.faults()
        engines = {
            "champion": AlertEngine.from_state(champion),
            "challenger": AlertEngine.from_state(challenger),
        }
        # Score from the later calibration end, so neither model is judged on the other's training days.
        start = max(e.calibration_end for e in engines.values())
        reports = {}
        for role, engine in engines.items():
            alerts, incidents = build_incidents(
                engine.alerts(engine.score(series), since=start), lineage, PRIMARY_GROUPING
            )
            reports[role] = score(
                alerts,
                incidents,
                faults,
                lineage,
                series=len(series),
                eval_start=start,
                eval_end=eval_end,
                grace=grace,
                methods=("evidence",),
            )
        detected = {role: [1.0 if o.detected else 0.0 for o in r.outcomes] for role, r in reports.items()}
        mean, lo, hi = paired_diff_ci(detected["champion"], detected["challenger"])
        a, b = _summary(reports["champion"]), _summary(reports["challenger"])
        non_inferior = lo > -recall_margin
        fewer_false = b["false_incidents_per_day"] < a["false_incidents_per_day"] or (
            b["false_incidents_per_day"] == a["false_incidents_per_day"]
            and b["alert_precision"] > a["alert_precision"]
        )
        reasons = [
            f"recall difference {mean:+.3f} [{lo:+.3f}, {hi:+.3f}]: "
            + ("within" if non_inferior else "outside")
            + f" the -{recall_margin:.2f} non-inferiority margin",
            "fewer false incidents per day (or equal with higher precision)"
            if fewer_false
            else "does not reduce false incidents",
        ]
        return {
            "data_dir": str(data_dir),
            "scored_from": start.isoformat(),
            "eval_end": eval_end.isoformat(),
            "faults": reports["champion"].faults,
            "champion": a,
            "challenger": b,
            "recall_difference": {"mean": mean, "ci95": [lo, hi]},
            "recommend_promotion": bool(non_inferior and fewer_false),
            "reasons": reasons,
        }
    finally:
        store.close()
        truth.close()
