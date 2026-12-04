"""Score the recovery planner's decisions on a finished campaign against the hidden ground truth.

For every fault that the frozen detector caught, the incident holding its first matching alert is
ranked with the evidence RCA method and handed to the deterministic planner, exactly as the control
plane would. The plan is then assessed by the policy engine. Nothing is executed: the campaign's
tables are only read, so this measures whether the *decision* was right (an action the fault's
recorded valid recoveries allow), not whether executing it restored the data. Execution is covered
by the closed-loop integration tests.

Because scoring happens after the campaign, a rollback needs a snapshot that has survived snapshot
expiry; plans that escalate for that reason are counted separately as ``retention_limited``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from datasentinel.agents.evidence import build_bundle
from datasentinel.agents.llm import Budget, LLMClient
from datasentinel.agents.recovery_planner import choose_recovery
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
from datasentinel.evaluation.scoring import bootstrap_ci, matches
from datasentinel.incidents import PRIMARY_GROUPING, build_incidents
from datasentinel.lakehouse import Lakehouse
from datasentinel.lineage.graph import observed_lineage
from datasentinel.pipelines.dag import CONSUMERS, build_enterprise_dag
from datasentinel.rca import rank_root_causes
from datasentinel.recovery import planner as rule_planner
from datasentinel.recovery.plan import RecoveryPlan
from datasentinel.recovery.planner import candidate_plans, plan_recovery
from datasentinel.recovery.policy import DEFAULT_POLICY, PolicyEngine
from datasentinel.simulation.ground_truth import GroundTruthStore
from datasentinel.storage import OperationalStore
from datasentinel.stores import open_event_log, open_lakehouse

MUTATING = {"rollback_table", "rerun_downstream", "retry_task", "quarantine_partition", "pause_pipeline"}


def plan_actions(plan: RecoveryPlan, *, composite: bool = True) -> set[str]:
    """The ground-truth recovery labels a plan corresponds to.

    A plan can repair one cause and escalate the rest of its incident (trial 21). With
    ``composite``, its escalate step counts as an escalation too; without it (the scoring used
    through round 9), a plan is labelled by its most invasive step only.
    """
    ops = {step.op for step in plan.steps}
    escalates = {"escalate"} if composite and "escalate" in ops else set()
    if "rollback_table" in ops:
        return {"rollback_table"} | escalates
    if "rerun_tasks" in ops:
        # A rerun of the failed task and its dependants is both a retry and a downstream rerun.
        return {"retry_task", "rerun_downstream"} | escalates
    if "escalate" in ops:
        return {"escalate"}
    return {"none"}


def _plan_for(
    incident: Any,
    hypotheses: Any,
    lineage: Any,
    lakehouse: Lakehouse,
    dag: Any,
    store: OperationalStore,
    planner: str,
    client: LLMClient | None,
    source_rows: Any = None,
) -> tuple[RecoveryPlan, dict[str, Any]]:
    if planner != "llm" or client is None:
        return plan_recovery(incident, hypotheses, lineage, lakehouse, dag, incident.end, source_rows), {}
    options = candidate_plans(incident, hypotheses, lineage, lakehouse, dag, incident.end, "llm-planner")
    choice = choose_recovery(build_bundle(incident, lineage, store), options, client, Budget())
    return choice.plan, {
        "options": sorted(options),
        "choice": choice.option,
        "valid": choice.valid,
        "problems": choice.problems,
        "error": choice.error,
        "reasoning": choice.reasoning[:400],
        "seconds": round(choice.seconds, 2),
    }


def outcome(plan: RecoveryPlan, valid: Any, *, composite: bool = True) -> str:
    """``correct`` if the plan's action is a valid recovery; a wrong change is ``unwarranted_change``."""
    actions = plan_actions(plan, composite=composite)
    if actions & set(valid):
        return "correct"
    return "unwarranted_change" if actions & MUTATING else "wrong"


def _source_rows(series: Any, lineage: Any) -> Any:
    """Records read from each source: the bronze table its ingest task writes, by topic."""
    polled = {s.entity: pd.Series(s.values, index=s.index) for s in series if s.metric == "records_polled"}

    def rows(topic: str) -> pd.Series | None:
        return next((polled[e] for e in sorted(lineage.downstream(topic)) if e in polled), None)

    return rows


