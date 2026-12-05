# Direct-download benchmark: initial baseline

Run: [GitHub Actions #452](https://github.com/SakibShahariar/MediaGrab/actions/runs/47539630832)  
Benchmark job: `145734733531`  
Benchmark commit: `cb1886b24f095aa40bf15f9e8aca271d5f235dae`  
Runner: GitHub-hosted Ubuntu 26.04, CPython 3.12  
Payload: 16 MiB, 3 repetitions per configuration  
Bandwidth cap: disabled

| Simulated response latency | Connections | Median MiB/s | Requests per run | Peak active requests |
|---:|---:|---:|---:|---:|
| 0 ms | 1 | 846.75 | 1 | 1 |
| 0 ms | 2 | 452.68 | 9 | 2 |
| 0 ms | 4 | 367.67 | 17 | 4 |
| 0 ms | 8 | 269.69 | 33 | 4 |
| 0 ms | 16 | 14.95 | 65 | 3 |
| 30 ms | 1 | 346.52 | 1 | 1 |
| 30 ms | 2 | 86.78 | 9 | 2 |
| 30 ms | 4 | 83.20 | 17 | 4 |
| 30 ms | 8 | 83.20 | 33 | 8 |
| 30 ms | 16 | 14.29 | 65 | 16 |

All 30 downloads completed with matching size and SHA-256.

## Findings

1. With no per-transfer bandwidth cap, the single-request path was fastest in every measured configuration.
2. The current segmented layout issued approximately four range requests per worker, plus one range probe. This made request overhead dominate the latency case.
3. Sixteen configured connections generated 64 range jobs for a 16 MiB file and regressed sharply on this runner.
4. These are results from one shared GitHub runner, not a universal ranking. The test does not yet represent a server that caps each connection independently.

## Next experiment

The next run adds an independent 8 MiB/s response-body cap. This tests whether segmented transfers recover their expected advantage when the server limits each parallel response separately. The next comparison should also reduce the number of range jobs per worker and compare against this baseline before changing production behavior.
