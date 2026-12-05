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


## Second run: independent per-response bandwidth cap

Run: [GitHub Actions #165?](https://github.com/SakibShahariar/MediaGrab/actions/runs/47539803740)  
Benchmark job: `145735274658`  
Benchmark commit: `5ed2cbcfefbf62b594c136fab79f3f61c16849e2`  
Runner: GitHub-hosted Ubuntu 26.04, CPython 3.12  
Payload: 16 MiB, 3 repetitions per configuration

| Response latency | Per-response cap | Connections | Median MiB/s | Requests per run | Peak active requests |
|---:|---:|---:|---:|---:|---:|
| 0 ms | unlimited | 1 | 223.31 | 1 | 1 |
| 0 ms | unlimited | 2 | 89.32 | 9 | 2 |
| 0 ms | unlimited | 4 | 100.80 | 17 | 4 |
| 0 ms | unlimited | 8 | 103.11 | 33 | 4 |
| 0 ms | unlimited | 16 | 14.06 | 65 | 3 |
| 30 ms | unlimited | 1 | 161.12 | 1 | 1 |
| 30 ms | unlimited | 2 | 54.68 | 9 | 2 |
| 30 ms | unlimited | 4 | 53.64 | 17 | 4 |
| 30 ms | unlimited | 8 | 57.64 | 33 | 8 |
| 30 ms | unlimited | 16 | 13.70 | 65 | 16 |
| 0 ms | 8 MiB/s | 1 | 7.83 | 1 | 1 |
| 0 ms | 8 MiB/s | 2 | 15.70 | 9 | 4 |
| 0 ms | 8 MiB/s | 4 | 30.96 | 17 | 8 |
| 0 ms | 8 MiB/s | 8 | 65.18 | 33 | 16 |
| 0 ms | 8 MiB/s | 16 | 14.11 | 65 | 33 |
| 30 ms | 8 MiB/s | 1 | 7.72 | 1 | 1 |
| 30 ms | 8 MiB/s | 2 | 13.71 | 9 | 4 |
| 30 ms | 8 MiB/s | 4 | 24.02 | 17 | 8 |
| 30 ms | 8 MiB/s | 8 | 41.19 | 33 | 16 |
| 30 ms | 8 MiB/s | 16 | 13.27 | 65 | 32 |

All 60 downloads completed with matching size and SHA-256.

### Additional findings

- The independent per-response cap makes the intended advantage visible: 8 connections reached 65.18 MiB/s versus 7.83 MiB/s at one connection with no added latency, and 41.19 versus 7.72 MiB/s with 30 ms latency.
- Sixteen connections remained a severe regression even under the capped case. The current four-jobs-per-worker layout issued 64 ranges plus the probe and peaked at 33 active request handlers in the capped case.
- Absolute throughput on the uncapped cases varied substantially between two GitHub-hosted runs (for example, one-connection throughput was 846.75 MiB/s in the first run and 223.31 MiB/s in this run). Treat absolute runner numbers as noisy; the repeated relative pattern is more useful.
- The current scheduler creates about four range jobs per configured worker. Reducing this to two should retain a spare queued chunk for load balancing while halving the number of requests per worker. That is the next production-code experiment.


## Corrected run: two ranges per worker, server backlog 128

Run: [GitHub Actions run 47540226115](https://github.com/SakibShahariar/MediaGrab/actions/runs/47540226115)  
Benchmark job: `145736603223`  
Benchmark commit: `df0fe5ec2c2b5219c8614d712e77f30ef565c25f`  
Runner: GitHub-hosted Ubuntu 26.04, CPython 3.12  
Payload: 16 MiB, 3 repetitions per configuration  
Server listen backlog: 128 pending connections

| Response latency | Per-response cap | Connections | Median MiB/s | Requests per run |
|---:|---:|---:|---:|---:|
| 0 ms | unlimited | 1 | 983.86 | 1 |
| 0 ms | unlimited | 2 | 532.30 | 5 |
| 0 ms | unlimited | 4 | 464.78 | 9 |
| 0 ms | unlimited | 8 | 379.40 | 17 |
| 0 ms | unlimited | 16 | 265.74 | 33 |
| 30 ms | unlimited | 1 | 354.20 | 1 |
| 30 ms | unlimited | 2 | 134.35 | 5 |
| 30 ms | unlimited | 4 | 130.12 | 9 |
| 30 ms | unlimited | 8 | 125.72 | 17 |
| 30 ms | unlimited | 16 | 117.83 | 33 |
| 0 ms | 8 MiB/s | 1 | 8.03 | 1 |
| 0 ms | 8 MiB/s | 2 | 16.55 | 5 |
| 0 ms | 8 MiB/s | 4 | 34.56 | 9 |
| 0 ms | 8 MiB/s | 8 | 73.72 | 17 |
| 0 ms | 8 MiB/s | 16 | 154.36 | 33 |
| 30 ms | 8 MiB/s | 1 | 7.93 | 1 |
| 30 ms | 8 MiB/s | 2 | 15.15 | 5 |
| 30 ms | 8 MiB/s | 4 | 28.91 | 9 |
| 30 ms | 8 MiB/s | 8 | 52.59 | 17 |
| 30 ms | 8 MiB/s | 16 | 85.96 | 33 |

All 60 downloads completed with matching size and SHA-256.

### Corrected interpretation

- The production change from four to two planned ranges per worker halved the range request count (for example, 16 connections now issue 32 ranges plus the probe instead of 64 plus the probe).
- With no per-response cap, one connection remained fastest. Parallel requests add overhead when the server can already deliver the whole file quickly.
- With an independent 8 MiB/s per-response cap, throughput scaled with connection count: 16 connections reached 154.36 MiB/s without added latency and 85.96 MiB/s with 30 ms latency. The 8-connection results were 73.72 and 52.59 MiB/s respectively.
- The earlier 16-connection collapse in the first two runs was caused in part by the benchmark fixture's default listen backlog of five. Those 16-connection results are superseded by this corrected run and must not be used to cap production concurrency.
- Two planned ranges per worker is a better balance in these measurements: it halves request overhead while retaining a spare queued range for load balancing. Keep the user-selected connection ceiling at 16; do not add automatic scaling based only on this shared runner.
