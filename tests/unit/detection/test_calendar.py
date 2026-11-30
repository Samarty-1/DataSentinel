from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from datasentinel.detection.calendar import (
    PlannedEvent,
    apply_calendar,
    load_calendar,
    save_calendar,
    traffic_factor,
)
from datasentinel.detection.engine import Series
from tests.conftest import T0

INDEX = pd.date_range(T0, periods=12, freq="h")
SALE = PlannedEvent(T0 + timedelta(hours=3), T0 + timedelta(hours=6), 3.0, "sale")


def test_factor_covers_the_event_and_the_hour_its_metrics_are_stamped() -> None:
    factor = traffic_factor(INDEX, [SALE])
    # Metrics stamped after 03:00 up to an hour past the end (07:00) carry the event's traffic.
    assert factor.tolist() == [1, 1, 1, 1, 3, 3, 3, 3, 1, 1, 1, 1]


def test_only_volume_series_are_read_against_the_calendar() -> None:
    rows = Series("bronze.orders_raw", "records_polled", INDEX, np.full(12, 300.0))
    nulls = Series("silver.orders", "profile.null_rate.amount", INDEX, np.full(12, 0.3))
    adjusted_rows, adjusted_nulls = apply_calendar([rows, nulls], [SALE])
    assert adjusted_rows.values[5] == 100.0
    assert adjusted_rows.values[0] == 300.0
    assert adjusted_nulls is nulls


def test_no_calendar_changes_nothing(tmp_path) -> None:  # type: ignore[no-untyped-def]
    rows = Series("bronze.orders_raw", "records_polled", INDEX, np.full(12, 300.0))
    assert load_calendar(tmp_path) == ()
    assert apply_calendar([rows], load_calendar(tmp_path))[0] is rows


def test_calendar_round_trips(tmp_path) -> None:  # type: ignore[no-untyped-def]
    save_calendar(tmp_path / "calendar.json", [SALE])
    assert load_calendar(tmp_path) == (SALE,)


def test_events_must_make_sense() -> None:
    with pytest.raises(ValueError, match="multiplier"):
        PlannedEvent(T0, T0 + timedelta(hours=1), 0.0)
    with pytest.raises(ValueError, match="end after"):
        PlannedEvent(T0, T0, 2.0)
