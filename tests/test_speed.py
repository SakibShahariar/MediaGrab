"""Focused tests for stable recent-throughput estimation."""

import pytest

from mediagrab.downloader import _TransferRate


def test_transfer_rate_warms_up_before_showing_a_short_read_spike() -> None:
    meter = _TransferRate(started=0.0)

    assert meter.update(1_000, 0.1) == 0.0
    assert meter.update(4_000, 0.3) == 0.0
    assert meter.update(6_000, 0.6) == pytest.approx(10_000)


def test_transfer_rate_smooths_bursty_reads_but_tracks_sustained_speed() -> None:
    meter = _TransferRate(started=0.0)
    assert meter.update(6_000, 0.6) == pytest.approx(10_000)

    # One unusually large read should not make the displayed rate jump to the
    # instantaneous 100 KB/s burst rate.
    burst = meter.update(21_000, 0.75)
    assert 10_000 < burst < 30_000

    # Alternating fast and idle intervals are damped instead of displayed
    # directly as repeated peaks and drops.
    after_idle = meter.update(21_000, 0.9)
    assert after_idle < burst
    assert after_idle > 10_000

    # A sustained higher rate is still reflected over a few seconds.
    for index in range(1, 21):
        meter.update(21_000 + index * 12_000, 0.9 + index * 0.15)
    assert meter.rate > 60_000


def test_transfer_rate_excludes_bytes_already_present_when_resuming() -> None:
    meter = _TransferRate(started=5.0, initial_bytes=8_000_000)

    assert meter.update(8_500_000, 6.0) == pytest.approx(500_000)


def test_transfer_rate_handles_non_advancing_clock_without_division_by_zero() -> None:
    meter = _TransferRate(started=1.0)

    assert meter.update(100, 1.0) == 0.0
    assert meter.update(100, 1.1) == 0.0
    assert meter.update(100, 1.6) == pytest.approx(100 / 0.6)
