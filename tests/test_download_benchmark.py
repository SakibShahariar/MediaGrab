"""Smoke tests for the local direct-download benchmark."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "benchmark_downloads", ROOT / "scripts/benchmark_downloads.py"
)


def _module():
    assert SPEC and SPEC.loader
    module = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(module)
    return module


def test_benchmark_case_runs_real_segmented_download_and_verifies_payload() -> None:
    module = _module()

    result = module.benchmark_case(
        size_bytes=256 * 1024,
        connections=2,
        latency_ms=2,
        repeats=2,
        per_connection_mib=4,
    )

    assert result["verified"] is True
    assert result["size_bytes"] == 256 * 1024
    assert result["connections"] == 2
    assert result["per_connection_mib"] == 4
    assert result["repeats"] == 2
    assert result["median_seconds"] > 0
    assert result["median_mib_per_second"] > 0
    assert len(result["run_seconds"]) == 2
    assert len(result["run_mib_per_second"]) == 2
    assert all(rate > 0 for rate in result["run_mib_per_second"])
    assert result["throughput_spread_percent"] >= 0
    assert result["requests_per_run"] > 1
    assert result["max_active_requests"] >= 1


@pytest.mark.parametrize(
    ("size_bytes", "connections", "latency_ms", "repeats", "per_connection_mib"),
    [
        (0, 1, 0, 1, 0),
        (1024, 0, 0, 1, 0),
        (1024, 17, 0, 1, 0),
        (1024, 1, -1, 1, 0),
        (1024, 1, 0, 0, 0),
        (1024, 1, 0, 1, -1),
    ],
)
def test_benchmark_rejects_invalid_configuration(
    size_bytes: int,
    connections: int,
    latency_ms: float,
    repeats: int,
    per_connection_mib: float,
) -> None:
    with pytest.raises(ValueError):
        _module().benchmark_case(
            size_bytes, connections, latency_ms, repeats, per_connection_mib
        )
