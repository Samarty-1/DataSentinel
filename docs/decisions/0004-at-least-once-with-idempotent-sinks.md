# ADR-0004: At-least-once delivery with idempotent sinks

- Status: accepted
- Date: 2026-11-28

## Context

Exactly-once delivery across a log and a lakehouse needs transactional coordination between them
(Kafka transactions plus a transactional sink). The development log and Iceberg commit separately.

## Decision

Consumers commit offsets after the sink write succeeds (at-least-once). Every record carries an
`event_id`; bronze keeps duplicates (it is the raw record of what arrived), and silver deduplicates on
`event_id` and the business key, so silver and gold results are unaffected by redelivery.

## Consequences

- Bronze row counts can exceed source counts after a crash or replay; this is expected and measured.
- A property test asserts that silver is identical with and without injected redelivery.
