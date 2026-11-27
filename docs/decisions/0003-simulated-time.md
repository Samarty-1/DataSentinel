# ADR-0003: Injectable clock and simulated time

- Status: accepted
- Date: 2026-11-28

## Context

Detection and prediction need weeks of history with seasonality, and evaluation needs many scenarios.
Running pipelines in real time would take weeks per scenario.

## Decision

All time-dependent code takes a `Clock`. The simulation drives a `SimulatedClock`: the orchestrator
runs each hourly interval as fast as the machine allows, and every timestamp (event time, run start,
metric time) is simulated time. Wall-clock throughput and latency are measured separately in
`benchmarks/` with `SystemClock`.

## Consequences

- Same seed → identical data, faults, runs and metrics.
- "Detection latency" in evaluation reports is in simulated minutes, labelled as such.
- Streaming latency claims require the wall-clock benchmarks.
