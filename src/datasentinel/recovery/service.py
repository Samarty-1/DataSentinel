"""The only door into recovery: submit, approve, execute, stop.

Lifecycle: proposed → (rejected | validated) → (sandbox_failed | awaiting_approval | approved) →
executing → (completed | rolled_back | rollback_failed). Every transition is written to the audit log.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from datasentinel.quality import QualityChecks
from datasentinel.recovery.executor import EMERGENCY_STOP, ExecutionResult, execute_plan
from datasentinel.recovery.operations import INTERNAL, RecoveryContext
from datasentinel.recovery.plan import Level, PlanStatus, RecoveryPlan
from datasentinel.recovery.policy import DEFAULT_POLICY, PlanDecision, PolicyEngine
from datasentinel.recovery.sandbox import SandboxResult, run_sandbox


@dataclass
class Submission:
    plan: RecoveryPlan
    status: PlanStatus
    decision: PlanDecision | None = None
    sandbox: SandboxResult | None = None
    reasons: list[str] = field(default_factory=list)

    @property
    def level(self) -> Level | None:
        return None if self.decision is None else self.decision.level


class RecoveryService:
    def __init__(
        self,
        ctx: RecoveryContext,
        *,
        policy: PolicyEngine | None = None,
        quality: QualityChecks | None = None,
        auto_execute_up_to: Level = Level.SANDBOX_AND_POLICY,
    ) -> None:
        self.ctx = ctx
        self.policy = policy or PolicyEngine(DEFAULT_POLICY)
        self.quality = quality
        self.auto_execute_up_to = auto_execute_up_to
        self._submissions: dict[str, Submission] = {}

    def _save(self, sub: Submission, actor: str, action: str, details: dict[str, object]) -> None:
        store, now = self.ctx.store, self.ctx.clock.now()
        level = None if sub.level is None else int(sub.level)
        store.save_plan(
            sub.plan.plan_id, sub.plan.incident_id, sub.status.value, level, sub.plan.model_dump_json(), now
        )
        store.audit(actor, action, sub.plan.plan_id, {"status": sub.status.value, **details}, now)

    def submit(self, plan: RecoveryPlan) -> Submission:
        if plan.plan_id in self._submissions or self.ctx.store.plan_row(plan.plan_id) is not None:
            raise ValueError(f"plan {plan.plan_id} was already submitted")
        sub = Submission(plan, PlanStatus.PROPOSED)
        self._submissions[plan.plan_id] = sub
        self._save(sub, plan.proposed_by, "proposed", {"steps": [s.op for s in plan.steps]})
        internal = [s.op for s in plan.steps if s.op in INTERNAL]
        if internal:
            sub.status, sub.reasons = (
                PlanStatus.REJECTED,
                [f"internal operations are not submittable: {internal}"],
            )
            self._save(sub, "policy", "rejected", {"reasons": sub.reasons})
            return sub
        sub.decision = self.policy.assess(plan)
        if sub.decision.errors or sub.decision.prohibited:
            sub.status = PlanStatus.REJECTED
            sub.reasons = sub.decision.errors or [
                r for s in sub.decision.steps if s.level is Level.PROHIBITED for r in s.reasons
            ]
            self._save(sub, "policy", "rejected", {"reasons": sub.reasons})
            return sub
        if plan.claimed_level is not None and plan.claimed_level < sub.decision.level:
            sub.reasons.append(
                f"plan claimed level {plan.claimed_level}, policy computed {int(sub.decision.level)}"
            )
        sub.status = PlanStatus.VALIDATED
        self._save(sub, "policy", "validated", {"level": int(sub.decision.level), "notes": sub.reasons})
        if sub.decision.level >= Level.SANDBOX_AND_POLICY:
            sub.sandbox = run_sandbox(plan, self.ctx, self.quality)
            if not sub.sandbox.passed:
                sub.status = PlanStatus.SANDBOX_FAILED
                failed = [c.detail for c in sub.sandbox.checks if c.passed is False]
                sub.reasons += sub.sandbox.problems + failed
                self._save(sub, "sandbox", "sandbox_failed", {"problems": sub.reasons})
                return sub
        if sub.decision.level > self.auto_execute_up_to:
            sub.status = PlanStatus.AWAITING_APPROVAL
            self._save(sub, "policy", "awaiting_approval", {"level": int(sub.decision.level)})
            return sub
        sub.status = PlanStatus.APPROVED
        self._save(sub, "policy", "approved", {"level": int(sub.decision.level), "by": "policy"})
        return sub

    def approve(self, plan_id: str, approver: str) -> Submission:
        sub = self._submissions[plan_id]
        if sub.status is not PlanStatus.AWAITING_APPROVAL:
            raise ValueError(f"plan {plan_id} is {sub.status.value}, not awaiting approval")
        sub.status = PlanStatus.APPROVED
        self._save(sub, approver, "approved", {"by": approver})
        return sub

    def execute(self, plan_id: str, actor: str = "executor") -> ExecutionResult:
        sub = self._submissions.get(plan_id)
        if sub is None or sub.status is not PlanStatus.APPROVED:
            status = "unknown" if sub is None else sub.status.value
            raise PermissionError(f"plan {plan_id} is {status}; only approved plans execute")
        sub.status = PlanStatus.EXECUTING
        self._save(sub, actor, "executing", {})
        result = execute_plan(sub.plan, self.ctx, actor=actor, quality=self.quality)
        sub.status = result.status
        self._save(
            sub,
            actor,
            result.status.value,
            {"error": result.error, "rollback_errors": result.rollback_errors},
        )
        return result

    def emergency_stop(self, actor: str) -> None:
        self.ctx.store.set_checkpoint(EMERGENCY_STOP, True, self.ctx.clock.now())
        self.ctx.store.audit(actor, "emergency_stop", None, {}, self.ctx.clock.now())

    def clear_emergency_stop(self, actor: str) -> None:
        self.ctx.store.set_checkpoint(EMERGENCY_STOP, False, self.ctx.clock.now())
        self.ctx.store.audit(actor, "emergency_stop_cleared", None, {}, self.ctx.clock.now())
