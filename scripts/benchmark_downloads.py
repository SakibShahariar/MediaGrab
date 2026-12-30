#!/usr/bin/env python3
"""Benchmark MediaGrab's adaptive HTTP downloader against a deterministic local server.

This is a manual performance tool, not a CI performance gate. It measures the
real DownloadTask implementation (including staged concurrency ramp-up) while
varying the configured connection ceiling and simulated per-request latency.
When a straggler is configured, it also compares recovery against a non-recovering
baseline. No external network or third-party package is required.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import select
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from mediagrab.downloader import DownloadTask, _HOST_CONNECTION_TUNER

_PATTERN = bytes(range(256))
_ETAG = '"mediagrab-benchmark-v1"'
_LAST_MODIFIED = "Wed, 01 Jan 2025 00:00:00 GMT"


class _BenchmarkHTTPServer(ThreadingHTTPServer):
    # The standard library default backlog is only five connections. That
    # would make 16-worker cases benchmark the fixture's accept queue instead
    # of MediaGrab's scheduler.
    request_queue_size = 128
    daemon_threads = True


class _ServerState:
    def __init__(
        self, payload: bytes, latency_seconds: float, per_connection_bytes_per_second: float,
        final_range_delay_seconds: float,
        slow_range_offset: int | None = None,
        slow_range_offsets: tuple[int, ...] | None = None,
    ) -> None:
        self.payload = payload
        self.latency_seconds = latency_seconds
        self.per_connection_bytes_per_second = per_connection_bytes_per_second
        self.final_range_delay_seconds = final_range_delay_seconds
        self.slow_range_offset = slow_range_offset
        self.slow_range_offsets = (
            tuple(slow_range_offsets)
            if slow_range_offsets is not None
            else ((-1,) if slow_range_offset is None else (slow_range_offset,))
        )
        self.lock = threading.Lock()
        self.delayed_range_offsets: set[int] = set()
        self.requests = 0
        self.active = 0
        self.max_active = 0
        self.bytes_sent = 0

    def begin(self) -> None:
        with self.lock:
            self.requests += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)

    def finish(self, sent: int) -> None:
        with self.lock:
            self.active -= 1
            self.bytes_sent += sent

    def snapshot(self) -> dict[str, int]:
        with self.lock:
            return {
                "requests": self.requests,
                "max_active_requests": self.max_active,
                "bytes_sent": self.bytes_sent,
            }


def _make_server(
    payload: bytes, latency_seconds: float, per_connection_bytes_per_second: float,
    final_range_delay_seconds: float = 0,
    slow_range_offset: int | None = None,
    slow_range_offsets: tuple[int, ...] | None = None,
) -> tuple[ThreadingHTTPServer, _ServerState]:
    state = _ServerState(
        payload, latency_seconds, per_connection_bytes_per_second, final_range_delay_seconds,
        slow_range_offset, slow_range_offsets,
    )

    class RangeHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802
            state.begin()
            sent = 0
            try:
                if state.latency_seconds:
                    time.sleep(state.latency_seconds)

                range_header = self.headers.get("Range")
                if range_header:
                    import re

                    match = re.fullmatch(r"bytes=(\d+)-(\d*)", range_header.strip())
                    if not match:
                        self.send_error(416)
                        return
                    start = int(match.group(1))
                    end = int(match.group(2)) if match.group(2) else len(payload) - 1
                    if start >= len(payload) or end < start:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(payload)}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    end = min(end, len(payload) - 1)
                    delay_final_range = False
                    slow_marker = next(
                        (
                            marker for marker in state.slow_range_offsets
                            if (
                                end == len(payload) - 1
                                if marker == -1
                                else start <= marker <= end and end > start
                            )
                        ),
                        None,
                    )
                    if slow_marker is not None and state.final_range_delay_seconds:
                        with state.lock:
                            if slow_marker not in state.delayed_range_offsets:
                                state.delayed_range_offsets.add(slow_marker)
                                delay_final_range = True
                    body = memoryview(payload)[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                else:
                    body = memoryview(payload)
                    self.send_response(200)

                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", _ETAG)
                self.send_header("Last-Modified", _LAST_MODIFIED)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                # Delay after headers so the downloader owns a cancellable
                # response object while the final range is stalled.
                if range_header and delay_final_range:
                    deadline = time.monotonic() + state.final_range_delay_seconds
                    while time.monotonic() < deadline:
                        readable, _, _ = select.select(
                            [self.connection], [], [],
                            min(0.05, deadline - time.monotonic()),
                        )
                        if readable:
                            try:
                                if not self.connection.recv(1, socket.MSG_PEEK):
                                    break
                            except OSError:
                                break

                block_size = 256 * 1024
                for offset in range(0, len(body), block_size):
                    block = body[offset : offset + block_size]
                    self.wfile.write(block)
                    sent += len(block)
                    if state.per_connection_bytes_per_second:
                        time.sleep(len(block) / state.per_connection_bytes_per_second)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                state.finish(sent)
                self.close_connection = True

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    server = _BenchmarkHTTPServer(("127.0.0.1", 0), RangeHandler)
    return server, state


def _payload(size_bytes: int) -> bytes:
    return (_PATTERN * ((size_bytes + len(_PATTERN) - 1) // len(_PATTERN)))[:size_bytes]


def benchmark_case(
    size_bytes: int,
    connections: int,
    latency_ms: float,
    repeats: int = 3,
    per_connection_mib: float = 0,
    final_range_delay_ms: float = 0,
    recover_slow_ranges: bool = True,
    slow_range_offset: int | None = None,
    slow_range_offsets: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """Run repeated verified downloads and return median performance metrics."""
    if (
        size_bytes <= 0 or repeats < 1 or latency_ms < 0
        or per_connection_mib < 0 or final_range_delay_ms < 0
        or (slow_range_offset is not None and not 0 <= slow_range_offset < size_bytes)
        or (
            slow_range_offsets is not None
            and any(not 0 <= offset < size_bytes for offset in slow_range_offsets)
        )
    ):
        raise ValueError(
            "size_bytes and repeats must be positive; latency, bandwidth and straggler settings cannot be negative"
        )
    if not 1 <= connections <= 16:
        raise ValueError("connections must be between 1 and 16")

    payload = _payload(size_bytes)
    expected_digest = hashlib.sha256(payload).hexdigest()
    bytes_per_second = per_connection_mib * 1024 * 1024
    server, state = _make_server(
        payload, latency_ms / 1000, bytes_per_second, final_range_delay_ms / 1000,
        slow_range_offset, slow_range_offsets,
    )
    # Keep each local benchmark independent of learned per-origin settings
    # from other cases (or from earlier tests reusing an ephemeral port).
    _HOST_CONNECTION_TUNER.clear()
    thread = threading.Thread(target=server.serve_forever, name="mediagrab-benchmark-server", daemon=True)
    thread.start()
    durations: list[float] = []
    verified = True
    try:
        url = f"http://127.0.0.1:{server.server_port}/payload.bin"
        with tempfile.TemporaryDirectory(prefix="mediagrab-bench-") as temporary:
            destination = Path(temporary)
            for repeat in range(repeats):
                with state.lock:
                    state.delayed_range_offsets.clear()
                target = destination / "payload.bin"
                target.unlink(missing_ok=True)
                started = time.perf_counter()
                task = DownloadTask(
                    url,
                    destination,
                    filename="payload.bin",
                    connections=connections,
                    chunk_size=128 * 1024,
                    timeout=30,
                )
                task._recover_slow_ranges = recover_slow_ranges
                result = task.run()
                durations.append(time.perf_counter() - started)
                digest = hashlib.sha256(result.read_bytes()).hexdigest()
                if result.stat().st_size != size_bytes or digest != expected_digest:
                    verified = False
                    raise RuntimeError(
                        f"download verification failed on repeat {repeat + 1}: "
                        f"expected {size_bytes} bytes / {expected_digest}, "
                        f"got {result.stat().st_size} bytes / {digest}"
                    )
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()

    metrics = state.snapshot()
    _HOST_CONNECTION_TUNER.clear()
    median_seconds = statistics.median(durations)
    return {
        "size_bytes": size_bytes,
        "connections": connections,
        "latency_ms": latency_ms,
        "per_connection_mib": per_connection_mib,
        "final_range_delay_ms": final_range_delay_ms,
        "slow_range_offset": slow_range_offset,
        "slow_range_offsets": list(slow_range_offsets) if slow_range_offsets is not None else None,
        "slow_range_recovery": recover_slow_ranges,
        "repeats": repeats,
        "run_seconds": [round(duration, 6) for duration in durations],
        "run_mib_per_second": [
            round(size_bytes / duration / (1024 * 1024), 3)
            for duration in durations
        ],
        "median_seconds": round(median_seconds, 6),
        "min_seconds": round(min(durations), 6),
        "max_seconds": round(max(durations), 6),
        "throughput_spread_percent": round(
            (max(durations) - min(durations)) / median_seconds * 100, 1
        ),
        "median_mib_per_second": round(size_bytes / median_seconds / (1024 * 1024), 3),
        "requests_per_run": round(metrics["requests"] / repeats, 2),
        "max_active_requests": metrics["max_active_requests"],
        "verified": verified,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sizes-mib", nargs="+", type=int, default=[16],
        help="payload sizes in MiB (default: 16); use 64 or 128 for larger transfers",
    )
    parser.add_argument(
        "--connections", nargs="+", type=int, default=[1, 2, 4, 8, 16],
        help="connection counts to compare (default: 1 2 4 8 16)",
    )
    parser.add_argument(
        "--latency-ms", nargs="+", type=float, default=[0, 30],
        help="simulated latency before each HTTP response (default: 0 30)",
    )
    parser.add_argument(
        "--per-connection-mib", nargs="+", type=float, default=[0, 8],
        help="per-response bandwidth cap in MiB/s (0 disables the cap; default: 0 8)",
    )
    parser.add_argument(
        "--final-range-delay-ms", nargs="+", type=float, default=[0, 1500],
        help="extra delay applied to the selected byte range to simulate a straggler (default: 0 1500)",
    )
    parser.add_argument(
        "--slow-range-offset-mib", nargs="+", type=float, default=[None],
        help="straggler byte offset in MiB; default targets the final range; "
        "use 0, 4, 8 to test stalls near the beginning, middle and end",
    )
    parser.add_argument("--runs", type=int, default=3, help="repetitions per configuration (default: 3)")
    parser.add_argument("--json", type=Path, help="also write the complete results as JSON")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.runs < 1 or any(size < 1 for size in args.sizes_mib):
        raise SystemExit("--runs and every --sizes-mib value must be positive")
    if any(not 1 <= count <= 16 for count in args.connections):
        raise SystemExit("--connections values must be between 1 and 16")
    if any(latency < 0 for latency in args.latency_ms):
        raise SystemExit("--latency-ms values cannot be negative")
    if any(rate < 0 for rate in args.per_connection_mib):
        raise SystemExit("--per-connection-mib values cannot be negative")
    if any(delay < 0 for delay in args.final_range_delay_ms):
        raise SystemExit("--final-range-delay-ms values cannot be negative")
    if any(offset is not None and offset < 0 for offset in args.slow_range_offset_mib):
        raise SystemExit("--slow-range-offset-mib values cannot be negative")
    if any(
        offset is not None and offset >= min(args.sizes_mib)
        for offset in args.slow_range_offset_mib
    ):
        raise SystemExit("every --slow-range-offset-mib value must be smaller than the smallest --sizes-mib value")

    results: list[dict[str, Any]] = []
    configurations = [
        (
            size * 1024 * 1024, rate, latency, count, straggler_delay,
            None if slow_offset is None else int(slow_offset * 1024 * 1024),
        )
        for size in args.sizes_mib
        for rate in args.per_connection_mib
        for latency in args.latency_ms
        for count in args.connections
        for straggler_delay in args.final_range_delay_ms
        for slow_offset in args.slow_range_offset_mib
    ]
    for index, (
        size_bytes, per_connection_mib, latency_ms, connections,
        straggler_delay_ms, slow_range_offset,
    ) in enumerate(configurations, start=1):
        print(
            f"[{index}/{len(configurations)}] {size_bytes / (1024 * 1024):g} MiB, "
            f"{connections} connection(s), {latency_ms:g} ms response latency, "
            f"{per_connection_mib:g} MiB/s per-response cap, "
            f"{straggler_delay_ms:g} ms straggler delay, "
            f"{'final' if slow_range_offset is None else f'{slow_range_offset / (1024 * 1024):g} MiB'} offset ...",
            flush=True,
        )
        baseline = None
        if straggler_delay_ms > 0:
            baseline = benchmark_case(
                size_bytes, connections, latency_ms, args.runs, per_connection_mib,
                straggler_delay_ms, recover_slow_ranges=False,
                slow_range_offset=slow_range_offset,
            )
        result = benchmark_case(
            size_bytes, connections, latency_ms, args.runs, per_connection_mib,
            straggler_delay_ms,
            slow_range_offset=slow_range_offset,
        )
        if baseline is not None:
            result["baseline_median_seconds"] = baseline["median_seconds"]
            result["baseline_median_mib_per_second"] = baseline["median_mib_per_second"]
            result["baseline_requests_per_run"] = baseline["requests_per_run"]
            result["recovery_speedup_percent"] = round(
                (baseline["median_seconds"] - result["median_seconds"])
                / baseline["median_seconds"] * 100,
                1,
            )
        results.append(result)
        comparison = (
            f"; baseline {baseline['median_mib_per_second']:.2f} MiB/s, "
            f"{result['recovery_speedup_percent']:+.1f}% faster"
            if baseline is not None else ""
        )
        print(
            f"  {result['median_mib_per_second']:.2f} MiB/s median; "
            f"{result['max_active_requests']} max concurrent requests; "
            f"verified{comparison}",
            flush=True,
        )

    print("\nResults (median throughput):")
    print(
        f"{'MiB':>7} {'Latency':>9} {'Cap':>7} {'Strag.':>8} {'Offset':>9} {'Conn.':>6} "
        f"{'MiB/s':>10} {'Base':>10} {'Delta':>8} {'Spread':>8} {'Req/run':>9} {'Max active':>11}"
    )
    for result in results:
        slow_offset = result["slow_range_offset"]
        offset_label = (
            "final" if slow_offset is None
            else f"{slow_offset / (1024 * 1024):.1f}MiB"
        )
        print(
            f"{result['size_bytes'] / (1024 * 1024):7.0f} "
            f"{result['latency_ms']:8.1f}ms {result['per_connection_mib']:6.1f} "
            f"{result['final_range_delay_ms']:7.0f}ms "
            f"{offset_label:>9} "
            f"{result['connections']:6d} "
            f"{result['median_mib_per_second']:10.2f} "
            f"{result.get('baseline_median_mib_per_second', 0):10.2f} "
            f"{result.get('recovery_speedup_percent', 0):7.1f}% "
            f"{result['throughput_spread_percent']:7.1f}% "
            f"{result['requests_per_run']:9.1f} {result['max_active_requests']:11d}"
        )

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(f"\nSaved JSON results to {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
