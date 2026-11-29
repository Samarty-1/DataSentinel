"""Store for experiment runs, registered detector models and their stage transitions.

SQLite in the development profile; in the standard profile the same tables live in PostgreSQL, so a
registry survives the API's pod being replaced. Everything is append-only except a model's current
stage, which is derived from its transitions: a transition row is never updated or deleted (a trigger
refuses it on both databases), so the history of who promoted what, when and on which evidence is
always complete.
"""

from __future__ import annotations

import itertools
import json
import re
import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa

_TABLES = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    experiment TEXT NOT NULL,
    name TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    params TEXT NOT NULL,
    metrics TEXT NOT NULL,
    data TEXT NOT NULL,
    code TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_experiment ON runs (experiment, started_at);
CREATE TABLE IF NOT EXISTS models (
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    run_id TEXT,
    state TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    description TEXT NOT NULL,
    PRIMARY KEY (name, version)
);
CREATE TABLE IF NOT EXISTS transitions (
    id {serial},
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    stage TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    evidence TEXT NOT NULL
)
"""
_SQLITE_GUARD = (
    "CREATE TRIGGER IF NOT EXISTS transitions_append_only_u BEFORE UPDATE ON transitions "
    "BEGIN SELECT RAISE(ABORT, 'transitions are append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS transitions_append_only_d BEFORE DELETE ON transitions "
    "BEGIN SELECT RAISE(ABORT, 'transitions are append-only'); END",
)
_POSTGRES_GUARD = (
    "CREATE OR REPLACE FUNCTION mlops_transitions_append_only() RETURNS trigger LANGUAGE plpgsql AS "
    "$$ BEGIN RAISE EXCEPTION 'transitions are append-only'; END $$",
    "CREATE OR REPLACE TRIGGER transitions_append_only BEFORE UPDATE OR DELETE ON transitions "
    "FOR EACH STATEMENT EXECUTE FUNCTION mlops_transitions_append_only()",
)
# Several processes (API pods, CLI jobs) may create the schema at once; serialise them on PostgreSQL.
_SCHEMA_LOCK = 7_263_514


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _named(sql: str, params: Sequence[Any]) -> tuple[sa.TextClause, dict[str, Any]]:
    """``?`` placeholders (the store's SQL) as SQLAlchemy named parameters."""
    counter = itertools.count()
    text = re.sub(r"\?", lambda _m: f":p{next(counter)}", sql)
    if next(counter) != len(params):
        raise ValueError(f"{len(params)} parameters for the placeholders in {sql!r}")
    return sa.text(text), {f"p{i}": v for i, v in enumerate(params)}


class Connection:
    """One transaction: ``execute`` takes the store's ``?``-style SQL on either database."""

    def __init__(self, conn: sa.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sa.CursorResult[Any]:
        return self._conn.execute(*_named(sql, params))


class MLOpsStore:
    """``target`` is a SQLite file path or a SQLAlchemy URL (a PostgreSQL database)."""

    def __init__(self, target: Path | str) -> None:
        self.path: Path | None = None
        if isinstance(target, Path):
            target.parent.mkdir(parents=True, exist_ok=True)
            self.path = target
            target = f"sqlite:///{target.as_posix()}"
        self.url = target
        self._lock = threading.Lock()
        sqlite = target.startswith("sqlite")
        self.engine = sa.create_engine(
            target, connect_args={"check_same_thread": False, "timeout": 30} if sqlite else {}
        )
        if sqlite:
            sa.event.listen(self.engine, "connect", _sqlite_pragmas)
        with self.engine.begin() as conn:
            if not sqlite:
                conn.execute(sa.text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK})
            serial = "INTEGER PRIMARY KEY AUTOINCREMENT" if sqlite else "BIGSERIAL PRIMARY KEY"
            for statement in _TABLES.format(serial=serial).split(";"):
                if statement.strip():
                    conn.execute(sa.text(statement))
            for statement in _SQLITE_GUARD if sqlite else _POSTGRES_GUARD:
                conn.execute(sa.text(statement))

    def close(self) -> None:
        self.engine.dispose()

    @contextmanager
    def tx(self) -> Generator[Connection]:
        with self._lock, self.engine.begin() as conn:
            yield Connection(conn)

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sa.RowMapping]:
        with self._lock, self.engine.connect() as conn:
            return list(conn.execute(*_named(sql, params)).mappings().all())


def _sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)
