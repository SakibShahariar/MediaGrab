"""Tests for progress ETA formatting."""

import pytest

from mediagrab.formatting import format_eta


@pytest.mark.parametrize(("seconds", "expected"), [(0, "0s remaining"), (59.9, "59s remaining"), (60, "1m 00s remaining"), (125, "2m 05s remaining"), (3600, "1h 00m remaining"), (90061, "1d 1h remaining")])
def test_format_eta(seconds: float, expected: str) -> None:
    assert format_eta(seconds) == expected


@pytest.mark.parametrize("seconds", [None, -1, float("nan"), float("inf")])
def test_unavailable_eta_returns_none(seconds: float | None) -> None:
    assert format_eta(seconds) is None


@pytest.mark.parametrize(("active", "speed", "expected"), [
    (0, 0, "Idle"),
    (1, 512, "1 active · 512.0 B/s"),
    (2, 2 * 1024 * 1024, "2 active · 2.0 MB/s"),
])
def test_format_queue_summary(active: int, speed: float, expected: str) -> None:
    from mediagrab.formatting import format_queue_summary
    assert format_queue_summary(active, speed) == expected
