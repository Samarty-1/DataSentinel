"""Hidden record of every injected fault.

Lives in its own SQLite file whose path is chosen by the caller and never appears in operational
settings. Only ``simulation`` and ``evaluation`` may import this module (enforced by
``tests/architecture/test_boundaries.py``, threat T-07).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS faults (
    fault_id TEXT PRIMARY KEY,
    campaign TEXT NOT NULL,
    kind TEXT NOT NULL,
    root_cause TEXT NOT NULL,
    start_ts TEXT NOT NULL,
    end_ts TEXT NOT NULL,
    severity REAL NOT NULL,
    params TEXT NOT NULL,
    affected_nodes TEXT NOT NULL,
    affected_consumers TEXT NOT NULL,
    expected_symptoms TEXT NOT NULL,
    valid_recoveries TEXT NOT NULL,
    held_out INTEGER NOT NULL
)
"""


@dataclass(frozen=True)
class FaultRecord:
    fault_id: str
    campaign: str
    kind: str
    root_cause: str
    start: datetime
    end: datetime
    severity: float
    params: dict[str, Any]
    affected_nodes: tuple[str, ...]
    affected_consumers: tuple[str, ...]
    expected_symptoms: tuple[str, ...]
    valid_recoveries: tuple[str, ...]
    held_out: bool


class GroundTruthStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute(_SCHEMA)
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def record(self, fault: FaultRecord) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO faults VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    fault.fault_id,
                    fault.campaign,
                    fault.kind,
                    fault.root_cause,
                    fault.start.isoformat(),
                    fault.end.isoformat(),
                    fault.severity,
                    json.dumps(fault.params, sort_keys=True, default=str),
                    json.dumps(list(fault.affected_nodes)),
                    json.dumps(list(fault.affected_consumers)),
                    json.dumps(list(fault.expected_symptoms)),
                    json.dumps(list(fault.valid_recoveries)),
                    int(fault.held_out),
                ),
            )

    def faults(self, campaign: str | None = None) -> list[FaultRecord]:
        query = "SELECT * FROM faults"
        args: tuple[str, ...] = ()
        if campaign is not None:
            query += " WHERE campaign = ?"
            args = (campaign,)
        with self._lock:
            rows = self._conn.execute(query + " ORDER BY start_ts, fault_id", args).fetchall()
        return [
            FaultRecord(
                fault_id=r[0],
                campaign=r[1],
                kind=r[2],
                root_cause=r[3],
                start=datetime.fromisoformat(r[4]).astimezone(UTC),
                end=datetime.fromisoformat(r[5]).astimezone(UTC),
                severity=r[6],
                params=json.loads(r[7]),
                affected_nodes=tuple(json.loads(r[8])),
                affected_consumers=tuple(json.loads(r[9])),
                expected_symptoms=tuple(json.loads(r[10])),
                valid_recoveries=tuple(json.loads(r[11])),
                held_out=bool(r[12]),
            )
            for r in rows
        ]
