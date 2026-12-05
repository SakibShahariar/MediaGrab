# Direct-download benchmark protocol

This benchmark is intentionally separate from the CI correctness suite. It uses the real `DownloadTask` against a deterministic loopback HTTP server and verifies each result by byte count and SHA-256.

## Matrix

The opt-in GitHub Actions benchmark runs:

- Payload: 16 MiB
- Connections: 1, 2, 4, 8, 16
- Server response latency: 0 ms and 30 ms per HTTP request
- Per-response bandwidth cap: unlimited and 8 MiB/s
- Repetitions: 3 per configuration
- Measurements: median/min/max elapsed time, median MiB/s, requests per run, peak concurrent requests

The local script supports larger payloads and custom latency values. A local machine should use at least 16, 64, and 128 MiB payloads, with 5 repetitions, when evaluating a default or automatic connection policy.

## Interpretation

- The 0 ms case is primarily a loopback/client overhead check; it is not a realistic WAN speed estimate.
- The 30 ms case approximates a fixed request round-trip penalty. It does not model packet loss, congestion, server-side aggregate limits, or real network jitter.
- The 8 MiB/s cap is applied independently to each HTTP response body. It approximates a server that caps each parallel transfer separately, not an aggregate link cap.
- More concurrent requests are not automatically better. Compare throughput and concurrency together, and watch for a plateau or regression as connections increase.
- The 1-connection path is the baseline; multi-connection runs exercise segmented range scheduling.
- GitHub-hosted results are useful as a repeatable shared-runner reference, not a substitute for measurements on the target Fedora laptop and network.
- No automatic connection scaling, adaptive split policy, or new default should be adopted from one runner or one payload size.

## Results

The table is populated only after the opt-in workflow completes. Do not enter estimates or results from incomplete jobs.
