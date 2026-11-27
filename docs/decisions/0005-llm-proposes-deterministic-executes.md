# ADR-0005: LLM agents propose typed plans; only deterministic code executes

- Status: accepted
- Date: 2026-11-28

## Context

Letting a model run shell commands, SQL or infrastructure changes makes prompt injection and
hallucination directly destructive.

## Decision

Agents output Pydantic-validated plans whose steps name allowlisted operations with typed parameters.
The policy engine computes each step's permission level from the operation and target, ignoring any
level the plan claims. Only `recovery.executor` performs actions, and only for approved plans.

## Consequences

- The set of things the system can do is reviewable in one file.
- Some repairs a human could do are out of reach until someone adds an operation for them.
