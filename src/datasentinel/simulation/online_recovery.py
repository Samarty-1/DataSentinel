"""Observe an hourly campaign and record proposals at their first visible incident."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import pandas as pd

from datasentinel.detection import (
    PRIMARY_BATCH_WEIGHTING,
    PRIMARY_DETECTORS,
    PRIMARY_INCIDENTS_PER_DAY,
    PRIMARY_THRESHOLD_MULTIPLIER,
    PRIMARY_VOLUME_DETECTORS,
    PRIMARY_VOLUME_OWN_THRESHOLDS,
    AlertEngine,
    primary_inhibitions,
)
from datasentinel.detection.calendar import PlannedEvent, apply_calendar, load_calendar
from datasentinel.detection.engine import load_series
from datasentinel.incidents import build_incidents
from datasentinel.lineage.graph import observed_lineage
from datasentinel.pipelines.dag import CONSUMERS
from datasentinel.rca import rank_root_causes
from datasentinel.recovery.planner import plan_recovery

if TYPE_CHECKING:
    from datasentinel.orchestration import DagRunResult
    from datasentinel.simulation.runner import Simulation

PLAN_LOG = "recovery-plans.jsonl"


class OnlineRecovery:
    def __init__(self, sim: Simulation, calibration_end: datetime, *, declare_peaks: bool) -> None:
        self.sim = sim
        self.calibration_end = calibration_end
        self.log = sim.settings.data_dir / PLAN_LOG
        self.log.touch(exist_ok=False)
        self.events = (
            tuple(PlannedEvent(p.start, p.end, p.multiplier, "planned sale") for p in sim.config.peaks)
            if sim.config.peaks and declare_peaks
            else load_calendar(sim.settings.data_dir)
        )
        self.engine = AlertEngine(
            PRIMARY_DETECTORS,
            calibration_end=calibration_end,
            incidents_per_day=PRIMARY_INCIDENTS_PER_DAY,
            threshold_multiplier=PRIMARY_THRESHOLD_MULTIPLIER,
            batch_weighting=PRIMARY_BATCH_WEIGHTING,
            inhibitions=primary_inhibitions(),
            volume_detectors=PRIMARY_VOLUME_DETECTORS,
            volume_own_thresholds=PRIMARY_VOLUME_OWN_THRESHOLDS,
        )
        self.planned_alerts: set[str] = set()

    def observe(self, _: DagRunResult) -> None:
        # The simulation advances the hour after all its tasks and metrics have been recorded.
        at = self.sim.hour
        if at < self.calibration_end:
            return
        # OperationalStore's upper bound is exclusive. Include the point stamped at this hour.
        series = apply_calendar(
            load_series(self.sim.store, until=at + timedelta(microseconds=1)), self.events
        )
        if not series:
            return
        scored = self.engine.score(series)
        if not self.engine.calibrations:
            self.engine.fit(scored)
        alerts = self.engine.alerts(scored)
        lineage = observed_lineage(self.sim.store.runs(), CONSUMERS)
        _raised, incidents = build_incidents(alerts, lineage)
        polled = {
            s.entity: pd.Series(s.values, index=s.index) for s in series if s.metric == "records_polled"
        }

        def source_rows(topic: str) -> pd.Series[float] | None:
            return next(
                (polled[entity] for entity in sorted(lineage.downstream(topic)) if entity in polled), None
            )

        for incident in incidents:
            seen = {alert.alert_id for alert in incident.alerts}
            if seen & self.planned_alerts:
                # Grouping can give an incident a new ID when another entity joins it.
                self.planned_alerts.update(seen)
                continue
            if incident.end != at:
                continue
            hypotheses = rank_root_causes(incident, lineage)
            plan = plan_recovery(
                incident, hypotheses, lineage, self.sim.lakehouse, self.sim.pipelines.dag, at, source_rows
            )
            with self.log.open("a", encoding="utf-8") as output:
                output.write(
                    json.dumps({"proposed_at": at.isoformat(), "plan": plan.model_dump(mode="json")}) + "\n"
                )
            self.planned_alerts.update(seen)
