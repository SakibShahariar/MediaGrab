#!/usr/bin/env python3
"""Compare sequential segment assembly with positioned writes.

This isolates the local disk/assembly stage: segment payloads are prepared
before timing, so network throughput and HTTP scheduling are deliberately
excluded. Results are diagnostic and must not be treated as an end-to-end
download benchmark.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import tempfile
import time
from pathlib import Path
from typing import Callable


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _write_all_at(fd: int, data: bytes, offset: int) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        count = os.pwrite(fd, view[written:], offset + written)
        if count <= 0:
            raise OSError("positioned write made no progress")
        written += count


def benchmark_case(size_bytes: int, segment_bytes: int, runs: int = 3) -> dict[str, object]:
    if size_bytes <= 0 or segment_bytes <= 0 or runs < 1:
        raise ValueError("size_bytes, segment_bytes and runs must be positive")
    pattern = bytes(range(256))
    payload = (pattern * ((size_bytes + len(pattern) - 1) // len(pattern)))[:size_bytes]
    expected = hashlib.sha256(payload).hexdigest()

    with tempfile.TemporaryDirectory(prefix="mediagrab-write-bench-") as temporary:
        root = Path(temporary)
        segments: list[tuple[int, Path]] = []
        for index, start in enumerate(range(0, size_bytes, segment_bytes)):
            path = root / f"segment-{index:05d}"
            path.write_bytes(payload[start : min(size_bytes, start + segment_bytes)])
            segments.append((start, path))

        def sequential(target: Path) -> None:
            with target.open("wb") as output:
                for _, segment in segments:
                    with segment.open("rb") as source:
                        while block := source.read(1024 * 1024):
                            output.write(block)
                output.flush()
                os.fsync(output.fileno())

        def positioned(target: Path) -> None:
            with target.open("w+b") as output:
                output.truncate(size_bytes)
                fd = output.fileno()
                for start, segment in segments:
                    offset = start
                    with segment.open("rb") as source:
                        while block := source.read(1024 * 1024):
                            _write_all_at(fd, block, offset)
                            offset += len(block)
                os.fsync(fd)

        timings: dict[str, list[float]] = {"sequential_assembly": [], "positioned_writes": []}
        writers: tuple[tuple[str, Callable[[Path], None]], ...] = (
            ("sequential_assembly", sequential),
            ("positioned_writes", positioned),
        )
        for name, writer in writers:
            target = root / f"{name}.bin"
            for _ in range(runs):
                started = time.perf_counter()
                writer(target)
                timings[name].append(time.perf_counter() - started)
                if target.stat().st_size != size_bytes or _digest(target) != expected:
                    raise RuntimeError(f"{name} produced an invalid output file")

        medians = {name: statistics.median(values) for name, values in timings.items()}
        return {
            "size_bytes": size_bytes,
            "segment_bytes": segment_bytes,
            "segments": len(segments),
            "runs": runs,
            "verified": True,
            "sequential_assembly_median_seconds": round(medians["sequential_assembly"], 6),
            "positioned_writes_median_seconds": round(medians["positioned_writes"], 6),
            "sequential_assembly_mib_per_second": round(size_bytes / medians["sequential_assembly"] / (1024 * 1024), 2),
            "positioned_writes_mib_per_second": round(size_bytes / medians["positioned_writes"] / (1024 * 1024), 2),
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size-mib", type=int, default=256)
    parser.add_argument("--segment-mib", type=int, default=2)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.size_mib < 1 or args.segment_mib < 1 or args.runs < 1:
        parser.error("size, segment size and runs must be positive")
    result = benchmark_case(args.size_mib * 1024 * 1024, args.segment_mib * 1024 * 1024, args.runs)
    print(json.dumps(result, indent=2))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
