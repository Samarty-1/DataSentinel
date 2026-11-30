"""Recovery: closed loop on a corrupted table, unsafe-plan rejection, rollback on failed verification."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from datasentinel.contracts import Alert, Severity
from datasentinel.core.config import Settings
from datasentinel.incidents import DetectedIncident
from datasentinel.pipelines.dag import enterprise_dag
from datasentinel.quality import QualityChecks, QualityRules
from datasentinel.rca import Hypothesis
from datasentinel.recovery.executor import EMERGENCY_STOP
from datasentinel.recovery.operations import RecoveryContext
from datasentinel.recovery.plan import Check, Level, PlanStatus, PlanStep, RecoveryPlan
from datasentinel.recovery.planner import candidate_plans, last_good_snapshot, plan_recovery
from datasentinel.recovery.service import RecoveryService
from datasentinel.simulation.chaos import BadTransformation, ChaosEngine
from datasentinel.simulation.enterprise import EnterpriseConfig
from datasentinel.simulation.runner import Simulation
from tests.conftest import T0

FAULT = (T0 + timedelta(hours=5), T0 + timedelta(hours=8))
RULES = Path(__file__).resolve().parents[2] / "src" / "datasentinel" / "pipelines" / "rules.yaml"


def simulation(tmp: Path, *, faulty: bool, seed: int = 21) -> Simulation:
    config = EnterpriseConfig(seed=seed, start=T0, customers=200, products=30, base_orders_per_hour=60)
    sim = Simulation(Settings(data_dir=tmp), config)
    if faulty:
        fault = BadTransformation("bt", *FAULT, task_id="silver_orders", factor=10.0, lakehouse=sim.lakehouse)
        engine = ChaosEngine([fault], "recovery-test")
        sim.orchestrator.hooks.append(engine)
    return sim


def service(sim: Simulation, *, dry_run: bool = True) -> RecoveryService:
    ctx = RecoveryContext(
        sim.lakehouse,
        sim.event_log,
        sim.store,
        sim.orchestrator,
        sim.pipelines.dag,
        sim.clock,
        sandbox_dag=enterprise_dag if dry_run else None,
    )
    return RecoveryService(ctx, quality=QualityChecks(sim.lakehouse, QualityRules.load(RULES)))


def revenue(sim: Simulation) -> dict[tuple[str, str], float]:
    table = sim.lakehouse.read("gold.daily_revenue").to_pylist()
    return {(str(r["event_date"]), r["channel"]): round(r["gross_revenue_sgd"], 4) for r in table}


@pytest.fixture
def pair(tmp_path: Path) -> Iterator[tuple[Simulation, Simulation]]:
    clean, broken = simulation(tmp_path / "clean", faulty=False), simulation(tmp_path / "broken", faulty=True)
    clean.run(12)
    broken.run(12)
    yield clean, broken
    clean.close()
    broken.close()


def alert(entity: str, metric: str, value: float = 1.0, expected: float = 1.0, n: int = 1) -> Alert:
    return Alert(
        alert_id=f"a{n}",
        entity=entity,
        metric=metric,
        ts=FAULT[0] + timedelta(hours=1),
        value=value,
        expected=expected,
        score=9,
        detector="t",
        severity=Severity.CRITICAL,
        message="",
    )


def incident(*alerts: Alert) -> DetectedIncident:
    """Defaults to what a bad transformation of silver.orders leaves: its committed prices moved."""
    return DetectedIncident(
        "inc-1",
        alerts
        or (
            alert("silver.orders", "profile.mean.unit_price", 450.0, 45.0),
            alert("gold.daily_revenue", "revenue_per_unit", 400.0, 40.0, n=2),
        ),
    )


def test_closed_loop_restores_gold_to_the_fault_free_result(pair: tuple[Simulation, Simulation]) -> None:
    clean, broken = pair
    assert revenue(broken) != revenue(clean)
    hypothesis = Hypothesis(
        "task:silver_orders", 1.0, 0.8, ("inputs normal, outputs or descendants abnormal",)
    )
    plan = plan_recovery(
        incident(),
        [hypothesis],
        broken.declared_lineage(),
        broken.lakehouse,
        broken.pipelines.dag,
        broken.now,
    )
    assert [s.op for s in plan.steps] == ["rollback_table", "rerun_tasks"]
    assert plan.checks, "the planner must say how success is verified"
    menu = candidate_plans(
        incident(),
        [hypothesis, Hypothesis("topic:orders", 0.5, 0.2)],
        broken.declared_lineage(),
        broken.lakehouse,
        broken.pipelines.dag,
        broken.now,
        "llm-planner",
    )
    # Topics get no repair options; the rebuild on the menu is the rule planner's plan.
    assert sorted(menu) == [
        "escalate",
        "monitor:silver_orders",
        "rebuild:silver_orders",
        "rerun:silver_orders",
    ]
    assert menu["rebuild:silver_orders"].steps == plan.steps
    assert {p.proposed_by for p in menu.values()} == {"llm-planner"}
    svc = service(broken)
    submission = svc.submit(plan)
    assert submission.level is Level.SANDBOX_AND_POLICY
    assert submission.sandbox is not None
    # The rollback and the rebuild both ran on copies first; nothing was only precondition-checked.
    assert submission.sandbox.simulated_steps == [0, 1]
    assert submission.sandbox.precondition_steps == []
    assert submission.status is PlanStatus.APPROVED, submission.reasons
    result = svc.execute(plan.plan_id)
    assert result.status is PlanStatus.COMPLETED, result.error
    assert revenue(broken) == revenue(clean)
    actions = [e["action"] for e in broken.store.audit_entries(plan.plan_id)]
    assert actions[0] == "proposed"
    assert "completed" in actions


def test_failed_verification_rolls_everything_back(pair: tuple[Simulation, Simulation]) -> None:
    _, broken = pair
    table = "silver.orders"
    before = broken.lakehouse.current_snapshot_id(table)
    checkpoint = broken.store.get_checkpoint(f"silver:{table}")
    snapshot = last_good_snapshot(broken.lakehouse, table, FAULT[0])
    assert snapshot is not None
    plan = RecoveryPlan(
        plan_id="p-fail",
        incident_id="inc-1",
        proposed_by="test",
        rationale="impossible check",
        steps=(PlanStep(op="rollback_table", params={"table": table, "snapshot_id": snapshot}),),
        # Sandbox defers nothing here, so make the check pass in the sandbox but fail for real by
        # checking a table the sandbox does not hold.
        checks=(Check(kind="row_count_between", table="gold.daily_revenue", low=10**9),),
    )
    svc = service(broken)
    assert svc.submit(plan).status is PlanStatus.APPROVED
    result = svc.execute("p-fail")
    assert result.status is PlanStatus.ROLLED_BACK
    assert result.rollback_errors == []
    assert broken.lakehouse.current_snapshot_id(table) == before
    assert broken.store.get_checkpoint(f"silver:{table}") == checkpoint


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        ([PlanStep(op="drop_table", params={"table": "silver.orders"})], "not in the allowlist"),
        (
            [PlanStep(op="rollback_table", params={"table": "bronze.orders_raw", "snapshot_id": 1})],
            "immutable raw record",
        ),
        ([PlanStep(op="_restore_snapshot", params={"tables": []})], "internal operations"),
        (
            [
                PlanStep(
                    op="rerun_tasks",
                    params={
                        "task_ids": ["x"],
                        "interval_start": "2026-01-01T00:00:00+00:00",
                        "sql": "DROP TABLE silver.orders",
                    },
                )
            ],
            "Extra inputs",
        ),
    ],
)
def test_unsafe_plans_are_rejected(tmp_path: Path, steps: list[PlanStep], reason: str) -> None:
    sim = simulation(tmp_path, faulty=False)
    try:
        sim.run(2)
        svc = service(sim)
        plan = RecoveryPlan(
            plan_id="bad", incident_id="i", proposed_by="agent", rationale="", steps=tuple(steps)
        )
        submission = svc.submit(plan)
        assert submission.status is PlanStatus.REJECTED
        assert any(reason in r for r in submission.reasons), submission.reasons
        with pytest.raises(PermissionError):
            svc.execute("bad")
    finally:
        sim.close()


def test_gold_changes_wait_for_a_human_and_understated_risk_is_noted(tmp_path: Path) -> None:
    sim = simulation(tmp_path, faulty=False)
    try:
        sim.run(3)
        snapshot = sim.lakehouse.snapshots("gold.daily_revenue")[0].snapshot_id
        plan = RecoveryPlan(
            plan_id="gold",
            incident_id="i",
            proposed_by="agent",
            rationale="",
            claimed_level=1,
            steps=(
                PlanStep(
                    op="rollback_table", params={"table": "gold.daily_revenue", "snapshot_id": snapshot}
                ),
            ),
        )
        svc = service(sim)
        submission = svc.submit(plan)
        assert submission.status is PlanStatus.AWAITING_APPROVAL
        assert any("claimed level 1" in r for r in submission.reasons)
        with pytest.raises(PermissionError):
            svc.execute("gold")
        svc.approve("gold", "on-call engineer")
        assert svc.execute("gold").status is PlanStatus.COMPLETED
    finally:
        sim.close()


def test_emergency_stop_halts_and_lease_blocks_concurrent_plans(tmp_path: Path) -> None:
    sim = simulation(tmp_path, faulty=False)
    try:
        sim.run(3)
        svc = service(sim)
        snapshot = sim.lakehouse.snapshots("silver.orders")[0].snapshot_id
        step = PlanStep(op="rollback_table", params={"table": "silver.orders", "snapshot_id": snapshot})
        for plan_id in ("first", "second"):
            svc.submit(
                RecoveryPlan(plan_id=plan_id, incident_id="i", proposed_by="t", rationale="", steps=(step,))
            )
        sim.store.acquire_lease("silver.orders", "someone-else", sim.now)
        blocked = svc.execute("first")
        assert blocked.error is not None
        assert "locked" in blocked.error
        sim.store.release_leases("someone-else")
        svc.emergency_stop("operator")
        assert sim.store.get_checkpoint(EMERGENCY_STOP) is True
        stopped = svc.execute("second")
        assert stopped.status is PlanStatus.ROLLED_BACK
        assert "emergency stop" in (stopped.error or "")
    finally:
        sim.close()


@pytest.fixture
def idle(tmp_path: Path) -> Iterator[Simulation]:
    sim = simulation(tmp_path, faulty=False)
    yield sim
    sim.close()


SILVER_SUSPECT = Hypothesis(
    "task:silver_orders", 1.0, 0.8, ("inputs normal, outputs or descendants abnormal",)
)


@pytest.mark.parametrize(
    ("alerts", "reason"),
    [
        # Invalid source values: silver's validation rejected them before anything was written.
        (
            (
                alert("silver.orders", "rows_quarantined", 1000, 0),
                alert("silver.orders", "quarantine_rate", 0.4, 0, 2),
            ),
            "quarantined rows",
        ),
        (
            (
                alert("silver.orders", "quarantine_rate", 0.4, 0),
                alert("silver.orders", "profile.mean.unit_price", 9, 45, 2),
            ),
            "quarantined rows",
        ),
        # Shifted timestamps: the rows are late, not wrong, and a rebuild writes them again unchanged.
        (
            (
                alert("silver.orders", "rule.orders_fresh", 0, 1),
                alert("silver.orders", "late_rows", 90, 0, 2),
            ),
            "did not change",
        ),
        # The table's values never moved; only a descendant did.
        ((alert("gold.daily_revenue", "revenue_per_unit", 400, 40),), "did not change"),
    ],
)
def test_no_rebuild_without_moved_values(idle: Simulation, alerts: tuple[Alert, ...], reason: str) -> None:
    plan = plan_recovery(
        incident(*alerts),
        [SILVER_SUSPECT],
        idle.declared_lineage(),
        idle.lakehouse,
        idle.pipelines.dag,
        idle.now,
    )
    assert [s.op for s in plan.steps] == ["escalate"]
    assert reason in plan.rationale


@pytest.mark.parametrize(
    ("alerts", "op"),
    [
        (
            (
                alert("silver.payments", "duplicates_merged", 1200, 0),
                alert("bronze.payments_raw", "profile.distinct_ratio.order_id", 0.5, 0.99, 2),
            ),
            "none",
        ),
        ((alert("bronze.payments_raw", "profile.distinct_ratio.order_id", 0.5, 0.99),), "none"),
        # More distinct keys is not duplication.
        ((alert("bronze.payments_raw", "profile.distinct_ratio.order_id", 1.0, 0.6),), "escalate"),
        # Something past the merge moved: the duplicates were not fully absorbed.
        (
            (
                alert("silver.payments", "duplicates_merged", 1200, 0),
                alert("gold.daily_revenue", "gross_revenue_sgd", 2e5, 1e5, 2),
            ),
            "escalate",
        ),
    ],
)
@pytest.mark.parametrize(
    "suspect",
    [
        Hypothesis("topic:payments", 1.0, 0.5, ("data-shape alerts directly below the source",)),
        # The evidence decides, not the guessed cause: a silver suspect with only merged duplicates.
        Hypothesis("task:silver_payments", 1.0, 0.5, ("inputs normal, outputs or descendants abnormal",)),
    ],
)
def test_duplicates_absorbed_by_the_merge_are_monitored(
    idle: Simulation, alerts: tuple[Alert, ...], op: str, suspect: Hypothesis
) -> None:
    plan = plan_recovery(
        incident(*alerts), [suspect], idle.declared_lineage(), idle.lakehouse, idle.pipelines.dag, idle.now
    )
    assert [s.op for s in plan.steps] == [op]


@pytest.mark.parametrize(
    ("own", "op"),
    [
        # Its final attempt failed: the interval's output is missing, so recompute it.
        (("failed", "duration_s"), "rerun_tasks"),
        # It ran late, or needed retries, but finished: nothing is missing.
        (("duration_s", "finish_delay_s"), "none"),
        (("attempts",), "none"),
        # No run problem at all: a rerun is not known to repair whatever moved.
        ((), "escalate"),
    ],
)
def test_a_gold_task_is_rerun_only_when_a_run_failed(idle: Simulation, own: tuple[str, ...], op: str) -> None:
    alerts = [alert("task:gold_daily_revenue", m, 1, 0, n) for n, m in enumerate(own, start=2)]
    alerts.append(alert("gold.daily_revenue", "revenue_per_unit", 400, 40))
    suspect = Hypothesis("task:gold_daily_revenue", 1.0, 0.6, ())
    plan = plan_recovery(
        incident(*alerts), [suspect], idle.declared_lineage(), idle.lakehouse, idle.pipelines.dag, idle.now
    )
    assert [s.op for s in plan.steps] == [op]


@pytest.mark.parametrize(
    ("failing", "op"),
    [
        # Runs succeed and records still pile up unread: the next run will not clear them.
        (False, "escalate"),
        # The task crashed and nothing but runs went missing: rerun it now (trial 18) rather than
        # wait for its next scheduled run to work the backlog off.
        (True, "rerun_tasks"),
    ],
)
def test_an_ingest_task_that_lags_while_running_is_escalated(
    idle: Simulation, failing: bool, op: str
) -> None:
    dag = idle.pipelines.dag
    bronze = dag.task("ingest_inventory").outputs[0]
    alerts = [alert(bronze, "consumer_lag", 5000, 0), alert(bronze, "records_polled", 10, 900, 2)]
    if failing:
        alerts.append(alert("task:ingest_inventory", "failed", 1, 0, 3))
    suspect = Hypothesis("task:ingest_inventory", 1.0, 0.6, ("own consumer lag",))
    plan = plan_recovery(incident(*alerts), [suspect], idle.declared_lineage(), idle.lakehouse, dag, idle.now)
    assert [s.op for s in plan.steps] == [op]


def test_a_rerun_is_dry_run_so_its_checks_fail_before_real_tables_change(tmp_path: Path) -> None:
    sim = simulation(tmp_path, faulty=False)
    try:
        sim.run(6)
        day = sim.now.date()
        plan = RecoveryPlan(
            plan_id="rerun-gold",
            incident_id="i",
            proposed_by="test",
            rationale="recompute revenue",
            steps=(
                PlanStep(
                    op="rerun_tasks",
                    params={
                        "task_ids": ["gold_daily_revenue"],
                        "interval_start": (sim.now - timedelta(hours=2)).isoformat(),
                        "dates": [day.isoformat()],
                    },
                ),
            ),
            # Unreachable, so it can only fail; the question is whether it fails before execution.
            checks=(Check(kind="row_count_between", table="gold.daily_revenue", low=10**9),),
        )
        before = sim.lakehouse.current_snapshot_id("gold.daily_revenue")
        runs = sim.store.count_runs()
        submission = service(sim).submit(plan)
        assert submission.status is PlanStatus.SANDBOX_FAILED, submission.reasons
        assert submission.sandbox is not None
        assert submission.sandbox.simulated_steps == [0]
        assert [c.passed for c in submission.sandbox.checks] == [False]
        # The dry run touched copies only: no real snapshot, no real task run.
        assert sim.lakehouse.current_snapshot_id("gold.daily_revenue") == before
        assert sim.store.count_runs() == runs
        # Without a DAG factory the same rerun is only precondition-checked and the check deferred.
        blind = service(sim, dry_run=False).submit(plan.model_copy(update={"plan_id": "rerun-gold-2"}))
        assert blind.sandbox is not None
        assert blind.sandbox.precondition_steps == [0]
        assert [c.passed for c in blind.sandbox.checks] == [None]
    finally:
        sim.close()


def test_ingest_reruns_are_not_dry_run(idle: Simulation) -> None:
    idle.run(3)
    plan = RecoveryPlan(
        plan_id="rerun-ingest",
        incident_id="i",
        proposed_by="test",
        rationale="",
        steps=(
            PlanStep(
                op="rerun_tasks",
                params={
                    "task_ids": ["ingest_orders"],
                    "interval_start": (idle.now - timedelta(hours=2)).isoformat(),
                },
            ),
        ),
    )
    submission = service(idle).submit(plan)
    assert submission.sandbox is not None
    # Consuming in a dry run would move the real consumer group's offsets.
    assert submission.sandbox.precondition_steps == [0]
    assert submission.sandbox.simulated_steps == []
