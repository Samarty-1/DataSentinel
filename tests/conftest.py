from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from datasentinel.core.clock import SimulatedClock
from datasentinel.core.config import Settings
from datasentinel.eventlog import SqliteEventLog
from datasentinel.lakehouse import Lakehouse
from datasentinel.storage import OperationalStore

T0 = datetime(2026, 1, 5, tzinfo=UTC)  # a Monday


@pytest.fixture(autouse=True, scope="session")
def _hermetic_settings() -> Iterator[None]:
    """Tests see the development profile unless they configure another one explicitly.

    ``Settings`` reads ``DS_*`` variables and ``.env``. Without this, exporting e.g.
    ``DS_KAFKA_BOOTSTRAP`` in the shell silently moved every test onto one shared, unprefixed Kafka
    namespace. ``DS_TEST_*`` variables (which point the live-infrastructure tests at the Compose
    stack) are kept. Session scope, so it applies before any module-scoped fixture builds a
    ``Settings``.
    """
    with pytest.MonkeyPatch.context() as patch:
        for name in list(os.environ):
            if name.upper().startswith("DS_") and not name.upper().startswith("DS_TEST_"):
                patch.delenv(name)
        patch.setitem(Settings.model_config, "env_file", None)
        yield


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
