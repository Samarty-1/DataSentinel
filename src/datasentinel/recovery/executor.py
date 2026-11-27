"""Executes approved plans: leases, idempotent steps, verification, rollback, audit.

Never imported by agents (enforced by ``tests/architecture/test_boundaries.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from datasentinel.core.logging import get_logger
from datasentinel.quality import QualityChecks
from datasentinel.recovery.operations import OPERATIONS, RecoveryContext, parse, run_step
from datasentinel.recovery.plan import PlanStatus, PlanStep, RecoveryPlan
from datasentinel.recovery.verification import CheckResult, evaluate

log = get_logger(__name__)

EMERGENCY_STOP = "recovery:emergency_stop"


class EmergencyStop(RuntimeError):
    pass


@dataclass
class ExecutionResult:
    status: PlanStatus
    completed_steps: list[int] = field(default_factory=list)
    checks: list[CheckResult] = field(default_factory=list)
    error: str | None = None
    rollback_errors: list[str] = field(default_factory=list)


def plan_targets(plan: RecoveryPlan) -> list[str]:
    targets: list[str] = []
    for step in plan.steps:
        operation, params = parse(step)
        targets += operation.targets(params)
    return sorted(set(targets))


def execute_plan(
    plan: RecoveryPlan, ctx: RecoveryContext, *, actor: str, quality: QualityChecks | None = None
) -> ExecutionResult:
    store, now = ctx.store, ctx.clock.now
    targets = plan_targets(plan)
    for target in targets:
        if not store.acquire_lease(target, plan.plan_id, now()):
            store.audit(actor, "lease_denied", plan.plan_id, {"target": target}, now())
            store.release_leases(plan.plan_id)
            return ExecutionResult(PlanStatus.APPROVED, error=f"{target} is locked by another plan")
    inverses: list[tuple[int, PlanStep]] = []
    result = ExecutionResult(PlanStatus.EXECUTING)
    try:
        for index, step in enumerate(plan.steps):
            if store.get_checkpoint(EMERGENCY_STOP):
                raise EmergencyStop("emergency stop is active")
            key = f"{plan.plan_id}:{index}"
            previous = store.step_status(key)
            if previous is not None and previous[0] == "done":
                # Idempotency: a retried execution never applies a completed step twice.
                if previous[1]:
                    inverses.append((index, PlanStep.model_validate_json(previous[1])))
                result.completed_steps.append(index)
                continue
            store.set_step(key, plan.plan_id, index, "running", None, now())
            store.audit(actor, "step_started", plan.plan_id, {"index": index, "op": step.op}, now())
            inverse = run_step(ctx, step)
            store.set_step(
                key, plan.plan_id, index, "done", inverse.model_dump_json() if inverse else None, now()
            )
            store.audit(actor, "step_done", plan.plan_id, {"index": index, "op": step.op}, now())
            if inverse is not None:
                inverses.append((index, inverse))
            result.completed_steps.append(index)
        result.checks = [evaluate(check, ctx.lakehouse, ctx.clock, quality) for check in plan.checks]
        failed = [c for c in result.checks if c.passed is not True]
        if failed:
            raise VerificationFailed("; ".join(c.detail for c in failed))
        result.status = PlanStatus.COMPLETED
        store.audit(actor, "completed", plan.plan_id, {"checks": [c.detail for c in result.checks]}, now())
    except Exception as exc:  # noqa: BLE001 - every failure triggers rollback and is recorded
        result.error = f"{type(exc).__name__}: {exc}"
        log.warning("recovery failed; rolling back", extra={"plan": plan.plan_id, "error": result.error})
        store.audit(actor, "failed", plan.plan_id, {"error": result.error}, now())
        result.rollback_errors = _roll_back(plan, ctx, inverses, actor)
        result.status = PlanStatus.ROLLBACK_FAILED if result.rollback_errors else PlanStatus.ROLLED_BACK
    finally:
        store.release_leases(plan.plan_id)
    return result


class VerificationFailed(RuntimeError):
    pass


def _roll_back(
    plan: RecoveryPlan, ctx: RecoveryContext, inverses: list[tuple[int, PlanStep]], actor: str
) -> list[str]:
    errors = []
    for index, inverse in reversed(inverses):
        try:
            run_step(ctx, inverse)
            ctx.store.audit(
                actor, "step_undone", plan.plan_id, {"index": index, "op": inverse.op}, ctx.clock.now()
            )
            ctx.store.set_step(
                f"{plan.plan_id}:{index}", plan.plan_id, index, "undone", None, ctx.clock.now()
            )
        except Exception as exc:  # noqa: BLE001 - keep undoing the rest, report every failure
            errors.append(f"step {index}: {type(exc).__name__}: {exc}")
    # Verify the rollback: every restored table must be back on its recorded snapshot.
    for _, inverse in inverses:
        if inverse.op != "_restore_snapshot":
            continue
        for entry in inverse.params["tables"]:
            current = ctx.lakehouse.current_snapshot_id(entry["table"])
            if current != int(entry["snapshot_id"]):
                errors.append(f"{entry['table']} is on {current}, expected {entry['snapshot_id']}")
    ctx.store.audit(actor, "rolled_back", plan.plan_id, {"errors": errors}, ctx.clock.now())
    return errors


assert "_restore_snapshot" not in OPERATIONS  # noqa: S101 - inverse-only ops must stay out of plans
