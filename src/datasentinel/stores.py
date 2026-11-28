"""Open the platform's stores for the configured profile (local files, or Kafka/Postgres/S3)."""

from __future__ import annotations

from typing import Any

from datasentinel.core.config import Settings
from datasentinel.eventlog import SqliteEventLog
from datasentinel.lakehouse import Lakehouse


def open_event_log(settings: Settings) -> Any:
    """The Kafka adapter when ``DS_KAFKA_BOOTSTRAP`` is set, else the SQLite log in the data dir."""
    if settings.kafka_bootstrap:
        from datasentinel.eventlog.kafka import KafkaEventLog  # noqa: PLC0415 - optional dependency

        return KafkaEventLog(settings.kafka_bootstrap, prefix=settings.kafka_prefix)
    return SqliteEventLog(settings.event_log_path)


def open_lakehouse(settings: Settings) -> Lakehouse:
    return Lakehouse(settings.catalog_uri, settings.warehouse_location, io_properties=settings.io_properties)
