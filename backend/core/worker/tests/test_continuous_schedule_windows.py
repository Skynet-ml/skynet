"""Verify that named time zones load on Windows, which has no zone files of its own."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from core.platform_compat import IS_WINDOWS
from core.worker.continuous_schedule import ScheduleRule, next_runs


@pytest.mark.windows
@pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
@pytest.mark.parametrize(
    ("zone", "hour"),
    [("Asia/Jerusalem", 7), ("Europe/Berlin", 8), ("America/New_York", 14)],
)
def test_a_daily_rule_runs_at_the_local_time_of_its_zone(zone: str, hour: int) -> None:
    """A 09:00 rule gives the matching UTC time in winter.

    Args:
        zone: The IANA zone name of the rule.
        hour: The UTC hour of 09:00 in that zone.
    """
    rule = ScheduleRule(frequency="daily", time="09:00", timezone=zone)

    assert next_runs(rule, datetime(2026, 1, 5, tzinfo=UTC), count=1) == [datetime(2026, 1, 5, hour, tzinfo=UTC)]
