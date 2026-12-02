"""Parse and validate user-supplied download start times."""
from __future__ import annotations

from datetime import datetime


def parse_schedule(value: str) -> datetime | None:
    """Return a local datetime from 'YYYY-MM-DD HH:MM' or ISO 8601 input."""
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Use a date like 2026-12-01 09:30") from exc


def is_due(value: str | None) -> bool:
    """True when no schedule is set or its time has passed."""
    if not value:
        return True
    scheduled = parse_schedule(value)
    return scheduled <= datetime.now().astimezone() if scheduled.tzinfo else scheduled <= datetime.now()


def next_occurrence(value: str, repeat: str) -> str:
    """Return the next schedule timestamp for a repeat interval."""
    from datetime import timedelta
    scheduled = parse_schedule(value)
    if scheduled is None:
        raise ValueError("a schedule is required")
    if repeat == "daily":
        return (scheduled + timedelta(days=1)).isoformat(timespec="minutes")
    if repeat == "weekly":
        return (scheduled + timedelta(weeks=1)).isoformat(timespec="minutes")
    raise ValueError("repeat must be daily or weekly")
