"""Operational store on SQLAlchemy Core.

The development profile uses SQLite; the same tables work on PostgreSQL. Tables are added by the
phases that need them; this module owns them so there is one schema definition.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from datasentinel.contracts import MetricPoint, RunStatus, TaskRun
from datasentinel.core.clock import ensure_utc

metadata = sa.MetaData()

task_runs = sa.Table(
    "task_runs",
    metadata,
    sa.Column("run_id", sa.String(64), primary_key=True),
    sa.Column("dag_id", sa.String(128), nullable=False),
    sa.Column("task_id", sa.String(128), nullable=False),
    sa.Column("interval_start", sa.DateTime(timezone=True), nullable=False),
    sa.Column("interval_end", sa.DateTime(timezone=True), nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("status", sa.String(32), nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("rows_in", sa.BigInteger, nullable=False),
    sa.Column("rows_out", sa.BigInteger, nullable=False),
    sa.Column("inputs", sa.Text, nullable=False),
    sa.Column("outputs", sa.Text, nullable=False),
    sa.Column("error", sa.Text),
    sa.Index("task_runs_task_interval", "dag_id", "task_id", "interval_start"),
)

checkpoints = sa.Table(
    "checkpoints",
    metadata,
    sa.Column("name", sa.String(256), primary_key=True),
    sa.Column("value", sa.Text, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

metric_points = sa.Table(
    "metric_points",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("entity", sa.String(256), nullable=False),
    sa.Column("metric", sa.String(256), nullable=False),
    sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
    sa.Column("value", sa.Float, nullable=False),
    sa.Column("labels", sa.Text, nullable=False),
    sa.Index("metric_points_series", "entity", "metric", "ts"),
)


recovery_plans = sa.Table(
    "recovery_plans",
    metadata,
    sa.Column("plan_id", sa.String(64), primary_key=True),
    sa.Column("incident_id", sa.String(64), nullable=False),
    sa.Column("status", sa.String(32), nullable=False),
    sa.Column("level", sa.Integer),
    sa.Column("plan", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

recovery_steps = sa.Table(
    "recovery_steps",
    metadata,
    sa.Column("idempotency_key", sa.String(128), primary_key=True),
    sa.Column("plan_id", sa.String(64), nullable=False),
    sa.Column("step_index", sa.Integer, nullable=False),
    sa.Column("status", sa.String(32), nullable=False),
    sa.Column("inverse", sa.Text),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

leases = sa.Table(
    "leases",
    metadata,
    sa.Column("target", sa.String(256), primary_key=True),
    sa.Column("plan_id", sa.String(64), nullable=False),
    sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
)

audit_log = sa.Table(
    "audit_log",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
    sa.Column("actor", sa.String(128), nullable=False),
    sa.Column("action", sa.String(64), nullable=False),
    sa.Column("plan_id", sa.String(64)),
    sa.Column("details", sa.Text, nullable=False),
)


def _aware(value: datetime) -> datetime:
    # SQLite returns naive datetimes; everything stored is UTC.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class OperationalStore:
    def __init__(self, url: str) -> None:
        if url.startswith("sqlite:///") and not url.endswith(":memory:"):
            Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        self.engine = sa.create_engine(url)
        if self.engine.dialect.name == "sqlite":
            with self.engine.begin() as conn:
                conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        metadata.create_all(self.engine)

    def close(self) -> None:
        self.engine.dispose()

    # task runs -------------------------------------------------------------------------------

    def record_run(self, run: TaskRun) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                task_runs.insert().values(
                    run_id=run.run_id,
                    dag_id=run.dag_id,
                    task_id=run.task_id,
                    interval_start=run.interval_start,
                    interval_end=run.interval_end,
                    attempt=run.attempt,
                    status=run.status.value,
                    started_at=run.started_at,
                    ended_at=run.ended_at,
                    rows_in=run.rows_in,
                    rows_out=run.rows_out,
                    inputs=json.dumps(list(run.inputs)),
                    outputs=json.dumps(list(run.outputs)),
                    error=run.error,
                )
            )

    def count_runs(self) -> int:
        with self.engine.connect() as conn:
            return int(conn.execute(sa.select(sa.func.count()).select_from(task_runs)).scalar_one())

    def runs(
        self, dag_id: str | None = None, task_id: str | None = None, since: datetime | None = None
    ) -> list[TaskRun]:
        query = sa.select(task_runs).order_by(task_runs.c.interval_start, task_runs.c.started_at)
        if dag_id is not None:
            query = query.where(task_runs.c.dag_id == dag_id)
        if task_id is not None:
            query = query.where(task_runs.c.task_id == task_id)
        if since is not None:
            query = query.where(task_runs.c.interval_start >= ensure_utc(since))
        with self.engine.connect() as conn:
            rows = conn.execute(query).mappings().all()
        return [
            TaskRun(
                run_id=r["run_id"],
                dag_id=r["dag_id"],
                task_id=r["task_id"],
                interval_start=_aware(r["interval_start"]),
                interval_end=_aware(r["interval_end"]),
                attempt=r["attempt"],
                status=RunStatus(r["status"]),
                started_at=_aware(r["started_at"]),
                ended_at=_aware(r["ended_at"]),
                rows_in=r["rows_in"],
                rows_out=r["rows_out"],
                inputs=tuple(json.loads(r["inputs"])),
                outputs=tuple(json.loads(r["outputs"])),
                error=r["error"],
            )
            for r in rows
        ]

    # checkpoints -----------------------------------------------------------------------------

    def get_checkpoint(self, name: str) -> Any | None:
        with self.engine.connect() as conn:
            value = conn.execute(sa.select(checkpoints.c.value).where(checkpoints.c.name == name)).scalar()
        return None if value is None else json.loads(value)

    def set_checkpoint(self, name: str, value: Any, at: datetime) -> None:
        payload = json.dumps(value, sort_keys=True)
        with self.engine.begin() as conn:
            updated = conn.execute(
                checkpoints.update()
                .where(checkpoints.c.name == name)
                .values(value=payload, updated_at=ensure_utc(at))
            ).rowcount
            if not updated:
                conn.execute(checkpoints.insert().values(name=name, value=payload, updated_at=ensure_utc(at)))

    # metrics ---------------------------------------------------------------------------------

    def record_metrics(self, points: Iterable[MetricPoint]) -> int:
        rows = [
            {
                "entity": p.entity,
                "metric": p.metric,
                "ts": p.ts,
                "value": p.value,
                "labels": json.dumps(p.labels, sort_keys=True),
            }
            for p in points
        ]
        if rows:
            with self.engine.begin() as conn:
                conn.execute(metric_points.insert(), rows)
        return len(rows)

    def metrics(
        self,
        entity: str | None = None,
        metric: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[MetricPoint]:
        query = sa.select(metric_points).order_by(metric_points.c.ts, metric_points.c.id)
        if entity is not None:
            query = query.where(metric_points.c.entity == entity)
        if metric is not None:
            query = query.where(metric_points.c.metric == metric)
        if since is not None:
            query = query.where(metric_points.c.ts >= ensure_utc(since))
        if until is not None:
            query = query.where(metric_points.c.ts < ensure_utc(until))
        with self.engine.connect() as conn:
            rows = conn.execute(query).mappings().all()
        return [
            MetricPoint(
                entity=r["entity"],
                metric=r["metric"],
                ts=_aware(r["ts"]),
                value=r["value"],
                labels=json.loads(r["labels"]),
            )
            for r in rows
        ]

    def series_keys(self) -> Sequence[tuple[str, str]]:
        query = sa.select(metric_points.c.entity, metric_points.c.metric).distinct()
        with self.engine.connect() as conn:
            return [(e, m) for e, m in conn.execute(query).all()]

    # recovery --------------------------------------------------------------------------------

    def save_plan(
        self, plan_id: str, incident_id: str, status: str, level: int | None, plan: str, at: datetime
    ) -> None:
        with self.engine.begin() as conn:
            updated = conn.execute(
                recovery_plans.update()
                .where(recovery_plans.c.plan_id == plan_id)
                .values(status=status, level=level, plan=plan, updated_at=ensure_utc(at))
            ).rowcount
            if not updated:
                conn.execute(
                    recovery_plans.insert().values(
                        plan_id=plan_id,
                        incident_id=incident_id,
                        status=status,
                        level=level,
                        plan=plan,
                        created_at=ensure_utc(at),
                        updated_at=ensure_utc(at),
                    )
                )

    def plan_row(self, plan_id: str) -> dict[str, Any] | None:
        query = sa.select(recovery_plans).where(recovery_plans.c.plan_id == plan_id)
        with self.engine.connect() as conn:
            row = conn.execute(query).mappings().first()
        return dict(row) if row is not None else None

    def step_status(self, key: str) -> tuple[str, str | None] | None:
        query = sa.select(recovery_steps.c.status, recovery_steps.c.inverse).where(
            recovery_steps.c.idempotency_key == key
        )
        with self.engine.connect() as conn:
            row = conn.execute(query).first()
        return None if row is None else (str(row[0]), row[1])

    def set_step(
        self, key: str, plan_id: str, index: int, status: str, inverse: str | None, at: datetime
    ) -> None:
        with self.engine.begin() as conn:
            updated = conn.execute(
                recovery_steps.update()
                .where(recovery_steps.c.idempotency_key == key)
                .values(status=status, inverse=inverse, updated_at=ensure_utc(at))
            ).rowcount
            if not updated:
                conn.execute(
                    recovery_steps.insert().values(
                        idempotency_key=key,
                        plan_id=plan_id,
                        step_index=index,
                        status=status,
                        inverse=inverse,
                        updated_at=ensure_utc(at),
                    )
                )

    def acquire_lease(self, target: str, plan_id: str, at: datetime) -> bool:
        """One active plan per target; a plan may re-acquire its own lease."""
        with self.engine.begin() as conn:
            holder = conn.execute(sa.select(leases.c.plan_id).where(leases.c.target == target)).scalar()
            if holder is not None:
                return bool(holder == plan_id)
            conn.execute(leases.insert().values(target=target, plan_id=plan_id, acquired_at=ensure_utc(at)))
            return True

    def release_leases(self, plan_id: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(leases.delete().where(leases.c.plan_id == plan_id))

    def audit(
        self, actor: str, action: str, plan_id: str | None, details: dict[str, Any], at: datetime
    ) -> None:
        """Append-only: there is no update or delete for audit entries."""
        with self.engine.begin() as conn:
            conn.execute(
                audit_log.insert().values(
                    ts=ensure_utc(at),
                    actor=actor,
                    action=action,
                    plan_id=plan_id,
                    details=json.dumps(details, sort_keys=True, default=str),
                )
            )

    def audit_entries(self, plan_id: str | None = None) -> list[dict[str, Any]]:
        query = sa.select(audit_log).order_by(audit_log.c.id)
        if plan_id is not None:
            query = query.where(audit_log.c.plan_id == plan_id)
        with self.engine.connect() as conn:
            rows = conn.execute(query).mappings().all()
        return [dict(r) | {"details": json.loads(r["details"])} for r in rows]
