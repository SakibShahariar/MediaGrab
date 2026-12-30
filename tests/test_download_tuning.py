from __future__ import annotations

import pytest

from mediagrab.download_tuning import AdaptiveConcurrencyController, HostConnectionTuner


def test_new_origin_starts_at_user_configured_limit() -> None:
    tuner = HostConnectionTuner()
    assert tuner.select("example.test:443", 8) == 8


def test_tuner_reuses_best_measured_count_without_speculative_probes() -> None:
    tuner = HostConnectionTuner(smoothing=1.0)
    host = "cdn.example.test:443"

    # First transfer establishes the configured ceiling as a baseline.
    assert tuner.select(host, 4) == 4
    tuner.observe(host, 4, 100.0)
    assert tuner.select(host, 4) == 4

    # A completed adaptive trial may report a better measured count.
    tuner.observe(host, 2, 160.0)
    assert tuner.select(host, 4) == 2

    # A later slower sample must not displace the proven best setting.
    tuner.observe(host, 1, 90.0)
    assert tuner.select(host, 4) == 2



def test_tuner_reports_reusable_measurement_within_current_limit() -> None:
    tuner = HostConnectionTuner()
    host = "cdn.example.test:443"

    assert tuner.has_measurement(host, 8) is False
    tuner.observe(host, 4, 100.0)
    assert tuner.has_measurement(host, 8) is True
    assert tuner.has_measurement(host, 4) is True
    assert tuner.has_measurement(host, 2) is False



def test_tuner_reuses_non_power_of_two_adaptive_result() -> None:
    tuner = HostConnectionTuner(smoothing=1.0)
    host = "cdn.example.test:443"

    tuner.observe(host, 3, 180.0)
    assert tuner.has_measurement(host, 8) is True
    assert tuner.select(host, 8) == 3
    assert tuner.select(host, 2) == 2


def test_tuner_never_exceeds_a_reduced_user_limit() -> None:
    tuner = HostConnectionTuner()
    host = "cdn.example.test:443"

    assert tuner.select(host, 16) == 16
    tuner.observe(host, 16, 500.0)
    assert tuner.select(host, 4) == 4
    tuner.observe(host, 4, 400.0)
    assert tuner.select(host, 4) == 4


def test_tuner_ignores_invalid_or_nonpositive_measurements() -> None:
    tuner = HostConnectionTuner()
    with pytest.raises(ValueError):
        tuner.select("", 4)
    with pytest.raises(ValueError):
        tuner.select("example.test", 0)
    with pytest.raises(ValueError):
        tuner.observe("example.test", 17, 100.0)

    tuner.observe("example.test", 4, 0.0)
    assert tuner.select("example.test", 4) == 4


def test_tuner_can_clear_learned_samples() -> None:
    tuner = HostConnectionTuner()
    tuner.observe("example.test", 4, 100.0)
    tuner.clear()
    assert tuner.select("example.test", 4) == 4


def test_origin_overload_temporarily_limits_followup_transfers() -> None:
    import time

    tuner = HostConnectionTuner()
    host = "cdn.example.test:443"
    tuner.observe(host, 4, 1_000_000)
    assert tuner.select(host, 4) == 4

    tuner.report_overload(host, cooldown=0.05)
    assert tuner.select(host, 4) == 1
    time.sleep(0.06)
    assert tuner.select(host, 4) == 4


def test_origin_overload_extends_existing_cooldown() -> None:
    tuner = HostConnectionTuner()
    host = "cdn.example.test:443"
    tuner.report_overload(host, cooldown=1.0)
    tuner.report_overload(host, cooldown=2.0)
    assert tuner.select(host, 8) == 1


def test_origin_overload_rejects_invalid_cooldown() -> None:
    tuner = HostConnectionTuner()
    with pytest.raises(ValueError):
        tuner.report_overload("cdn.example.test", cooldown=0)
    with pytest.raises(ValueError):
        tuner.report_overload("cdn.example.test", cooldown=float("inf"))



def test_adaptive_controller_probes_and_keeps_only_measured_gains() -> None:
    controller = AdaptiveConcurrencyController(8, initial_connections=2)

    # Establish a two-worker baseline, then actively probe with a third.
    assert controller.observe(1_000_000, 512 * 1024) == 3
    # A sustained gain validates three workers and starts a four-worker probe.
    assert controller.observe(1_200_000, 512 * 1024) == 4
    assert controller.best_connections == 3
    assert controller.best_bytes_per_second == 1_200_000
    # A failed probe returns to the last proven count and stops ramping.
    assert controller.observe(1_210_000, 512 * 1024) == 3
    assert controller.best_connections == 3
    assert controller.best_bytes_per_second == 1_200_000


def test_adaptive_controller_never_exceeds_user_limit() -> None:
    controller = AdaptiveConcurrencyController(3, initial_connections=2)
    assert controller.observe(1_000_000, 512 * 1024) == 3
    assert controller.observe(1_200_000, 512 * 1024) == 3
    assert controller.active_connections == 3


def test_adaptive_controller_backs_off_on_overload_or_regression() -> None:
    controller = AdaptiveConcurrencyController(8, initial_connections=4)
    assert controller.observe(1_000_000, 512 * 1024) == 5
    assert controller.observe(700_000, 512 * 1024) == 4
    assert controller.observe(0, 0, overloaded=True) == 3


def test_adaptive_controller_ignores_small_or_invalid_samples() -> None:
    controller = AdaptiveConcurrencyController(8, initial_connections=2)
    assert controller.observe(1_000_000, 1024) == 2
    assert controller.observe(0, 512 * 1024) == 2


def test_adaptive_controller_ignores_non_finite_throughput_samples() -> None:
    controller = AdaptiveConcurrencyController(8, initial_connections=2)
    assert controller.observe(float("nan"), 512 * 1024) == 2
    assert controller.observe(float("inf"), 512 * 1024) == 2
    assert controller.observe(float("-inf"), 512 * 1024) == 2
    assert controller.best_bytes_per_second is None


def test_host_tuner_ignores_non_finite_throughput_samples() -> None:
    tuner = HostConnectionTuner()
    for rate in (float("nan"), float("inf"), float("-inf")):
        tuner.observe("example.test", 4, rate)
    assert tuner.select("example.test", 4) == 4


def test_adaptive_controller_validates_limits() -> None:
    with pytest.raises(ValueError):
        AdaptiveConcurrencyController(0)
    with pytest.raises(ValueError):
        AdaptiveConcurrencyController(4, initial_connections=5)
