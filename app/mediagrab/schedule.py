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
    """Return the first recurrence strictly after now, skipping missed intervals."""
    from datetime import timedelta
    scheduled = parse_schedule(value)
    if scheduled is None:
        raise ValueError("a schedule is required")
    if repeat == "daily":
        interval = timedelta(days=1)
    elif repeat == "weekly":
        interval = timedelta(weeks=1)
    else:
        raise ValueError("repeat must be daily or weekly")

    now = datetime.now(scheduled.tzinfo) if scheduled.tzinfo else datetime.now()
    elapsed_intervals = (now - scheduled) // interval
    occurrences = max(1, elapsed_intervals + 1)
    return (scheduled + interval * occurrences).isoformat(timespec="minutes")


def restored_queue_state(
    persisted_state: str | None, *, candidate: bool = False, start_at: str | None = None
) -> str:
    """Resolve a persisted row's display state after application restart."""
    if candidate:
        return "Detected"
    if persisted_state == "Scheduled" and start_at:
        return "Scheduled"
    if persisted_state in {"Paused", "Failed", "Cancelled"}:
        return persisted_state
    if persisted_state == "Interrupted":
        return "Scheduled" if start_at and not is_due(start_at) else "Interrupted"
    if start_at and persisted_state is None:
        return "Scheduled"
    return "Interrupted"


def should_record_interrupted_history(state: str, already_recorded: bool) -> bool:
    """Avoid duplicate history entries for outcomes already recorded before shutdown."""
    return state == "Interrupted" and not already_recorded
