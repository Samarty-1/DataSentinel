# AI Agent Architecture

## Principle

The LLM writes structured investigation reports and recovery proposals. It never executes anything.
Deterministic code gathers evidence, checks every claim the model makes against that evidence, and
decides whether a proposal reaches the recovery engine.

## Workflow

```mermaid
stateDiagram-v2
  [*] --> Scoped: incident opened
  Scoped --> Investigating: commander sets scope
  Investigating --> Diagnosing: evidence bundle built (deterministic tools)
  Diagnosing --> Planning: root cause hypotheses ranked
  Diagnosing --> Escalated: abstain (insufficient evidence)
  Planning --> Verifying: structured plan proposed
  Verifying --> Submitted: claims and plan pass checks
  Verifying --> Planning: revise (max 2)
  Verifying --> Escalated: reject
  Submitted --> [*]
  Escalated --> [*]
```

| Role | Implementation |
|---|---|
| Incident commander | Deterministic state machine; owns budgets and transitions |
| Investigation | Deterministic tools: metric history, run history, quality results, lineage paths, schema diffs |
| Root cause analyst | LLM given the evidence bundle and the graph baseline's ranking; returns typed hypotheses |
| Impact analyst | Deterministic blast-radius computation; LLM may only summarise |
| Recovery planner | LLM selects from allowlisted operations and fills typed parameters |
| Verification | Deterministic checks first (evidence IDs exist, parameters valid, policy level), then an optional LLM critique |
| Executor | Not an agent: `recovery.executor` |
| Knowledge | Stores validated incident summaries for retrieval |

## Typed outputs

Every LLM call returns JSON validated against a Pydantic model. Each hypothesis must cite evidence IDs
from the bundle; a hypothesis that cites an unknown ID is discarded and counted as a hallucination.
Invalid JSON gets one repair attempt, then the step fails closed (escalate).

## Budgets

Per incident: maximum LLM calls, maximum tokens, wall-clock timeout, maximum plan revisions. Exceeding
any of them escalates the incident with the trace so far.

## Untrusted content

Logs, payloads and retrieved documents are data. They are passed inside delimited blocks, never in the
system prompt, and nothing in them can widen tool permissions, because tool permissions are fixed in
code per role.

## Baselines

The same incidents are investigated by (a) the deterministic graph ranking alone, (b) a single LLM call
with the evidence bundle, and (c) the multi-step workflow. The extra steps stay only if they improve
top-k accuracy or plan correctness on held-out scenarios.

## Models

Local inference through Ollama or LM Studio on the RTX 4070 (12 GB). Model choice is recorded per
experiment with prompt versions.
