"""Tests for download scheduling helpers."""
from datetime import datetime, timedelta

import pytest

from mediagrab.schedule import is_due, next_occurrence, parse_schedule


def test_parse_schedule_accepts_common_formats() -> None:
    assert parse_schedule("2026-12-01 09:30").year == 2026
    assert parse_schedule("2026-12-01T09:30:00+00:00").tzinfo is not None
    assert parse_schedule("  ") is None


def test_parse_schedule_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="date"):
        parse_schedule("tomorrow")


def test_is_due() -> None:
    assert is_due(None) is True
    assert is_due(str(datetime.now() - timedelta(days=1))) is True
    assert is_due(str(datetime.now() + timedelta(days=1))) is False


def test_next_occurrence_skips_multiple_missed_intervals() -> None:
    now = datetime.now().replace(second=0, microsecond=0)
    daily = (now - timedelta(days=5, hours=1)).isoformat(timespec="minutes")
    weekly = (now - timedelta(weeks=3, days=1)).isoformat(timespec="minutes")

    next_daily = parse_schedule(next_occurrence(daily, "daily"))
    next_weekly = parse_schedule(next_occurrence(weekly, "weekly"))
    current = datetime.now()

    assert next_daily is not None and current < next_daily <= current + timedelta(days=1)
    assert next_weekly is not None and current < next_weekly <= current + timedelta(weeks=1)
