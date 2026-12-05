"""``datasentinel`` command-line entry point."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from datasentinel import __version__
from datasentinel.cli import models
from datasentinel.core.config import Settings


def _settings(args: argparse.Namespace) -> Settings:
    return Settings(data_dir=Path(args.data_dir)) if getattr(args, "data_dir", None) else Settings()


def _info(settings: Settings) -> int:
    print(
        json.dumps(
            {
                "version": __version__,
                "profile": settings.profile.value,
                "data_dir": str(settings.data_dir),
                "event_log": str(settings.event_log_path),
                "catalog": settings.catalog_uri,
                "warehouse": str(settings.warehouse_path),
                "operational_db": settings.operational_db_url,
            },
            indent=2,
        )
    )
    return 0


def _simulate(args: argparse.Namespace, settings: Settings) -> int:
    from datasentinel.contracts import RunStatus  # noqa: PLC0415 - keep `info` import-light
    from datasentinel.simulation.enterprise import EnterpriseConfig  # noqa: PLC0415
    from datasentinel.simulation.runner import Simulation  # noqa: PLC0415

    if settings.event_log_path.exists() and not args.resume_ok:
        print(f"{settings.data_dir} already holds a simulation; choose an empty --data-dir", file=sys.stderr)
        return 2
    config = EnterpriseConfig(
        seed=args.seed,
        start=datetime.fromisoformat(args.start).replace(tzinfo=UTC),
        base_orders_per_hour=args.orders_per_hour,
    )
    sim = Simulation(settings, config)
    started = time.perf_counter()
    try:
        for day in range(args.days):
            day_start = time.perf_counter()
            results = sim.run(24)
            failed = sum(1 for r in results if not r.succeeded)
            print(
                json.dumps(
                    {
                        "day": day + 1,
                        "sim_time": sim.now.isoformat(),
                        "hours_with_failures": failed,
                        "wall_s": round(time.perf_counter() - day_start, 1),
                    }
                ),
                flush=True,
            )
        runs = sim.store.runs()
        rule_failures = Counter(
            p.metric.removeprefix("rule_failed.")
            for p in sim.store.metrics()
            if p.metric.startswith("rule_failed.") and p.value > 0
        )
        summary = {
            "seed": args.seed,
            "days": args.days,
            "wall_s": round(time.perf_counter() - started, 1),
            "task_attempts": len(runs),
            "failed_attempts": sum(1 for r in runs if r.status is RunStatus.FAILED),
            "rule_failures_by_rule": dict(rule_failures),
            "rows": {
                t: sim.lakehouse.read(t).num_rows
                for t in (
                    "silver.orders",
                    "silver.payments",
                    "silver.inventory",
                    "silver.shipments",
                    "silver.orders_quarantine",
                    "gold.daily_revenue",
                )
            },
            "published": sim.enterprise.published,
        }
        print(json.dumps(summary, indent=2))
    finally:
        sim.close()
    return 0


def _campaign(args: argparse.Namespace, settings: Settings) -> int:
    from datasentinel.simulation.campaign import CampaignSpec, run_campaign  # noqa: PLC0415
    from datasentinel.simulation.enterprise import EnterpriseConfig  # noqa: PLC0415
    from datasentinel.simulation.stress import SCENARIOS  # noqa: PLC0415

    if settings.event_log_path.exists():
        print(f"{settings.data_dir} already holds a simulation; choose an empty --data-dir", file=sys.stderr)
        return 2
    if args.scenario not in SCENARIOS:
        print(f"unknown scenario {args.scenario!r}; one of {', '.join(SCENARIOS)}", file=sys.stderr)
        return 2
    scenario = SCENARIOS[args.scenario]
    spec = CampaignSpec(
        name=args.name,
        seed=args.seed,
        incidents=args.incidents,
        combined_rate=args.combined_rate if scenario.combined_rate is None else scenario.combined_rate,
        warmup_days=args.warmup_days if scenario.calibration_days is None else scenario.calibration_days,
        kinds=tuple(args.kinds.split(",")) if args.kinds else None,
        duration_hours=scenario.duration_hours or CampaignSpec.duration_hours,
        gap_hours=scenario.gap_hours or CampaignSpec.gap_hours,
        online_recovery=args.online_recovery,
    )
    config = scenario.enterprise_config(
        EnterpriseConfig(
            seed=args.seed,
            start=datetime.fromisoformat(args.start).replace(tzinfo=UTC),
            base_orders_per_hour=args.orders_per_hour,
        )
    )
    started = time.perf_counter()

    def progress(day: int, sim: object) -> None:
        print(
            json.dumps(
                {
                    "day": day,
                    "sim_time": getattr(sim, "now").isoformat(),  # noqa: B009
                    "wall_s": round(time.perf_counter() - started, 1),
                }
            ),
            flush=True,
        )

    plan = run_campaign(
        spec, settings, Path(args.truth), config, on_day=progress, declare_peaks=scenario.declare_peaks
    )
    if config.peaks and scenario.declare_peaks:
        # The business schedules its sales in advance and tells the platform (operator input).
        from datasentinel.detection.calendar import (  # noqa: PLC0415
            CALENDAR_FILE,
            PlannedEvent,
            save_calendar,
        )

        events = [PlannedEvent(p.start, p.end, p.multiplier, "planned sale") for p in config.peaks]
        save_calendar(settings.data_dir / CALENDAR_FILE, events)
    print(
        json.dumps(
            {
                "campaign": plan.name,
                "faults": len(plan.faults),
                "combined": len(plan.combined_ids),
                "wall_s": round(time.perf_counter() - started, 1),
            }
        )
    )
    return 0


def _cdc(settings: Settings) -> int:
    from datasentinel.ingestion.connect import ConnectError, register_from_settings  # noqa: PLC0415

    try:
        register_from_settings(settings)
    except ConnectError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Debezium connector {settings.cdc_connector_name} is running")
    return 0


def _evaluate(args: argparse.Namespace) -> int:
    from datasentinel.evaluation.run import evaluate_campaign  # noqa: PLC0415

    result = evaluate_campaign(Path(args.data_dir), Path(args.truth), calibration_days=args.calibration_days)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    _track_evaluation(Path(args.tracking), args, result)
    columns = ("recall", "alertP", "incP", "FA/s/d", "lat_h", "ev@1", "ev@3")
    print(f"{'config':22} " + " ".join(f"{c:>7}" for c in columns))
    for r in result["results"]:
        ev = r["rca"]["evidence"]
        values = (
            r["recall"],
            r["alert_precision"],
            r["incident_precision"],
            r["false_alerts_per_series_day"],
            r["median_latency_hours"],
            ev["top1"],
            ev["top3"],
        )
        print(f"{r['config']:22} " + " ".join(f"{v:7.3f}" for v in values))
    return 0


def _track_evaluation(path: Path, args: argparse.Namespace, result: dict[str, object]) -> None:
    """Record every scored configuration as an experiment run (the complete trial count)."""
    from datasentinel.mlops import MLOpsStore, Tracker  # noqa: PLC0415

    store = MLOpsStore(path)
    try:
        tracker = Tracker(store)
        data = {k: result[k] for k in ("data_dir", "series", "calibration_end", "eval_end", "faults_in_eval")}
        data["truth"] = args.truth
        for entry in result["results"]:  # type: ignore[attr-defined]
            params = {k: entry[k] for k in ("detectors", "min_votes", "per_series_thresholds")}
            params["incidents_per_day_budget"] = entry.get("incidents_per_day_budget")
            with tracker.run("detection-evaluation", entry["config"], params, data) as run:
                run.log_metrics(**{k: v for k, v in entry.items() if k not in params and k != "config"})
    finally:
        store.close()


def _evaluate_agents(args: argparse.Namespace) -> int:
    from datasentinel.agents.llm import OpenAICompatibleClient  # noqa: PLC0415
    from datasentinel.evaluation.agents_eval import evaluate_agents  # noqa: PLC0415

    client = OpenAICompatibleClient(base_url=args.base_url, model=args.model)
    result = evaluate_agents(
        Path(args.data_dir),
        Path(args.truth),
        client,
        limit=args.limit,
        calibration_days=args.calibration_days,
        threshold_multiplier=_multiplier(args),
    )
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(json.dumps(result["summary"], indent=2))
    return 0


def _multiplier(args: argparse.Namespace) -> float:
    """The threshold multiplier given on the command line, else the frozen primary's."""
    from datasentinel.detection import PRIMARY_THRESHOLD_MULTIPLIER  # noqa: PLC0415

    value = getattr(args, "threshold_multiplier", None)
    return PRIMARY_THRESHOLD_MULTIPLIER if value is None else float(value)


