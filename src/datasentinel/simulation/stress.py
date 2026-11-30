"""Stress scenarios: the same fault campaign in different operating conditions.

Every held-out campaign so far runs the enterprise in one setting: 120 orders an hour growing 0.2 % a
day, 2 % of events naturally late, faults of 2-8 hours every 30-54 hours, three weeks of calibration.
A scenario changes one of those conditions, so a frozen system can be scored on how it holds up when
the world it was tuned in moves. Scenarios are for reporting, not tuning: a fix prompted by one is
checked on a fresh seed of the same scenario.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from datasentinel.simulation.enterprise import EnterpriseConfig, PeakEvent


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    # Overrides of EnterpriseConfig fields (peaks are built from ``peaks``).
    enterprise: dict[str, Any] = field(default_factory=dict)
    # (day offset from the start, duration in hours, traffic multiplier) of each sales peak.
    peaks: tuple[tuple[float, float, float], ...] = ()
    combined_rate: float | None = None
    duration_hours: tuple[float, float] | None = None
    gap_hours: tuple[float, float] | None = None
    # Fault-free days before the first fault; evaluation calibrates on the same number of days.
    calibration_days: int | None = None
    # Whether the business declares its sales peaks to the platform (a calendar in the data dir).
    declare_peaks: bool = True

    def enterprise_config(self, base: EnterpriseConfig) -> EnterpriseConfig:
        peaks = tuple(
            PeakEvent(
                base.start + timedelta(days=day),
                base.start + timedelta(days=day, hours=hours),
                multiplier,
            )
            for day, hours, multiplier in self.peaks
        )
        return replace(replace(base, **self.enterprise), peaks=peaks or base.peaks)


def _weekly_peaks(days: int = 120) -> tuple[tuple[float, float, float], ...]:
    # A 3x evening rush every Friday-like day, and a 5x all-day sale once a month.
    weekly = tuple((d + 0.75, 5.0, 3.0) for d in range(4, days, 7))
    monthly = tuple((float(d), 24.0, 5.0) for d in range(25, days, 30))
    return weekly + monthly


SCENARIOS: dict[str, Scenario] = {
    s.name: s
    for s in (
        Scenario("baseline", "the conditions every held-out campaign so far was run in"),
        Scenario(
            "low_traffic",
            "a quarter of the usual orders: sparse, noisy hourly counts",
            enterprise={"base_orders_per_hour": 30.0},
        ),
        Scenario("high_traffic", "four times the usual orders", enterprise={"base_orders_per_hour": 480.0}),
        Scenario(
            "sales_peaks",
            "weekly 3x rushes and a monthly 5x sale day, declared to the platform in advance",
            peaks=_weekly_peaks(),
        ),
        Scenario(
            "sales_peaks_undeclared",
            "the same sales peaks, without telling the platform when they are",
            peaks=_weekly_peaks(),
            declare_peaks=False,
        ),
        Scenario(
            "fast_growth",
            "orders grow 2 % a day (about 80 % a month) instead of 0.2 %",
            enterprise={"growth_per_day": 0.02},
        ),
        Scenario(
            "noisy_lateness",
            "15 % of events naturally late by 2-10 hours (2 % by 1-6 normally)",
            enterprise={"late_fraction": 0.15, "late_delay_hours": (2.0, 10.0)},
        ),
        Scenario("dense_overlap", "most faults share their window with a second fault", combined_rate=0.8),
        Scenario("short_faults", "faults of 1-2 hours", duration_hours=(1, 2)),
        Scenario("long_faults", "faults of 12-24 hours", duration_hours=(12, 24)),
        Scenario("packed_faults", "a fault every 8-16 hours instead of every 30-54", gap_hours=(8, 16)),
        Scenario("short_calibration", "one week of fault-free history instead of three", calibration_days=7),
    )
}
