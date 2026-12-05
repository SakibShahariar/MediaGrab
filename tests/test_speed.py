"""Focused tests for recent-throughput estimation."""

import pytest

from mediagrab.downloader import _TransferRate


def test_transfer_rate_tracks_current_throughput_instead_of_lifetime_average() -> None:
    meter = _TransferRate(started=0.0)

    assert meter.update(1_000, 0.1) == 10_000

    # A sudden increase is reflected on the next measurement rather than
    # being diluted by all bytes and time since the transfer originally began.
    faster = meter.update(11_000, 0.25)
    assert 10_000 < faster < 66_666
    for index in range(1, 8):
        faster = meter.update(11_000 + index * 10_000, 0.25 + index * 0.15)
    assert faster > 60_000


def test_transfer_rate_excludes_bytes_already_present_when_resuming() -> None:
    meter = _TransferRate(started=5.0, initial_bytes=8_000_000)

    assert meter.update(8_500_000, 6.0) == 500_000


def test_transfer_rate_handles_non_advancing_clock_without_division_by_zero() -> None:
    meter = _TransferRate(started=1.0)

    assert meter.update(100, 1.0) == 0.0
    assert meter.update(100, 1.1) == pytest.approx(1_000)
