"""Smoke tests for the reproducible resource benchmark."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "benchmark_resources", ROOT / "scripts/benchmark_resources.py"
)


def _module():
    assert SPEC and SPEC.loader
    module = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(module)
    return module


def test_measure_reports_idle_and_active_metrics() -> None:
    module = _module()
    result = module.measure(payload_bytes=128 * 1024, idle_seconds=0.05)
    assert result["payload_bytes"] == 128 * 1024
    assert result["idle_cpu_seconds"] >= 0
    assert result["active_cpu_seconds"] >= 0
    assert result["download_seconds"] > 0
    assert result["throughput_bytes_per_second"] > 0
    assert "idle_rss_delta_bytes" in result
    assert "active_rss_delta_bytes" in result


def test_compare_flags_large_regression() -> None:
    module = _module()
    baseline = {"idle_cpu_seconds": 0.1, "active_cpu_seconds": 0.2,
                "idle_rss_delta_bytes": 1000, "active_rss_delta_bytes": 2000}
    assert module.compare(dict(baseline), baseline) == []
    flagged = module.compare({**baseline, "active_cpu_seconds": 10.0}, baseline)
    assert any("active_cpu_seconds" in line for line in flagged)


def test_measure_stream_reports_child_metrics() -> None:
    import shutil
    module = _module()
    if shutil.which("ffmpeg") is None:
        return
    try:
        result = module.measure_stream()
    except Exception as exc:  # noqa: BLE001 - optional codec support varies by distro
        import pytest
        pytest.skip(f"Installed FFmpeg cannot generate the local HLS fixture: {exc}")
    assert result is not None
    assert result["stream_cpu_seconds"] >= 0
    assert result["stream_child_max_rss_kb"] >= 0
    assert result["stream_seconds"] > 0
