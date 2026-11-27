"""Durable partitioned event log (Kafka port, development adapter)."""

from datasentinel.eventlog.base import EventLog, OutgoingRecord, SeekTo, partition_for
from datasentinel.eventlog.sqlite import SqliteEventLog

__all__ = ["EventLog", "OutgoingRecord", "SeekTo", "SqliteEventLog", "partition_for"]