def _evaluate_recovery(args: argparse.Namespace) -> int:
    from datasentinel.evaluation.recovery_eval import evaluate_recovery_decisions  # noqa: PLC0415

    client = None
    if args.planner == "llm":
        from datasentinel.agents.llm import OpenAICompatibleClient  # noqa: PLC0415

        client = OpenAICompatibleClient(base_url=args.base_url, model=args.model)
    result = evaluate_recovery_decisions(
        Path(args.data_dir),
        Path(args.truth),
        calibration_days=args.calibration_days,
        planner=args.planner,
        client=client,
        threshold_multiplier=_multiplier(args),
    )
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=2, default=str))
    return 0


def _evaluate_research(args: argparse.Namespace) -> int:
    from datasentinel.evaluation.research_eval import CampaignRef, evaluate_research  # noqa: PLC0415

    train = [CampaignRef(Path(d), Path(t), int(n)) for d, t, n in args.train]
    test = CampaignRef(Path(args.test[0]), Path(args.test[1]), int(args.test[2]))
    result = evaluate_research(train, test)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    summary = {
        "learned_rca": {k: result["learned_rca"][k] for k in ("top1", "top3", "test_incidents")},
        "failure_prediction": result["failure_prediction"]["test"],
        "causal_discovery": {
            c: {m: {k: v[k] for k in ("precision", "recall", "found")} for m, v in r["methods"].items()}
            for c, r in result["causal_discovery"].items()
        },
    }
    print(json.dumps(summary, indent=2))
    return 0


