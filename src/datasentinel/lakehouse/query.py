"""Shared in-process DuckDB engine.

Opening a DuckDB connection costs ~18 ms; a cursor on an existing connection costs microseconds and
has its own registrations, so each query step takes a fresh cursor from one process-wide connection.
"""

from __future__ import annotations

import threading

import duckdb

_lock = threading.Lock()
_base: duckdb.DuckDBPyConnection | None = None


def duck() -> duckdb.DuckDBPyConnection:
    global _base  # noqa: PLW0603 - one engine per process by design
    with _lock:
        if _base is None:
            _base = duckdb.connect()
        return _base.cursor()
