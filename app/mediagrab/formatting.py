"""Formatting helpers for download progress and status display."""

from __future__ import annotations


def format_queue_summary(active: int, bytes_per_second: float) -> str:
    """Compact live summary shown beside the queue footer."""
    if active <= 0:
        return "Idle"
    amount = max(float(bytes_per_second), 0.0)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if amount < 1024 or unit == "GB/s":
            return f"{active} active · {amount:.1f} {unit}"
        amount /= 1024
    return f"{active} active"


def format_eta(seconds: float | None) -> str | None:
    if seconds is None or seconds < 0 or seconds != seconds or seconds == float("inf"):
        return None
    remaining = int(seconds)
    if remaining < 60:
        return f"{remaining}s remaining"
    minutes, seconds = divmod(remaining, 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02d}s remaining"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes:02d}m remaining"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h remaining"
