"""``datasentinel model ...``: fit, list, promote, drift-check and compare detector models."""

from __future__ import annotations

import argparse
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from datasentinel.core.config import Settings
from datasentinel.detection.calendar import load_platform_series


def add_parser(sub: Any) -> None:
    model = sub.add_parser("model", help="detector model registry, drift and champion-challenger")
    actions = model.add_subparsers(dest="action", required=True)

    fit = actions.add_parser("fit", help="fit a detector model on a data dir and register it as a candidate")
    fit.add_argument("--data-dir", required=True)
    fit.add_argument("--calibration-days", type=int, default=14)
    fit.add_argument("--detectors", help="comma-separated (default: the frozen primary)")
    fit.add_argument("--incidents-per-day", type=float, help="platform-wide false-incident budget")
    fit.add_argument(
        "--threshold-multiplier",
        type=float,
        help="fixed platform-wide threshold multiplier (default: the frozen primary's, without a budget)",
    )
    fit.add_argument("--description", default="")

    listing = actions.add_parser("list", help="list versions, stages and transitions")
    listing.add_argument("--data-dir", required=True)

    promote = actions.add_parser("promote", help="make a version the champion (attributed, with evidence)")
    promote.add_argument("--data-dir", required=True)
    promote.add_argument("--version", type=int, required=True)
    promote.add_argument("--actor", required=True)
    promote.add_argument("--reason", required=True)
    promote.add_argument("--evidence", required=True, help="comparison run id or a path to its report")

    drift = actions.add_parser("drift", help="input and output drift of the champion (or --version)")
    drift.add_argument("--data-dir", required=True)
    drift.add_argument("--version", type=int)
    drift.add_argument("--recent-days", type=int, default=7)

    compare = actions.add_parser("compare", help="champion vs challenger on a campaign with ground truth")
    compare.add_argument("--data-dir", required=True)
    compare.add_argument("--truth", required=True)
    compare.add_argument("--champion", type=int, required=True)
    compare.add_argument("--challenger", type=int, required=True)
    compare.add_argument("--out", required=True)


def run(args: argparse.Namespace) -> int:
    from datasentinel.mlops import DETECTOR_MODEL, MLOpsStore, ModelRegistry, Tracker  # noqa: PLC0415

    settings = Settings(data_dir=Path(args.data_dir))
    store = MLOpsStore(settings.mlops_target)
    registry = ModelRegistry(store)
    try:
        if args.action == "fit":
            return _fit(args, settings, registry, Tracker(store), DETECTOR_MODEL)
        if args.action == "list":
            out = {
                "versions": [
                    {
                        "version": v.version,
                        "stage": v.stage.value,
                        "created_at": v.created_at,
                        "fingerprint": v.fingerprint,
                        "run_id": v.run_id,
                        "detectors": v.state["detectors"],
                        "incidents_per_day": v.state["incidents_per_day"],
                        "multiplier": v.state["multiplier"],
                        "description": v.description,
                    }
                    for v in registry.versions(DETECTOR_MODEL)
                ],
                "history": registry.history(DETECTOR_MODEL),
            }
            print(json.dumps(out, indent=2))
            return 0
        if args.action == "promote":
            version = registry.promote(
                DETECTOR_MODEL,
                args.version,
                actor=args.actor,
                reason=args.reason,
                evidence={"reference": args.evidence},
            )
            print(json.dumps({"version": version.version, "stage": version.stage.value}))
            return 0
        if args.action == "drift":
            return _drift(args, settings, registry, DETECTOR_MODEL)
        return _compare(args, registry, Tracker(store), DETECTOR_MODEL)
    finally:
        store.close()


def _fit(args: argparse.Namespace, settings: Settings, registry: Any, tracker: Any, name: str) -> int:
    from datasentinel.detection import (  # noqa: PLC0415
        PRIMARY_BATCH_WEIGHTING,
        PRIMARY_DETECTORS,
        PRIMARY_THRESHOLD_MULTIPLIER,
        PRIMARY_VOLUME_DETECTORS,
        PRIMARY_VOLUME_OWN_THRESHOLDS,
        AlertEngine,
        primary_inhibitions,
    )
    from datasentinel.storage import OperationalStore  # noqa: PLC0415

    detectors = tuple(args.detectors.split(",")) if args.detectors else PRIMARY_DETECTORS
    ops = OperationalStore(settings.operational_db_url)
    try:
        series = load_platform_series(ops, settings.data_dir)
    finally:
        ops.close()
    if not series:
        print("no metrics recorded yet")
        return 1
    calibration_end = series[0].index[0].to_pydatetime() + timedelta(days=args.calibration_days)
    multiplier = args.threshold_multiplier
    if multiplier is None:
        multiplier = 1.0 if args.incidents_per_day is not None else PRIMARY_THRESHOLD_MULTIPLIER
    params = {
        "detectors": list(detectors),
        "calibration_days": args.calibration_days,
        "incidents_per_day": args.incidents_per_day,
        "threshold_multiplier": multiplier,
    }
    data = {"data_dir": str(settings.data_dir), "series": len(series), "calibration_end": calibration_end}
    with tracker.run("detector-fit", ",".join(detectors), params, data) as tracked:
        engine = AlertEngine(
            detectors,
            calibration_end=calibration_end,
            incidents_per_day=args.incidents_per_day,
            threshold_multiplier=multiplier,
            batch_weighting=PRIMARY_BATCH_WEIGHTING,
            inhibitions=primary_inhibitions(),
            volume_detectors=PRIMARY_VOLUME_DETECTORS,
            volume_own_thresholds=PRIMARY_VOLUME_OWN_THRESHOLDS,
        )
        engine.fit(engine.score(series))
        tracked.log_metrics(multiplier=engine.multiplier, budget_curve=engine.budget_curve)
        version = registry.register(name, engine.state(), run_id=tracked.run_id, description=args.description)
    print(json.dumps({"version": version.version, "stage": version.stage.value, "run_id": tracked.run_id}))
    return 0


def _drift(args: argparse.Namespace, settings: Settings, registry: Any, name: str) -> int:
    from datasentinel.detection import AlertEngine  # noqa: PLC0415
    from datasentinel.mlops import drift_report  # noqa: PLC0415
    from datasentinel.storage import OperationalStore  # noqa: PLC0415

    model = registry.get(name, args.version) if args.version else registry.champion(name)
    if model is None:
        print("no champion: promote a model or pass --version")
        return 1
    ops = OperationalStore(settings.operational_db_url)
    try:
        series = load_platform_series(ops, settings.data_dir)
    finally:
        ops.close()
    report = drift_report(AlertEngine.from_state(model.state), series, recent_days=args.recent_days)
    print(json.dumps({"model_version": model.version, **report}, indent=2))
    return 0


def _compare(args: argparse.Namespace, registry: Any, tracker: Any, name: str) -> int:
    from datasentinel.evaluation.challenger import compare_models  # noqa: PLC0415

    champion = registry.get(name, args.champion)
    challenger = registry.get(name, args.challenger)
    params = {"champion": champion.version, "challenger": challenger.version}
    data = {"data_dir": args.data_dir, "truth": args.truth}
    with tracker.run(
        "champion-challenger", f"v{champion.version}-vs-v{challenger.version}", params, data
    ) as tracked:
        result = compare_models(Path(args.data_dir), Path(args.truth), champion.state, challenger.state)
        tracked.log_metrics(
            recommend_promotion=result["recommend_promotion"], recall_difference=result["recall_difference"]
        )
    result["run_id"] = tracked.run_id
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("run_id", "recommend_promotion", "reasons")}, indent=2))
    return 0
