from __future__ import annotations

from scripts.benchmark_write_pipeline import benchmark_case


def test_write_pipeline_benchmark_verifies_both_output_strategies() -> None:
    result = benchmark_case(size_bytes=256 * 1024, segment_bytes=32 * 1024, runs=1)
    assert result["verified"] is True
    assert result["segments"] == 8
    assert result["size_bytes"] == 256 * 1024
    assert result["sequential_assembly_median_seconds"] > 0
    assert result["positioned_writes_median_seconds"] > 0
