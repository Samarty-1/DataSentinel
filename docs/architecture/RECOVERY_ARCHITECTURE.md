# Recovery Architecture

## Allowlisted operations

| Operation | Effect | Reversible by | Default level |
|---|---|---|---|
| `retry_task` | Re-run one failed task for one interval | Idempotent; nothing to undo | 1 |
| `rerun_downstream` | Re-run a task and its descendants for given intervals | Snapshot rollback of each output | 2 |
| `rollback_table` | Iceberg `rollback_to_snapshot` to a known-good snapshot | Roll forward to the previous current snapshot | 2 |
| `quarantine_partition` | Move a partition's rows to the quarantine table | Restore from the recorded snapshot | 2 |
| `replay_topic` | Reset a consumer group offset and reprocess | Offsets recorded before reset | 2 |
| `reprocess_quarantine` | Re-validate quarantined rows under the current contract | Snapshot rollback | 2 |
| `pause_pipeline` | Stop scheduling a DAG | `resume_pipeline` | 1 |
| `backfill` | Recompute a date range of gold tables | Snapshot rollback | 3 |
| Anything else | | | 4 (prohibited) |

There is no generic "run SQL" or "run shell" operation.

## Permission levels

| Level | Meaning |
|---|---|
| 0 | Read-only investigation |
| 1 | Automatically permitted, low risk, reversible |
| 2 | Requires a passing sandbox run and policy approval |
| 3 | Requires human approval in addition |
| 4 | Prohibited |

A policy file can raise an operation's level for a given table (for example, any write to
`gold.daily_revenue` is level 3) but can never lower it below the default. Policies deny by default.

## Plan lifecycle

1. **Proposed**: typed plan with steps, target, parameters, expected verification checks.
2. **Validated**: each step is an allowlisted operation, parameters reference real tables, snapshots
   and intervals, and the policy level is computed.
3. **Sandboxed** (level ≥ 2): the plan runs against an Iceberg branch, or a copy of the affected
   tables in a scratch catalog, and its verification checks run there.
4. **Approved**: automatically for level 1-2 when the sandbox passes; by a human for level 3.
5. **Executing**: under an execution lease per target table (one active plan per table), with an
   idempotency key per step so a retried step is not applied twice.
6. **Verifying**: the plan's checks (quality rules, row counts, freshness) run on the real tables.
7. **Completed** or **Rolled back**: if verification fails, each completed step's inverse runs in
   reverse order, then the rollback itself is verified.
8. **Audited**: every transition is written to the append-only audit log.

An emergency stop flag halts new steps immediately and is checked before each step.
