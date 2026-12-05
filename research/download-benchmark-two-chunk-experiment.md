# Reduced range-count experiment

This run evaluates the production scheduler change from approximately four planned ranges per worker to approximately two.

## Candidate change

- Previous chunk size: `ceil(total / (connections * 4))`, bounded to 16 KiB–4 MiB.
- Candidate chunk size: `ceil(total / (connections * 2))`, with the same bounds.
- The shared work queue, resume manifest, validators, retries, and 4 MiB upper bound remain unchanged.
- The goal is to keep one queued spare range per worker while reducing repeated HTTP request setup and manifest/segment-file overhead.

## Baseline to beat

The previous implementation's 16 MiB benchmark produced 64 ranges at 16 connections (plus the initial probe), and 16 connections fell to about 14 MiB/s on the GitHub runner even with an independent 8 MiB/s response cap. Eight connections reached 65.18 MiB/s in the same capped/no-added-latency case.

## Validation

The opt-in workflow reruns the same 20-case matrix on the changed scheduler. Compare connection counts, request count, and peak concurrency against [the baseline report](download-benchmark-baseline.md). All output files must still pass size and SHA-256 verification. The run is a shared-runner experiment; final defaults still require local measurements on Fedora hardware.
