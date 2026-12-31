# Validation report for DejaDuck v0.1.0

The experimental optimizer reused work most often on dashboard refreshes. On a synthetic 100M-row DuckLake dashboard on S3, it completed the first load faster than stock DuckDB in 11 of 12 paired trials and the refresh faster in all 12. On 164 distinct analytical queries, just one query reused work on its first pass.

The saved trials predate the rename to `dejaduck`. The archived workers, file names and checksums identify the original binaries. Use the [current runner](benchmark/README.md) to measure a fresh build.

### Later research

The [stock DuckDB summary benchmark](benchmark/results/published/README.md) measures the v0.2.0 implementation in a pre-release build with five published summaries. It reports first loads, refreshes and the cost of publication separately.

The [100M-row S3 rerun](benchmark/results/prototype/README.md) reports the cost of preparing summaries alongside fresh dashboard loads and refreshes. The [earlier S3 prototype](benchmark/results/prototype-original/README.md) used the same dashboard. The [local ad hoc SQL study](benchmark/results/adhoc/README.md) tests different filters, joins and windows. The offline checker reports these studies separately from the v0.1.0 comparisons below.

## Verify the evidence

From the project root, run the following with Python 3.12. The command works offline, without a compiler, DuckDB or AWS credentials.

```sh
python benchmark/verify_evidence.py
```

The [checker](benchmark/verify_evidence.py) verifies [file checksums](benchmark/results/v0.1.0/SHA256SUMS), compares saved result fingerprints, recalculates the concurrency test sums and prints dashboard statistics. It checks consistency of the recorded data. For an independent run, [build the source](README.md#try-it-locally) and follow the [reproduction guide](benchmark/README.md).

## What matched

| Test | Recorded checks | What was compared |
|---|---:|---|
| [Randomized SQL](benchmark/results/v0.1.0/stress/random-shared.csv) | 4,800 | Two executions of 2,400 generated queries across six data states against stock |
| [Concurrent reads](benchmark/results/v0.1.0/stress/) | 4,800 | Five expected results per reader transaction across two fixtures, four readers and 240 commits |
| [Local suites](benchmark/results/v0.1.0/coverage/) | 360 | First and repeat executions of 164 public queries and 16 BI examples against stock |
| [Original S3 jobs](benchmark/results/v0.1.0/rounds.csv) | 2,124 | Dashboard tiles, filtered follow-ups, BI queries and reads across an append |
| [100M S3 follow-up](benchmark/results/v0.1.0/telemetry.json) | 624 | 12 first loads and 12 refreshes of 26 tiles each |
| **Combined** | **12,708** | **Zero recorded mismatches** |

Counts include repeated outputs. The original S3 study used a separate build of the same optimizer source. The local checks and follow-up used the Linux AMD64 candidate identified in [the binary digests](benchmark/results/v0.1.0/artifacts.json). The concurrency tests compared results with deterministic formulas. All 960 reader transactions overlapped writes, stayed on the pinned snapshot and observed the next snapshot after commit. The [33 boundary cases](benchmark/results/v0.1.0/stress/boundaries.json) are counted separately.

## Dashboard elapsed time

Arithmetic means from paired runs of stock DuckDB 2.0.1 and shared mode on Linux AMD64 in us-west-2. Four concurrent page readers submitted 26 tiles with 20 distinct SQL statements. The refresh reused the same DuckDB instance. The S3 cohort used one trusted security context, two DuckDB threads and a 4 GB memory setting. Each first load starts after extension loading and catalog attachment.

| Order lines | Pairs | First load, stock → shared | Refresh, stock → shared |
|---|---:|---:|---:|
| 60K | 4 | 128.1 → 121.9 ms | 54.6 → 25.1 ms |
| 10M | 4 | 1.69 → 1.50 s | 947 → 26.6 ms |
| 100M, original | 4 | 17.05 → 15.33 s | 8.87 s → 46.8 ms |
| 100M, follow-up | 12 | 15.18 → 13.71 s | 9.56 s → 52.0 ms |
| 250M | 2 | 44.39 → 32.48 s | 21.48 s → 69.7 ms |

The 250M estimate is sensitive to one slow stock run. At 60K, four changed filters were **6.6% slower** and removing duplicate tiles left first loads roughly even. One original 100M run took 21.47 s. The follow-up found elevated request latency on each worker's first run across all three configurations. The original slow run occurred last, so its cause remains unresolved. See [all trials and methodology](benchmark/results/v0.1.0/README.md). The study establishes no S3 cost savings.

## Reuse across SQL suites

A hit means the execution trace recorded at least one reuse event. A hit alone does not establish a speedup. These are reduced-scale local tests, unaudited and unsuitable for official TPC comparisons.

| Suite | First-pass hits | Repeat hits |
|---|---:|---:|
| TPC-H | 0/22 | 20/22 |
| TPC-DS | 0/99 | 46/99 |
| ClickBench | 1/43 | 37/43 |
| **Public suites** | **1/164** | **103/164** |
| Synthetic BI examples | 6/16 | 16/16 |

## Interruption and recovery

A separate, instrumented development build simulated an incomplete 400-row cache entry. In both grouped and hybrid modes, the optimizer discarded the partial capture after the execution changed, returned the expected 400 rows, and allowed a later request to fill and reuse a complete entry. A simulated snapshot-helper I/O exception also returned the expected rows. These historical observations are excluded from the totals. They do not demonstrate recovery from a real storage outage.

The public [interruption and retry test](tests/replay.py) exercises the ordinary build. It covers cancellation, retry, reuse and a subsequent commit. Run `python tests/replay.py` after building. The instrumented test is separate and is not part of the public source.
