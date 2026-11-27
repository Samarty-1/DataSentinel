# ADR-0002: Modular monolith in one Python package

- Status: accepted
- Date: 2026-11-28

## Context

The spec's tree has roughly 30 top-level service and package directories. Creating them up front would
mean empty directories and placeholder code, which the spec also forbids, and splitting into separately
deployed services adds network calls and failure modes with no benefit on one machine.

## Decision

One installable package, `datasentinel`, in `src/`, with one subpackage per domain
(`SERVICE_BOUNDARIES.md`). Boundaries are enforced by an architecture test rather than by process
separation. Directories from the spec are created only when they get real content. The React dashboard
is a separate `dashboard/` project.

## Consequences

- One dependency set and one test run; fast iteration.
- A domain can be extracted later (the API already isolates the control plane), when a workload needs
  its own scaling.
- The repository tree is smaller than the spec's; the mapping is documented.
