"""Control-plane API over one platform data directory.

Read endpoints need the viewer role, recovery submission/approval/execution the operator role, and
the emergency stop the admin role. Detection runs on demand over the stored metrics with the same
engine the evaluation uses.
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from datasentinel import __version__
from datasentinel.api.security import Caller, KeyRing, RateLimiter, Role, require
from datasentinel.core.clock import SystemClock
from datasentinel.core.config import Settings
from datasentinel.core.metrics import Telemetry
from datasentinel.detection import PRIMARY_DETECTORS, AlertEngine, load_series
from datasentinel.eventlog import SqliteEventLog
from datasentinel.incidents import group_alerts
from datasentinel.lakehouse import Lakehouse
from datasentinel.lineage.graph import observed_lineage
from datasentinel.observability import assess_health
from datasentinel.orchestration import Orchestrator
from datasentinel.pipelines.dag import CONSUMERS, build_enterprise_dag
from datasentinel.pipelines.silver import CONTRACTS_DIR
from datasentinel.quality import QualityChecks, QualityRules
from datasentinel.rca import rank_root_causes
from datasentinel.recovery.operations import OPERATIONS, RecoveryContext
from datasentinel.recovery.plan import RecoveryPlan
from datasentinel.recovery.service import RecoveryService
from datasentinel.storage import OperationalStore


class Platform:
    """Handles on one data directory, opened lazily and shared by requests."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = OperationalStore(settings.operational_db_url)
        self._lock = threading.Lock()
        self._recovery: RecoveryService | None = None
        self._lakehouse: Lakehouse | None = None
        self._event_log: SqliteEventLog | None = None

    @property
    def lakehouse(self) -> Lakehouse:
        if self._lakehouse is None:
            self._lakehouse = Lakehouse(self.settings.catalog_uri, self.settings.warehouse_path)
        return self._lakehouse

    def recovery(self) -> RecoveryService:
        with self._lock:
            if self._recovery is None:
                self._event_log = SqliteEventLog(self.settings.event_log_path)
                clock = SystemClock()
                pipelines = build_enterprise_dag(self._event_log, self.lakehouse, self.store, clock)
                ctx = RecoveryContext(
                    self.lakehouse,
                    self._event_log,
                    self.store,
                    Orchestrator(self.store, clock),
                    pipelines.dag,
                    clock,
                )
                quality = QualityChecks(
                    self.lakehouse, QualityRules.load(CONTRACTS_DIR.parent / "rules.yaml")
                )
                self._recovery = RecoveryService(ctx, quality=quality)
            return self._recovery

    def close(self) -> None:
        if self._event_log is not None:
            self._event_log.close()
        if self._lakehouse is not None:
            self._lakehouse.close()
        self.store.close()


class Approval(BaseModel):
    approver: str


def create_app(
    settings: Settings,
    *,
    keys: KeyRing | None = None,
    per_minute: int = 120,
    dashboard_dir: Path | None = None,
) -> FastAPI:
    ring = keys or KeyRing.from_env()
    limiter = RateLimiter(per_minute)
    platform = Platform(settings)
    telemetry = Telemetry()
    viewer, operator, admin = (require(r, ring, limiter) for r in (Role.VIEWER, Role.OPERATOR, Role.ADMIN))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        platform.close()

    app = FastAPI(title="DataSentinel", version=__version__, lifespan=lifespan)
    app.state.platform = platform

    _register_reads(app, platform, settings, telemetry, viewer)
    _register_recovery(app, platform, telemetry, viewer, operator, admin)
    if dashboard_dir is not None and (dashboard_dir / "index.html").exists():
        # Mounted last so every /api route takes precedence over static files.
        app.mount("/", StaticFiles(directory=dashboard_dir, html=True), name="dashboard")
    return app


