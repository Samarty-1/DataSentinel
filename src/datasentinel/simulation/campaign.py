"""Run a fault campaign end to end: simulation + chaos engine + ground truth."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from datasentinel.core.config import Settings
from datasentinel.simulation.chaos import ChaosEngine
from datasentinel.simulation.enterprise import EnterpriseConfig
from datasentinel.simulation.ground_truth import GroundTruthStore
from datasentinel.simulation.runner import Simulation
from datasentinel.simulation.scenarios import CampaignPlan, plan_campaign


@dataclass(frozen=True)
class CampaignSpec:
    name: str
    seed: int
    incidents: int = 26
    combined_rate: float = 0.0
    warmup_days: int = 14
    kinds: tuple[str, ...] | None = None  # None: every kind except the held-out-only ones
    tail_hours: int = 24
    duration_hours: tuple[float, float] = (2, 8)
    gap_hours: tuple[float, float] = (30, 54)
    online_recovery: bool = False


def run_campaign(
    spec: CampaignSpec,
    settings: Settings,
    truth_path: Path,
    config: EnterpriseConfig,
    on_day: Callable[[int, Simulation], None] | None = None,
    *,
    declare_peaks: bool = True,
) -> CampaignPlan:
    if truth_path.resolve().is_relative_to(settings.data_dir.resolve()):
        raise ValueError("the ground-truth store must live outside the operational data directory")
    sim = Simulation(settings, config)
    truth = GroundTruthStore(truth_path)
    try:
        plan = plan_campaign(
            spec.name,
            spec.seed,
            config.start,
            warmup=timedelta(days=spec.warmup_days),
            incidents=spec.incidents,
            combined_rate=spec.combined_rate,
            lakehouse=sim.lakehouse,
            ingestion=sim.pipelines.ingestion,
            kinds=spec.kinds,
            duration_hours=spec.duration_hours,
            gap_hours=spec.gap_hours,
        )
        held_out = [f.fault_id for f in plan.faults] if spec.combined_rate > 0 else []
        engine = ChaosEngine(plan.faults, spec.name, held_out=held_out)
        engine.record(truth, sim.declared_lineage())
        sim.enterprise.transforms.append(engine.transform)
        sim.orchestrator.hooks.append(engine)
        observer = None
        if spec.online_recovery:
            from datasentinel.simulation.online_recovery import OnlineRecovery  # noqa: PLC0415

            observer = OnlineRecovery(
                sim, config.start + timedelta(days=spec.warmup_days), declare_peaks=declare_peaks
            )
        end = plan.end + timedelta(hours=spec.tail_hours)
        day = 0
        while sim.hour < end:
            hours = min(24, int((end - sim.hour) / timedelta(hours=1)))
            if observer is None:
                sim.run(hours)
            else:
                sim.run(hours, on_hour=observer.observe)
            day += 1
            if on_day is not None:
                on_day(day, sim)
        return plan
    finally:
        sim.close()
        truth.close()
