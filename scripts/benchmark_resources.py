#!/usr/bin/env python3
"""Reproducible CPU/memory benchmark for idle and active HTTP downloads.

Run from the repository root:

    python scripts/benchmark_resources.py --save-baseline docs/performance-baseline.json
    python scripts/benchmark_resources.py --compare docs/performance-baseline.json

The benchmark uses an in-process local HTTP server, so it does not depend on
external services. CPU time is process CPU seconds; memory is resident set size
read from /proc/self/statm (or 0 on platforms without that file).
"""
from __future__ import annotations

import argparse
import json
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from mediagrab.downloader import DownloadTask

PAYLOAD_BYTES = 8 * 1024 * 1024
CHUNK = 64 * 1024
IDLE_SECONDS = 2.0
COMPARE_TOLERANCE = 2.0


def _rss_bytes() -> int:
    try:
        fields = Path("/proc/self/statm").read_text().split()
        return int(fields[1]) * 4096
    except (OSError, ValueError, IndexError):
        return 0


class _Handler(BaseHTTPRequestHandler):
    payload = b"x" * CHUNK

    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", str(PAYLOAD_BYTES))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        sent = 0
        while sent < PAYLOAD_BYTES:
            self.wfile.write(self.payload)
            sent += len(self.payload)

    def log_message(self, *args: object) -> None:
        pass


def measure(payload_bytes: int = PAYLOAD_BYTES, idle_seconds: float = IDLE_SECONDS) -> dict[str, float | int]:
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        start_cpu = time.process_time()
        start_rss = _rss_bytes()
        time.sleep(idle_seconds)
        idle_cpu = time.process_time() - start_cpu
        idle_rss = _rss_bytes() - start_rss

        url = f"http://127.0.0.1:{server.server_port}/payload.bin"
        with tempfile.TemporaryDirectory() as directory:
            before_cpu = time.process_time()
            before_rss = _rss_bytes()
            started = time.monotonic()
            DownloadTask(url, directory, chunk_size=CHUNK).run()
            duration = time.monotonic() - started
            active_cpu = time.process_time() - before_cpu
            active_rss = _rss_bytes() - before_rss

        return {
            "payload_bytes": payload_bytes,
            "idle_seconds": idle_seconds,
            "idle_cpu_seconds": round(idle_cpu, 4),
            "idle_rss_delta_bytes": idle_rss,
            "active_cpu_seconds": round(active_cpu, 4),
            "active_rss_delta_bytes": active_rss,
            "download_seconds": round(duration, 4),
            "throughput_bytes_per_second": round(payload_bytes / duration, 1) if duration else 0,
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def compare(current: dict[str, float | int], baseline: dict[str, float | int]) -> list[str]:
    regressions: list[str] = []
    for key in ("idle_cpu_seconds", "active_cpu_seconds", "idle_rss_delta_bytes", "active_rss_delta_bytes"):
        reference = float(baseline.get(key, 0))
        observed = float(current.get(key, 0))
        if observed > max(reference * COMPARE_TOLERANCE, 1.0):
            regressions.append(f"{key}: {observed} exceeds baseline {reference} x {COMPARE_TOLERANCE}")
    return regressions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-baseline", type=Path, help="write measured values to this JSON file")
    parser.add_argument("--compare", type=Path, help="compare against a saved baseline JSON file")
    args = parser.parse_args()

    result = measure()
    print(json.dumps(result, indent=2))
    if args.save_baseline:
        args.save_baseline.write_text(json.dumps(result, indent=2) + "\n")
    if args.compare:
        baseline = json.loads(args.compare.read_text())
        regressions = compare(result, baseline)
        for line in regressions:
            print(line)
        return 1 if regressions else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