def _serve(args: argparse.Namespace, settings: Settings) -> int:
    import uvicorn  # noqa: PLC0415

    from datasentinel.api.app import create_app  # noqa: PLC0415

    dist = (
        Path(args.dashboard) if args.dashboard else Path(__file__).resolve().parents[3] / "dashboard" / "dist"
    )
    app = create_app(settings, dashboard_dir=dist)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def _health(settings: Settings) -> int:
    from datasentinel.observability import assess_health  # noqa: PLC0415
    from datasentinel.storage import OperationalStore  # noqa: PLC0415

    store = OperationalStore(settings.operational_db_url)
    try:
        points = store.metrics()
        if not points:
            print("no metrics recorded yet", file=sys.stderr)
            return 1
        at = points[-1].ts
        for node in assess_health(store, at):
            score = "n/a" if node.score is None else f"{node.score:.2f}"
            print(f"{node.status.value:7} {score:>5}  {node.entity}")
            for s in node.signals:
                measured = "-" if s.measured is None else f"{s.measured:g}"
                print(
                    f"          {s.status.value:7} {s.label}: {measured} {s.unit} "
                    f"(warn>{s.warn:g}, fail>{s.fail:g})"
                )
    finally:
        store.close()
    return 0


def _add_scoring_parsers(sub: Any) -> None:
    for name, help_text in (
        ("evaluate", "score detectors and RCA on a finished campaign"),
        ("evaluate-recovery", "score recovery planner decisions on a campaign"),
        ("evaluate-agents", "compare LLM diagnosis with graph RCA on a campaign"),
    ):
        scoring = sub.add_parser(name, help=help_text)
        scoring.add_argument("--data-dir", required=True)
        scoring.add_argument("--truth", required=True)
        scoring.add_argument("--out", required=True)
        if name in ("evaluate-agents", "evaluate-recovery"):
            scoring.add_argument("--base-url", default="http://127.0.0.1:1235/v1")
            scoring.add_argument("--model", default="gemma-4-12b-it-qat")
        if name == "evaluate-agents":
            scoring.add_argument("--limit", type=int)
        if name == "evaluate-recovery":
            scoring.add_argument("--planner", choices=("rule", "llm"), default="rule")
        if name in ("evaluate-agents", "evaluate-recovery"):
            scoring.add_argument(
                "--threshold-multiplier",
                type=float,
                help="fixed platform-wide threshold multiplier (default: the frozen primary's)",
            )
        scoring.add_argument("--calibration-days", type=int, default=14)
        if name == "evaluate":
            scoring.add_argument(
                "--tracking", default="var/mlops/experiments.db", help="experiment-tracking database"
            )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="datasentinel", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    info = sub.add_parser("info", help="show the active profile and storage locations")
    info.add_argument("--data-dir")
    sub.add_parser("cdc", help="register and start the Debezium PostgreSQL connector")
    simulate = sub.add_parser("simulate", help="run the synthetic enterprise fault-free")
    simulate.add_argument("--data-dir", required=True)
    simulate.add_argument("--days", type=int, default=7)
    simulate.add_argument("--seed", type=int, default=42)
    simulate.add_argument("--start", default="2026-01-05T00:00:00")
    simulate.add_argument("--orders-per-hour", type=float, default=120.0)
    simulate.add_argument("--resume-ok", action="store_true", help=argparse.SUPPRESS)
    campaign = sub.add_parser("campaign", help="run the enterprise with a planned fault campaign")
    campaign.add_argument("--name", required=True)
    campaign.add_argument("--data-dir", required=True)
    campaign.add_argument("--truth", required=True, help="ground-truth SQLite path, outside --data-dir")
    campaign.add_argument("--seed", type=int, required=True)
    campaign.add_argument("--incidents", type=int, default=26)
    campaign.add_argument("--combined-rate", type=float, default=0.0)
    campaign.add_argument(
        "--kinds", help="comma-separated fault kinds (default: all except held-out-only kinds)"
    )
    campaign.add_argument(
        "--warmup-days", type=int, default=14, help="fault-free days before the first fault"
    )
    campaign.add_argument("--start", default="2026-01-05T00:00:00")
    campaign.add_argument("--orders-per-hour", type=float, default=120.0)
    campaign.add_argument(
        "--online-recovery", action="store_true", help="record a recovery proposal when an incident opens"
    )
    campaign.add_argument(
        "--scenario",
        default="baseline",
        help="operating conditions from datasentinel.simulation.stress (baseline, low_traffic, "
        "sales_peaks, ...); overrides the options it sets",
    )
    _add_scoring_parsers(sub)
    research = sub.add_parser(
        "evaluate-research", help="phase 12: learned RCA, failure prediction, causal lineage"
    )
    research.add_argument(
        "--train", nargs=3, action="append", required=True, metavar=("DATA_DIR", "TRUTH", "CALIBRATION_DAYS")
    )
    research.add_argument("--test", nargs=3, required=True, metavar=("DATA_DIR", "TRUTH", "CALIBRATION_DAYS"))
    research.add_argument("--out", required=True)
    serve = sub.add_parser("serve", help="run the control-plane API and dashboard")
    serve.add_argument("--data-dir")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--dashboard", help="built dashboard directory (default: dashboard/dist)")
    health = sub.add_parser("health", help="show the latest health of every monitored node")
    health.add_argument("--data-dir")
    models.add_parser(sub)
    args = parser.parse_args(argv)
    if args.command == "model":
        return models.run(args)

    settings = _settings(args)
    with_settings = {"info": _info, "health": _health, "cdc": _cdc}
    if args.command in with_settings:
        return with_settings[args.command](settings)
    with_args_and_settings = {"simulate": _simulate, "campaign": _campaign, "serve": _serve}
    if args.command in with_args_and_settings:
        return with_args_and_settings[args.command](args, settings)
    scoring_commands = {
        "evaluate": _evaluate,
        "evaluate-recovery": _evaluate_recovery,
        "evaluate-agents": _evaluate_agents,
        "evaluate-research": _evaluate_research,
    }
    if args.command in scoring_commands:
        return scoring_commands[args.command](args)
    parser.error(f"unknown command {args.command}")  # pragma: no cover - argparse exits first
    return 2  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
