# Project Status

Living record for continuity between sessions. Update at every milestone. Only record results that
were actually produced.

## Current phase

Phase 0 complete. Phase 1 next.

## Environment (inspected 2026-11-28)

Ryzen 5 5600 (6C/12T), 32 GB RAM, RTX 4070 12 GB, 253 GB free disk, Windows 11 Pro.
Python 3.13.15, Node 24.20, Rust 1.99, Ollama 0.40.18 (no models pulled), LM Studio CLI, git 2.55.
Not available: Docker, WSL, Java, Terraform, Helm, kubectl.

Verified dependency versions: pyiceberg 0.12.0, duckdb 2.0.1, pyarrow 26.0.1, numpy 2.5.5,
pandas 3.1.1, scipy 1.18.1, statsmodels 0.15.0, scikit-learn 1.9.1, networkx 3.7, pydantic 2.14.4,
SQLAlchemy 2.1.9, FastAPI 0.165.0, pytest 9.2.0, hypothesis 6.170.22.

Iceberg feasibility spike: SQL catalog on SQLite with a local warehouse supports append, time travel by
snapshot, schema evolution, overwrite and `rollback_to_snapshot` on Windows, provided the warehouse is a
plain drive path (ADR-0001).

## Completed

| Phase | Item | Evidence |
|---|---|---|
| 0 | Architecture, data, ML, agent and recovery docs; threat model; ADR-0001..0005; roadmap; backlog; benchmark plan | `docs/` |

## Incomplete / blocked

| Item | Reason |
|---|---|
| Standard and distributed profiles | No Docker/WSL/JVM on this machine (ADR-0001) |
| Pushing and CI runs | No GitHub repository created yet; owner decision |

## Known defects

None recorded yet.

## Technical debt

None recorded yet.

## Next priorities

Phase 1 foundation (backlog F-1..F-8).

## Commits

See `git log --oneline`.
