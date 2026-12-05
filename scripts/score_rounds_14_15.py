"""Score the round 14/15 trials and frozen configurations on completed campaigns."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from select_trial26 import COMBOS, FLAGS

from datasentinel.core.clock import SimulatedClock
from datasentinel.core.config import Profile, Settings
from datasentinel.detection import engine
from datasentinel.detection.calendar import load_platform_series
from datasentinel.evaluation.recovery_attribution import RecoveryAttribution, attribute_plan
from datasentinel.evaluation.recovery_eval import _source_rows, outcome
from datasentinel.evaluation.run import overlapping
from datasentinel.evaluation.scoring import DetectionReport, score
from datasentinel.incidents import PRIMARY_GROUPING, DetectedIncident, build_incidents
from datasentinel.lineage import LineageGraph
from datasentinel.lineage.graph import observed_lineage
from datasentinel.pipelines.dag import CONSUMERS, build_enterprise_dag
from datasentinel.rca import rank_root_causes, ranking
from datasentinel.recovery import planner
from datasentinel.recovery.plan import RecoveryPlan
from datasentinel.simulation.ground_truth import GroundTruthStore
from datasentinel.storage import OperationalStore
from datasentinel.stores import open_event_log, open_lakehouse


@dataclass(frozen=True)
class Configuration:
    relocate: bool = False
    planner_flags: str = ""
    same_hour: bool = False
    waiting: bool = False


def campaign_paths(var: Path, campaign: str) -> tuple[Settings, Path]:
    settings = Settings(
        data_dir=var / f"campaign-{campaign}",
        profile=Profile.DEVELOPMENT,
        kafka_bootstrap=None,
        operational_db=None,
        catalog_db=None,
        warehouse=None,
    )
    truth_path = var / "truth" / f"{campaign}.db"
    databases = ("ops/ops.db", "eventlog/log.db", "catalog/catalog.db")
    for path in (*(settings.data_dir / db for db in databases), truth_path):
        if not path.is_file():
            raise FileNotFoundError(path)
    return settings, truth_path


def score_recovery(
    report: DetectionReport,
    incidents: Sequence[DetectedIncident],
    lineage: LineageGraph,
    plan_for: Callable[[DetectedIncident, list[ranking.Hypothesis]], RecoveryPlan],
    grace: timedelta,
    include_attribution: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    faults = [result.fault for result in report.outcomes]
    shared = overlapping(faults)
    incident_of = {alert.alert_id: incident for incident in incidents for alert in incident.alerts}
    rows = []
    by_plan: dict[str, RecoveryAttribution] = {}
    for result in report.outcomes:
        fault = result.fault
        rank, composite, strict, operations = None, "missed", "missed", []
        attributed = "missed"
        incident = incident_of.get(result.first_alert.alert_id) if result.first_alert else None
        if incident is not None:
            hypotheses = rank_root_causes(incident, lineage, "evidence")
            nodes = [item.node for item in hypotheses]
            rank = nodes.index(fault.root_cause) + 1 if fault.root_cause in nodes else None
            plan = plan_for(incident, hypotheses)
            composite = outcome(plan, fault.valid_recoveries)
            strict = outcome(plan, fault.valid_recoveries, composite=False)
            operations = [step.op for step in plan.steps]
            if include_attribution:
                if plan.plan_id not in by_plan:
                    by_plan[plan.plan_id] = attribute_plan(plan, incident, faults, lineage, grace)
                attributed = by_plan[plan.plan_id].outcomes[fault.fault_id]
        rows.append(
            {
                "fault": fault.fault_id,
                "kind": fault.kind,
                "detected": result.detected,
                "rank": rank,
                "overlapping": fault.fault_id in shared,
                "composite": composite,
                "strict": strict,
                "operations": operations,
                "always_escalate": "escalate" in fault.valid_recoveries,
            }
            | ({"outcome_attributed": attributed} if include_attribution else {})
        )
    attribution = {}
    if include_attribution:
        attribution = {
            "outcomes_attributed": dict(Counter(row["outcome_attributed"] for row in rows)),
            "unwarranted_plan_targets": sum(len(item.unwarranted_targets) for item in by_plan.values()),
        }
    return rows, attribution


def evaluate(
    var: Path,
    campaign: str,
    configs: list[Configuration],
    *,
    calibration_days: int = 21,
    include_attribution: bool = False,
    suppress_explained_wait_incidents: bool = False,
) -> list[dict[str, Any]]:
    settings, truth_path = campaign_paths(var, campaign)
    with ExitStack() as stack:
        store = OperationalStore(settings.operational_db_url)
        stack.callback(store.close)
        truth = GroundTruthStore(truth_path)
        stack.callback(truth.close)
        lakehouse = open_lakehouse(settings)
        stack.callback(lakehouse.close)
        event_log = open_event_log(settings)
        stack.callback(event_log.close)

        series = load_platform_series(store, settings.data_dir)
        if not series:
            raise ValueError(f"no metrics in {settings.data_dir}")
        index = series[0].index
        start = index[0].to_pydatetime() + timedelta(days=calibration_days)
        end = index[-1].to_pydatetime() + timedelta(hours=1)
        grace = timedelta(hours=12)
        lineage = observed_lineage(store.runs(), CONSUMERS)
        faults = [fault for fault in truth.faults() if start <= fault.start < end]
        if not faults:
            raise ValueError(f"no faults in the scoring window for {campaign}")
        dag = build_enterprise_dag(event_log, lakehouse, store, SimulatedClock(end)).dag
        rows_for_source = _source_rows(series, lineage)

        def plan_for(incident: DetectedIncident, hypotheses: list[ranking.Hypothesis]) -> RecoveryPlan:
            return planner.plan_recovery(
                incident, hypotheses, lineage, lakehouse, dag, incident.end, rows_for_source
            )

        detector = engine.AlertEngine(
            engine.PRIMARY_DETECTORS,
            calibration_end=start,
            incidents_per_day=engine.PRIMARY_INCIDENTS_PER_DAY,
            threshold_multiplier=engine.PRIMARY_THRESHOLD_MULTIPLIER,
            batch_weighting=engine.PRIMARY_BATCH_WEIGHTING,
            inhibitions=engine.primary_inhibitions(),
            volume_detectors=engine.PRIMARY_VOLUME_DETECTORS,
            volume_own_thresholds=engine.PRIMARY_VOLUME_OWN_THRESHOLDS,
        )
        scored = detector.score(series)
        detector.fit(scored)
        grouped = {}
        for same_hour in dict.fromkeys(config.same_hour for config in configs):
            with patch.object(engine, "SAME_HOUR_GATE", same_hour):
                grouped[same_hour] = build_incidents(
                    detector.alerts(scored),
                    lineage,
                    PRIMARY_GROUPING,
                    suppress_explained_wait_incidents=suppress_explained_wait_incidents,
                )

        results = []
        for config in configs:
            alerts, incidents = grouped[config.same_hour]
            report = score(
                alerts,
                incidents,
                faults,
                lineage,
                series=len(series),
                eval_start=start,
                eval_end=end,
                grace=grace,
                methods=(),
            )
            flags = {flag: key in config.planner_flags for key, flag in FLAGS.items()}
            rank_flags = {
                "RELOCATE_INPUT_SYMPTOMS": config.relocate,
                "WAITING_IS_NOT_LATENCY": config.waiting,
            }
            with (
                patch.multiple(planner, **flags),
                patch.multiple(ranking, **rank_flags),
            ):
                rows, attribution = score_recovery(
                    report, incidents, lineage, plan_for, grace, include_attribution
                )
            results.append(
                {
                    "flags": flags | rank_flags | {"SAME_HOUR_GATE": config.same_hour},
                    "faults": report.faults,
                    "detected": report.detected_faults,
                    "alerts": report.alerts,
                    "tp": report.true_positive_alerts,
                    "incidents": report.incidents,
                    "false_incidents": report.incidents - report.true_incidents,
                    "eval_days": report.eval_days,
                    "top1": sum(row["rank"] == 1 for row in rows),
                    "top3": sum(row["rank"] is not None and row["rank"] <= 3 for row in rows),
                    "composite": dict(Counter(row["composite"] for row in rows)),
                    "strict": dict(Counter(row["strict"] for row in rows)),
                    "rows": rows,
                }
                | attribution
            )
    return results


def compare_rows(results: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    indexed = {key: {row["fault"]: row for row in val["rows"]} for key, val in results.items()}
    return [
        row
        | {key: values[fault]["composite"] for key, values in indexed.items()}
        | {f"{key}_strict": values[fault]["strict"] for key, values in indexed.items()}
        for fault, row in indexed["base"].items()
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("tune14", "heldout14", "tune15", "heldout15"))
    parser.add_argument("campaign", nargs="+")
    parser.add_argument("--var", type=Path, default=Path("var"))
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    def write(name: str, payload: Any) -> None:
        (args.out / f"{name}.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    r13 = Configuration()
    r14 = Configuration(
        ranking.RELOCATE_INPUT_SYMPTOMS, "".join(key for key, flag in FLAGS.items() if getattr(planner, flag))
    )
    r15 = replace(r14, same_hour=engine.SAME_HOUR_GATE, waiting=ranking.WAITING_IS_NOT_LATENCY)
    for campaign in args.campaign:
        if args.phase == "tune14":
            configs = {key: replace(r13, planner_flags="" if key == "base" else key) for key in COMBOS}
            configs["new"] = replace(r13, relocate=True)
        elif args.phase == "tune15":
            configs = {
                "base": r14,
                "gate": replace(r14, same_hour=True),
                "new": replace(r14, waiting=True),
                "joint": replace(r14, same_hour=True, waiting=True),
            }
        else:
            base, frozen = (r13, r14) if args.phase == "heldout14" else (r14, r15)
            configs = {"base": base, "frozen": frozen}

        results = dict(zip(configs, evaluate(args.var, campaign, list(configs.values())), strict=True))
        write(f"{args.phase}-{campaign}", results)
        if args.phase in ("tune14", "tune15"):
            base, new = results["base"], results["new"]
            trial = 25 if args.phase == "tune14" else 28
            write(
                f"rca-{campaign}-trial{trial}",
                [
                    {"fault": a["fault"], "detected": a["detected"], "base": a["rank"], "new": b["rank"]}
                    for a, b in zip(base["rows"], new["rows"], strict=True)
                ],
            )
            write(f"recovery-{campaign}-trial{trial}", compare_rows({"base": base, "new": new}))
        if args.phase == "tune14":
            write(f"recovery-{campaign}-trial26", compare_rows({key: results[key] for key in COMBOS}))
        if args.phase == "tune15":
            write(f"detect-{campaign}-trial27", {"base": results["base"], "new": results["gate"]})
        print(f"Scored {campaign} ({args.phase})", flush=True)


if __name__ == "__main__":
    main()
