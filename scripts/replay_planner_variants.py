"""Score rule-planner flag variants on finished campaigns without re-running detection per variant.

    python scripts/replay_planner_variants.py cache --var var --cache <dir> <camp> [<camp> ...]
    python scripts/replay_planner_variants.py run --var var --cache <dir> --variants <json> \
        --out <dir> --trial <n> <camp> [<camp> ...]

``cache`` runs the primary detection, grouping and evidence ranking once per campaign, exactly as
``evaluate-recovery`` does, and stores each fault's incident and hypotheses with the lineage and the
hourly records read from each source. ``run`` applies each variant (a JSON object
``{"name": {"FLAG": value, ...}}`` of ``datasentinel.recovery.planner`` flags) and writes
``recovery-<camp>-trial<n>.json`` with, per fault and variant, the composite, strict and
target-attributed outcomes, the plan's operations and its unwarranted targets.

Campaigns must be finished development-profile campaigns under ``--var`` with ground truth in
``--var/truth``. Use it only on campaigns that are already seen: it reads their ground truth.
"""

from __future__ import annotations

import argparse
import json
import pickle
from datetime import timedelta
from pathlib import Path
from typing import Any

from datasentinel.core.clock import SimulatedClock
from datasentinel.core.config import Settings
from datasentinel.detection import (
    PRIMARY_BATCH_WEIGHTING,
    PRIMARY_DETECTORS,
    PRIMARY_INCIDENTS_PER_DAY,
    PRIMARY_THRESHOLD_MULTIPLIER,
    PRIMARY_VOLUME_DETECTORS,
    PRIMARY_VOLUME_OWN_THRESHOLDS,
    AlertEngine,
    primary_inhibitions,
)
from datasentinel.detection.calendar import load_platform_series
from datasentinel.evaluation.recovery_attribution import attribute_plan
from datasentinel.evaluation.recovery_eval import _source_rows, outcome
from datasentinel.evaluation.scoring import matches
from datasentinel.incidents import PRIMARY_GROUPING, build_incidents
from datasentinel.lineage.graph import observed_lineage
from datasentinel.pipelines.dag import CONSUMERS, build_enterprise_dag
from datasentinel.rca import rank_root_causes
from datasentinel.recovery import planner
from datasentinel.simulation.ground_truth import GroundTruthStore
from datasentinel.storage import OperationalStore
from datasentinel.stores import open_event_log, open_lakehouse

GRACE = timedelta(hours=12)
DEFAULTS = {k: getattr(planner, k) for k in dir(planner) if k.isupper()}


def cache(var: Path, out: Path, camp: str, calibration_days: int) -> None:
    settings = Settings(data_dir=var / f"campaign-{camp}")
    store = OperationalStore(settings.operational_db_url)
    truth = GroundTruthStore(var / "truth" / f"{camp}.db")
    try:
        series = load_platform_series(store, settings.data_dir)
        calibration_end = series[0].index[0].to_pydatetime() + timedelta(days=calibration_days)
        eval_end = series[0].index[-1].to_pydatetime() + timedelta(hours=1)
        engine = AlertEngine(
            PRIMARY_DETECTORS,
            calibration_end=calibration_end,
            incidents_per_day=PRIMARY_INCIDENTS_PER_DAY,
            threshold_multiplier=PRIMARY_THRESHOLD_MULTIPLIER,
            batch_weighting=PRIMARY_BATCH_WEIGHTING,
            inhibitions=primary_inhibitions(),
            volume_detectors=PRIMARY_VOLUME_DETECTORS,
            volume_own_thresholds=PRIMARY_VOLUME_OWN_THRESHOLDS,
        )
        scored = engine.score(series)
        engine.fit(scored)
        lineage = observed_lineage(store.runs(), CONSUMERS)
        alerts, incidents = build_incidents(engine.alerts(scored), lineage, PRIMARY_GROUPING)
        incident_of = {a.alert_id: inc for inc in incidents for a in inc.alerts}
        rows_of = _source_rows(series, lineage)
        truth_faults = [f for f in truth.faults() if calibration_end <= f.start < eval_end]
        faults = []
        for fault in truth_faults:
            hits = sorted((a for a in alerts if matches(a, fault, GRACE)), key=lambda a: a.ts)
            incident = incident_of.get(hits[0].alert_id) if hits else None
            faults.append(
                {
                    "fault": fault.fault_id,
                    "kind": fault.kind,
                    "valid": list(fault.valid_recoveries),
                    "incident": incident,
                    "hypotheses": rank_root_causes(incident, lineage, "evidence") if incident else [],
                }
            )
        blob = {
            "faults": faults,
            "truth_faults": truth_faults,
            "lineage": lineage,
            "rows": {t: rows_of(t) for t in lineage.nodes if t.startswith("topic:")},
            "eval_end": eval_end,
        }
        (out / f"{camp}.pkl").write_bytes(pickle.dumps(blob))
    finally:
        store.close()
        truth.close()


