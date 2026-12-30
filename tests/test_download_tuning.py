from __future__ import annotations

import pytest

from mediagrab.download_tuning import HostConnectionTuner


def test_new_origin_starts_at_user_configured_limit() -> None:
    tuner = HostConnectionTuner()
    assert tuner.select("example.test:443", 8) == 8


def test_tuner_probes_lower_counts_then_keeps_fastest() -> None:
    tuner = HostConnectionTuner(smoothing=1.0)
    host = "cdn.example.test:443"

    assert tuner.select(host, 4) == 4
    tuner.observe(host, 4, 100.0)
    assert tuner.select(host, 4) == 2
    tuner.observe(host, 2, 160.0)
    assert tuner.select(host, 4) == 1
    tuner.observe(host, 1, 90.0)

    assert tuner.select(host, 4) == 2


def test_tuner_never_exceeds_a_reduced_user_limit() -> None:
    tuner = HostConnectionTuner()
    host = "cdn.example.test:443"

    assert tuner.select(host, 16) == 16
    tuner.observe(host, 16, 500.0)
    assert tuner.select(host, 4) == 4
    tuner.observe(host, 4, 400.0)
    assert tuner.select(host, 4) == 2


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
