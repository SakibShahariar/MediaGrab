# Performance baselines

`scripts/benchmark_resources.py` provides a reproducible local benchmark for CPU and memory use. It serves an 8 MiB payload from an in-process HTTP server and measures process CPU seconds plus resident-set-size deltas during an idle interval and a real `DownloadTask` transfer. No external network service is required.

```sh
python scripts/benchmark_resources.py                         # print current measurements
python scripts/benchmark_resources.py --stream                # also measure FFmpeg capture
python scripts/benchmark_resources.py --save-baseline docs/performance-baseline.json
python scripts/benchmark_resources.py --compare docs/performance-baseline.json
```

`--compare` exits non-zero when CPU or RSS use exceeds 2x the saved baseline (with a 1.0 absolute floor for near-zero idle CPU), so a committed baseline can catch obvious regressions.

## Baseline observed on Fedora 45 Workstation (2026-11-29)

| Metric | Value |
|---|---|
| Idle CPU over 2 s | 0.0006 s |
| Idle RSS delta | 0 bytes |
| Active CPU for 8 MiB download | 0.0534 s |
| Active RSS delta | 1,335,296 bytes (~1.27 MiB) |
| Transfer duration (loopback) | 0.0478 s |
| Loopback throughput | ~175 MB/s |

With `--stream`, a locally generated 2-second HLS capture (mpeg2video for broad FFmpeg availability) measured 0.4099 s of child CPU time, 78,976 KB peak child RSS, and 0.4337 s wall time. FFmpeg-backed capture is measured from `RUSAGE_CHILDREN`; DASH streams use the same FFmpeg path and are not benchmarked separately.

## Large-queue observations

Measured in the live GNOME session with 1,000 restored candidate rows:

| Metric | Empty queue | 1,000 rows |
|---|---|---|
| App startup to D-Bus readiness | ~0.3 s | ~1.4 s |
| Settled `mediagrab --status` | ~1.0 s | ~1.4 s |
| AT-SPI full tree traversal | 0.36 s / 56 nodes | exceeded 30 s timeout before paging; now 1.82 s / 100 rendered rows |

CLI latency is dominated by process startup. `Gtk.ListBox` now renders at most 100 rows at a time with a **Show more** button, so AT-SPI traversal and widget counts stay bounded even with 1,000+ queued items. See issue #1 for the remaining virtualization work.
