"""Iceberg lakehouse access (bronze / silver / gold / ops namespaces)."""

from datasentinel.lakehouse.catalog import Lakehouse, SnapshotInfo

__all__ = ["Lakehouse", "SnapshotInfo"]
