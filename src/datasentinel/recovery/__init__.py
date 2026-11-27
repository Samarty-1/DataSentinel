"""Policy-controlled, deterministic recovery (ADR-0005).

Agents and planners build :class:`~datasentinel.recovery.plan.RecoveryPlan` objects and submit them
through :class:`~datasentinel.recovery.service.RecoveryService`. Only the service executes, only for
approved plans, and only operations from the allowlist in :mod:`datasentinel.recovery.operations`.
"""