def _register_reads(
    app: FastAPI, platform: Platform, settings: Settings, telemetry: Telemetry, viewer: Any
) -> None:
    requests_total = telemetry.counter("api_requests_total", "API requests", ("endpoint",))

    @app.get("/api/version")
    def version() -> dict[str, str]:
        return {"version": __version__, "profile": settings.profile.value}

    @app.get("/metrics")
    def prometheus() -> Response:
        return Response(telemetry.exposition(), media_type="text/plain; version=0.0.4")

    @app.get("/api/health", dependencies=[viewer])
    def health() -> list[dict[str, Any]]:
        requests_total.labels(endpoint="health").inc()
        points = platform.store.metrics(since=None)
        if not points:
            return []
        at = points[-1].ts
        return [
            {
                "entity": node.entity,
                "status": node.status.value,
                "derived_score": node.score,
                "signals": [s.__dict__ | {"status": s.status.value} for s in node.signals],
                "measured_at": at.isoformat(),
            }
            for node in assess_health(platform.store, at)
        ]

    @app.get("/api/series", dependencies=[viewer])
    def series(entity: str, metric: str, since: datetime | None = None) -> list[dict[str, Any]]:
        requests_total.labels(endpoint="series").inc()
        return [
            {"ts": p.ts.isoformat(), "value": p.value} for p in platform.store.metrics(entity, metric, since)
        ]

    @app.get("/api/lineage", dependencies=[viewer])
    def lineage() -> dict[str, Any]:
        requests_total.labels(endpoint="lineage").inc()
        graph = observed_lineage(platform.store.runs(), CONSUMERS).graph
        return {
            "nodes": [{"id": n, "kind": d.get("kind")} for n, d in graph.nodes(data=True)],
            "edges": [
                {"source": u, "target": v, "provenance": d.get("source")}
                for u, v, d in graph.edges(data=True)
            ],
        }

    @app.get("/api/runs", dependencies=[viewer])
    def runs(task_id: str | None = None, limit: int = Query(default=200, le=5000)) -> list[dict[str, Any]]:
        requests_total.labels(endpoint="runs").inc()
        rows = platform.store.runs(task_id=task_id)[-limit:]
        return [r.model_dump(mode="json") | {"duration_s": r.duration_s} for r in rows]

    @app.get("/api/incidents", dependencies=[viewer])
    def incidents(calibration_days: int = Query(default=14, ge=1, le=60)) -> list[dict[str, Any]]:
        requests_total.labels(endpoint="incidents").inc()
        loaded = load_series(platform.store)
        if not loaded:
            return []
        calibration_end = loaded[0].index[0].to_pydatetime() + timedelta(days=calibration_days)
        engine = AlertEngine(PRIMARY_DETECTORS, calibration_end=calibration_end)
        scored = engine.score(loaded)
        engine.fit(scored)
        graph = observed_lineage(platform.store.runs(), CONSUMERS)
        out = []
        for incident in group_alerts(engine.alerts(scored), graph):
            out.append(
                {
                    "incident_id": incident.incident_id,
                    "start": incident.start.isoformat(),
                    "end": incident.end.isoformat(),
                    "entities": sorted(incident.entities),
                    "alerts": [a.model_dump(mode="json") for a in incident.alerts[:50]],
                    "hypotheses": [h.__dict__ for h in rank_root_causes(incident, graph, "evidence")[:3]],
                }
            )
        return out


def _register_recovery(
    app: FastAPI, platform: Platform, telemetry: Telemetry, viewer: Any, operator: Any, admin: Any
) -> None:
    requests_total = telemetry.counter("api_requests_total", "API requests", ("endpoint",))

    @app.get("/api/recovery/operations", dependencies=[viewer])
    def operations() -> list[dict[str, Any]]:
        return [
            {
                "name": o.name,
                "default_level": int(o.default_level),
                "description": o.description,
                "params": o.params.model_json_schema(),
            }
            for o in OPERATIONS.values()
        ]

    @app.post("/api/recovery/plans", dependencies=[operator])
    def submit(plan: RecoveryPlan) -> dict[str, Any]:
        requests_total.labels(endpoint="submit").inc()
        try:
            sub = platform.recovery().submit(plan)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {
            "plan_id": plan.plan_id,
            "status": sub.status.value,
            "level": None if sub.level is None else int(sub.level),
            "reasons": sub.reasons,
        }

    @app.post("/api/recovery/plans/{plan_id}/approve")
    def approve(plan_id: str, body: Approval, caller: Caller = operator) -> dict[str, Any]:
        try:
            sub = platform.recovery().approve(plan_id, f"{body.approver} ({caller.identity})")
        except (KeyError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"plan_id": plan_id, "status": sub.status.value}

    @app.post("/api/recovery/plans/{plan_id}/execute", dependencies=[operator])
    def execute(plan_id: str) -> dict[str, Any]:
        try:
            result = platform.recovery().execute(plan_id)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        return {
            "plan_id": plan_id,
            "status": result.status.value,
            "error": result.error,
            "checks": [c.detail for c in result.checks],
        }

    @app.post("/api/recovery/emergency-stop", dependencies=[admin])
    def emergency_stop() -> dict[str, str]:
        platform.recovery().emergency_stop("api-admin")
        return {"status": "stopped"}

    @app.get("/api/audit", dependencies=[viewer])
    def audit(plan_id: str | None = None) -> list[dict[str, Any]]:
        return [e | {"ts": e["ts"].isoformat()} for e in platform.store.audit_entries(plan_id)]


def app_from_env() -> FastAPI:  # pragma: no cover - uvicorn entry point
    return create_app(Settings())