def _apply(flags: dict[str, Any]) -> None:
    for name, value in {**DEFAULTS, **flags}.items():
        if name not in DEFAULTS:
            raise SystemExit(f"unknown planner flag {name}")
        setattr(planner, name, value)


def run(var: Path, cache_dir: Path, camp: str, variants: dict[str, dict[str, Any]]) -> list[dict]:
    # The cache is this script's own output for a local campaign.
    blob = pickle.loads((cache_dir / f"{camp}.pkl").read_bytes())  # noqa: S301
    settings = Settings(data_dir=var / f"campaign-{camp}")
    store = OperationalStore(settings.operational_db_url)
    lakehouse = open_lakehouse(settings)
    event_log = open_event_log(settings)
    rows = []
    try:
        dag = build_enterprise_dag(event_log, lakehouse, store, SimulatedClock(blob["eval_end"])).dag
        source_rows = blob["rows"].get
        for f in blob["faults"]:
            row = {"fault": f["fault"], "kind": f["kind"], "valid": f["valid"]}
            row["top"] = f["hypotheses"][0].node if f["hypotheses"] else None
            for name, flags in variants.items():
                inc = f["incident"]
                if inc is None:
                    row |= {name: "missed", f"{name}_strict": "missed", f"{name}_attr": "missed"}
                    continue
                _apply(flags)
                plan = planner.plan_recovery(
                    inc, f["hypotheses"], blob["lineage"], lakehouse, dag, inc.end, source_rows
                )
                attribution = attribute_plan(plan, inc, blob["truth_faults"], blob["lineage"], GRACE)
                row |= {
                    name: outcome(plan, f["valid"]),
                    f"{name}_strict": outcome(plan, f["valid"], composite=False),
                    f"{name}_attr": attribution.outcomes[f["fault"]],
                    f"{name}_utargets": [list(t) for t in attribution.unwarranted_targets],
                    f"{name}_pid": plan.plan_id,
                    f"{name}_ops": [s.op for s in plan.steps],
                    f"{name}_why": plan.rationale[:400],
                }
            rows.append(row)
    finally:
        _apply({})
        event_log.close()
        lakehouse.close()
        store.close()
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=("cache", "run"))
    parser.add_argument("campaign", nargs="+")
    parser.add_argument("--var", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--calibration-days", type=int, default=21)
    parser.add_argument("--variants", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--trial", type=int)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    if args.command == "cache":
        for camp in args.campaign:
            cache(args.var, args.cache, camp, args.calibration_days)
            print(f"cached {camp}", flush=True)
        return
    if args.variants is None or args.out is None or args.trial is None:
        parser.error("run needs --variants, --out and --trial")
    variants = json.loads(args.variants.read_text(encoding="utf-8"))
    args.out.mkdir(parents=True, exist_ok=True)
    for camp in args.campaign:
        rows = run(args.var, args.cache, camp, variants)
        path = args.out / f"recovery-{camp}-trial{args.trial}.json"
        path.write_text(json.dumps(rows, indent=1, default=str) + "\n", encoding="utf-8")
        print(f"scored {camp}", flush=True)


if __name__ == "__main__":
    main()
