# Threat Model

Scope: the development profile (single machine) and the planned standard profile. Assets: lakehouse
data, operational store, audit log, recovery capability, ground-truth records, LLM context.

| ID | Threat | Vector | Control | Verified by |
|---|---|---|---|---|
| T-01 | Prompt injection makes an agent propose a harmful action | Instructions embedded in logs, payloads or retrieved docs | Agents only emit typed plans over allowlisted operations; content passed as delimited data; tool permissions fixed per role in code | Agent tests with injected payloads (Phase 7) |
| T-02 | Unauthorised recovery execution | API caller or agent bypasses policy | Executor accepts only plans in `Approved` state; levels computed by policy engine, not the plan; API requires a role | Recovery security tests (Phase 8) |
| T-03 | Destructive operation | Plan deletes or overwrites data irreversibly | No delete/raw-SQL operation exists; every write is a new Iceberg snapshot; rollback is always available | Recovery tests |
| T-04 | Data exfiltration through the LLM | Sensitive fields sent to a model | Local models only by default; PII columns masked in evidence bundles | Masking unit tests |
| T-05 | Malicious or malformed input data | Oversized or adversarial payloads | Contract validation, size limits, DLQ, bounded batch sizes | Ingestion property tests |
| T-06 | Privilege escalation via API | Missing authz | Role-based API keys; deny by default | API tests (Phase 10) |
| T-07 | Evaluation leakage | Detection or agents read ground truth | Separate store and path; architecture test forbids imports | `tests/architecture/test_boundaries.py` |
| T-08 | Model poisoning | Faults during training periods teach the baseline that faults are normal | Train on fault-free windows or exclude flagged windows; promotion gates on held-out scenarios | ML evaluation (Phase 6) |
| T-09 | Supply-chain compromise | Malicious dependency | Pinned lockfile, `pip-audit` in CI, minimal dependencies | CI |
| T-10 | Secrets in the repository | Committed credentials | No secrets needed in development profile; `.env` ignored; secret scanning in CI | CI |
| T-11 | Runaway chaos experiment | Fault injection affects real resources | Chaos acts only on the simulated enterprise inside its own warehouse directory; time-boxed; kill switch | Chaos tests (Phase 4) |
| T-12 | Concurrent recovery corrupts a table | Two plans write the same table | Execution lease per table; Iceberg optimistic concurrency | Recovery tests |

Out of scope for the development profile: network attacks (nothing listens except the local API on
localhost), host compromise.
