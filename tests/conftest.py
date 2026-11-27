from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from datasentinel.core.clock import SimulatedClock
from datasentinel.eventlog import SqliteEventLog
from datasentinel.lakehouse import Lakehouse
from datasentinel.storage import OperationalStore

T0 = datetime(2026, 1, 5, tzinfo=UTC)  # a Monday


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(T0)


@pytest.fixture
def lakehouse(tmp_path: Path) -> Iterator[Lakehouse]:
    lake = Lakehouse(f"sqlite:///{(tmp_path / 'catalog.db').as_posix()}", tmp_path / "warehouse")
    yield lake
    lake.close()


@pytest.fixture
def event_log(tmp_path: Path) -> Iterator[SqliteEventLog]:
    log = SqliteEventLog(tmp_path / "log.db")
    yield log
    log.close()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[OperationalStore]:
    ops = OperationalStore(f"sqlite:///{(tmp_path / 'ops.db').as_posix()}")
    yield ops
    ops.close()
