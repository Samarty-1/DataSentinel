"""Kafka-only behaviour of the event-log adapter (the shared contract is in test_sqlite_eventlog.py).

Skipped unless DS_TEST_KAFKA points at a broker (deploy/compose: localhost:9092).
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from datasentinel.eventlog import OutgoingRecord

KAFKA = os.environ.get("DS_TEST_KAFKA")
pytestmark = pytest.mark.skipif(not KAFKA, reason="set DS_TEST_KAFKA to test against Kafka")


def test_simulated_timestamps_are_neither_expired_nor_rejected() -> None:
    """Regression: broker defaults deleted past-dated records within a retention check (a flaky CI
    failure, offset 0 'out of range') and reject records stamped more than an hour ahead."""
    from confluent_kafka.admin import ConfigResource, ResourceType  # noqa: PLC0415

    from datasentinel.eventlog.kafka import KafkaEventLog  # noqa: PLC0415

    log = KafkaEventLog(str(KAFKA), prefix=f"t{uuid.uuid4().hex[:10]}-")
    try:
        log.create_topic("orders", 1)
        resource = ConfigResource(ResourceType.TOPIC, log._t("orders"))
        configs = log._admin.describe_configs([resource])[resource].result(10)
        assert configs["retention.ms"].value == "-1"
        assert int(configs["message.timestamp.after.max.ms"].value) == 2**63 - 1

        past = datetime(2020, 1, 1, tzinfo=UTC)
        future = datetime.now(UTC) + timedelta(days=30)
        log.produce("orders", [OutgoingRecord(key="a", value=b"past", timestamp=past)])
        log.produce("orders", [OutgoingRecord(key="a", value=b"future", timestamp=future)])
        assert [r.value for r in log.poll("g", "orders", 10)] == [b"past", b"future"]
    finally:
        log.close()
