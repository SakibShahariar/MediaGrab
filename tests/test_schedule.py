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


@pytest.mark.parametrize(
    ("persisted_state", "candidate", "start_at", "expected"),
    [
        ("Paused", False, None, "Paused"),
        ("Failed", False, None, "Failed"),
        ("Cancelled", False, None, "Cancelled"),
        ("Interrupted", False, None, "Interrupted"),
        ("Scheduled", False, "2099-12-01 09:30", "Scheduled"),
        ("Interrupted", False, "2099-12-01 09:30", "Scheduled"),
        ("Interrupted", False, "2000-01-01 09:30", "Interrupted"),
        (None, False, "2099-12-01 09:30", "Scheduled"),
        (None, False, None, "Interrupted"),
        ("Failed", True, None, "Detected"),
    ],
)
def test_restored_queue_state(
    persisted_state: str | None, candidate: bool, start_at: str | None, expected: str
) -> None:
    from mediagrab.schedule import restored_queue_state

    assert restored_queue_state(
        persisted_state, candidate=candidate, start_at=start_at
    ) == expected


@pytest.mark.parametrize(
    ("state", "already_recorded", "expected"),
    [
        ("Interrupted", False, True),
        ("Interrupted", True, False),
        ("Paused", False, False),
        ("Failed", False, False),
        ("Cancelled", False, False),
        ("Scheduled", False, False),
        ("Detected", False, False),
    ],
)
def test_interrupted_history_is_recorded_only_once_for_interrupted_work(
    state: str, already_recorded: bool, expected: bool
) -> None:
    from mediagrab.schedule import should_record_interrupted_history

    assert should_record_interrupted_history(state, already_recorded) is expected