def evaluate_recovery_decisions(
    data_dir: Path,
    truth_path: Path,
    *,
    detectors: tuple[str, ...] = PRIMARY_DETECTORS,
    incidents_per_day: float | None = PRIMARY_INCIDENTS_PER_DAY,
    threshold_multiplier: float = PRIMARY_THRESHOLD_MULTIPLIER,
    calibration_days: int = 14,
    grace: timedelta = timedelta(hours=12),
    planner: str = "rule",
    client: LLMClient | None = None,
) -> dict[str, Any]:
    """``planner`` is ``rule`` (deterministic) or ``llm`` (the model picks from the verified menu)."""
    if planner not in ("rule", "llm"):
        raise ValueError(f"unknown planner {planner}")
    if planner == "llm" and client is None:
        raise ValueError("the llm planner needs a client")
    settings = Settings(data_dir=data_dir)
    store = OperationalStore(settings.operational_db_url)
    truth = GroundTruthStore(truth_path)
    lakehouse = open_lakehouse(settings)
    event_log = open_event_log(settings)
    try:
        series = load_platform_series(store, settings.data_dir)
        index = series[0].index
        calibration_end = index[0].to_pydatetime() + timedelta(days=calibration_days)
        eval_end = index[-1].to_pydatetime() + timedelta(hours=1)
        engine = AlertEngine(
            detectors,
            calibration_end=calibration_end,
            incidents_per_day=incidents_per_day,
            threshold_multiplier=threshold_multiplier,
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
        # The DAG is only consulted for task outputs and the schedule; topics already exist.
        dag = build_enterprise_dag(event_log, lakehouse, store, SimulatedClock(eval_end)).dag
        policy = PolicyEngine(DEFAULT_POLICY)
        source_rows = _source_rows(series, lineage)
        faults = [f for f in truth.faults() if calibration_end <= f.start < eval_end]

        rows = []
        for fault in faults:
            row: dict[str, Any] = {
                "fault": fault.fault_id,
                "kind": fault.kind,
                "root_cause": fault.root_cause,
                "valid": list(fault.valid_recoveries),
            }
            hits = sorted((a for a in alerts if matches(a, fault, grace)), key=lambda a: a.ts)
            incident = incident_of.get(hits[0].alert_id) if hits else None
            if incident is None:
                rows.append({**row, "outcome": "missed", "outcome_attributed": "missed"})
                continue
            hypotheses = rank_root_causes(incident, lineage, "evidence")
            plan, llm = _plan_for(
                incident, hypotheses, lineage, lakehouse, dag, store, planner, client, source_rows
            )
            wait_h = rule_planner.recheck_wait(incident, hypotheses, lineage) if planner == "rule" else 0.0
            decision = policy.assess(plan)
            attribution = attribute_plan(plan, incident, faults, lineage, grace)
            rows.append(
                {
                    **row,
                    "outcome": outcome(plan, fault.valid_recoveries),
                    # The same plan scored by its most invasive step only (the scoring through round 9).
                    "outcome_strict": outcome(plan, fault.valid_recoveries, composite=False),
                    "outcome_attributed": attribution.outcomes[fault.fault_id],
                    "unwarranted_targets": attribution.unwarranted_targets,
                    "plan_id": plan.plan_id,
                    "top_hypothesis": hypotheses[0].node if hypotheses else None,
                    "plan_ops": [s.op for s in plan.steps],
                    "rationale": plan.rationale,
                    # Snapshot expiry keeps ~100 commits per table; scored offline at campaign end,
                    # an old incident's recovery point may already be gone (a safe escalation).
                    "retention_limited": plan.rationale.startswith("no snapshot of"),
                    "policy_level": int(decision.level),
                    "policy_errors": decision.errors,
                    "decision_wait_hours": round(wait_h, 1),
                    **({"llm": llm} if llm else {}),
                }
            )
        outcomes = [r["outcome"] for r in rows]
        detected = [r for r in rows if r["outcome"] != "missed"]
        correct_flags = [r["outcome"] == "correct" for r in rows]
        per_kind: dict[str, Counter[str]] = {}
        for r in rows:
            per_kind.setdefault(r["kind"], Counter())[r["outcome"]] += 1
        return {
            "data_dir": str(data_dir),
            "detectors": list(detectors),
            "threshold_multiplier": threshold_multiplier,
            "batch_weighting": PRIMARY_BATCH_WEIGHTING,
            "volume_detectors": list(PRIMARY_VOLUME_DETECTORS),
            "volume_own_thresholds": PRIMARY_VOLUME_OWN_THRESHOLDS,
            "grouping": asdict(PRIMARY_GROUPING),
            "inhibit_symptoms": bool(primary_inhibitions()),
            "planner": planner,
            "faults": len(rows),
            "outcomes": dict(Counter(outcomes)),
            "correct_rate_all_faults": sum(correct_flags) / len(rows) if rows else 0.0,
            "correct_rate_all_faults_ci95": bootstrap_ci(correct_flags),
            "correct_rate_detected": (
                sum(r["outcome"] == "correct" for r in detected) / len(detected) if detected else 0.0
            ),
            "retention_limited": sum(1 for r in detected if r.get("retention_limited")),
            "retention_limited_and_wrong": sum(
                1 for r in detected if r.get("retention_limited") and r["outcome"] != "correct"
            ),
            "unwarranted_changes": outcomes.count("unwarranted_change"),
            # Scored without credit for a repair plan's escalate step (as through round 9).
            "outcomes_strict": dict(Counter(r.get("outcome_strict", r["outcome"]) for r in rows)),
            "outcomes_attributed": dict(Counter(r["outcome_attributed"] for r in rows)),
            "unwarranted_plan_targets": len(
                {(r["plan_id"], op, target) for r in detected for op, target in r["unwarranted_targets"]}
            ),
            # Repair plans that also escalate alerts outside the repaired task's lineage.
            "split_plans": sum(1 for r in detected if "escalate" in r["plan_ops"] and len(r["plan_ops"]) > 1),
            # Decisions held back to re-check a source shortfall, and how long they waited.
            "rechecked_decisions": sum(1 for r in detected if r.get("decision_wait_hours")),
            "recheck_wait_hours": [w for r in detected if (w := r.get("decision_wait_hours"))],
            "prohibited_plans": sum(1 for r in detected if r["policy_level"] == 4),
            # Trivial policies over the same faults (a detected-or-not distinction does not apply).
            "baselines": {
                name: sum(1 for r in rows if label in r["valid"]) / len(rows) if rows else 0.0
                for name, label in (("always_escalate", "escalate"), ("always_none", "none"))
            },
            "per_kind": {k: dict(v) for k, v in sorted(per_kind.items())},
            "rows": rows,
        }
    finally:
        event_log.close()
        lakehouse.close()
        store.close()
        truth.close()
