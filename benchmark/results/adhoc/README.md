# Which new queries get faster?

Four different queries on a prepared sales table took **369 ms on stock DuckDB and 114 ms on the prototype** in one session. The prototype read 20 KB of Parquet across the four statements. Stock read 17.67 MB. Preparing the data and maintaining one correction took **1.91 s**. A single run costs less on stock DuckDB.

This is a research prototype on stock DuckDB 2.0.1 with local DuckLake files. It uses a trusted publisher and an experimental native extension. The signed DejaDuck v0.1.0 release does not include this work. The earlier 100M-row S3 dashboard study used a separate report runner and engine build.

## A new instance for each query

The publisher saw the data before any queries. It chose day, product and region for grouping and amount as the measure. Both arms submitted the same [six SQL statements](sales.sql). Times are medians of 12 pairs on 2,000,002 synthetic sales. Each query used its own fresh database instance.

| Query | Stock | Prototype | Faster in | What ran |
|---|---:|---:|---:|---|
| New combination of filters | 111.65 ms | 49.43 ms | 11/12 | Grouped states |
| Two filtered dimension joins | 142.77 ms | 61.98 ms | 11/12 | Grouped facts and weighted dimension matches |
| Ranking, running totals, moving average, lag and lead | 76.35 ms | 36.52 ms | 11/12 | DuckDB windows over reduced groups |
| Range predicates | 74.43 ms | 33.00 ms | 12/12 | Grouped states |
| 48,813 detail rows | 109.42 ms | 107.96 ms | 7/12 | Two candidate partitions and original predicates |
| Distinct IDs | 534.03 ms | 399.81 ms | 8/12 | Original plan in both arms |

The four covered aggregates ran **2.09–2.30×** as fast and read no fact Parquet. Detail reads fell by just 8,476 bytes, about 0.2%. The distinct query took the same execution path in both arms. Its large timing difference shows how noisy this machine was. We attribute no speedup to that fallback.

## Preparation and reuse

| Median per trial | Stock | Prototype |
|---|---:|---:|
| Sum of six fresh query times | 1.033 s | 0.715 s |
| Sum including six instance setups | 1.904 s | 1.583 s |
| Process CPU for six queries | 1.874 s | 1.102 s |
| Parquet reads for six queries | 29.92 MB | 12.32 MB |
| Peak process memory across the worker | 195.5 MiB | 208.8 MiB |
| Four related queries in one fresh session | 368.53 ms | 113.58 ms |
| Process CPU for those four queries | 628 ms | 125 ms |

The four-query sequence ran the filter, join, window and range statements in that order. The first read used the publication. The join saved a grouped intermediate. The window and range statements reused it. All 12 sequences were faster. The nearest-rank p95 was 461 ms vs 223 ms. With 12 pairs this is the slowest observation in each arm.

Ingestion took 3.69 s and the correction took 142 ms, common to both arms. The extra profile, build and publication took 1.272 s. Processing the two images of one corrected sale and republishing took 637 ms. The resulting summary occupied 9,967 bytes of Parquet. That excludes the catalog, old generation, in-memory index and reducer. This correction touched a small file. A change feed can still require large physical reads.

Including both preparation steps gives **2.02 s** for the prototype's first four-query sequence versus **0.369 s** on stock, excluding common costs. At these medians it takes about **eight** such sequences on the prepared snapshot to recover the extra work. This estimate combines one preparation measurement with median reader times. It is not a measured crossover.

## What happened on general SQL?

The same candidate examined all 8 TPC-H and 24 TPC-DS tables. None had the required integer partition. The reader used ordinary shared mode with no publication. It saved 17 and 46 answers respectively, with **zero first-pass hits**.

| Unpartitioned DuckLake, scale factor 0.01 | Stock | Prototype | Queries with higher median latency |
|---|---:|---:|---:|
| 22 TPC-H queries | 1.159 s | 1.215 s | 14/22 |
| 99 TPC-DS queries | 9.154 s | 10.449 s | 70/99 |

These are two counterbalanced pairs per suite. Each arm won once per suite. The prototype took about 5% and 14% longer by median total time. Use these as coverage and regression checks only. They are too small to establish a stable performance ratio or support a general SQL speedup claim. These runs are unaudited and do not constitute official TPC results.

## How to verify

Run `python benchmark/results/adhoc/check.py` from the repository root with Python 3.12. It checks the files, paired SQL and output fingerprints, event paths and timing summaries offline. All **362 paired outputs matched**. There were 72 fresh sales comparisons, 48 in the shared sequences and 242 across the two suites. Each output digest includes column names, DuckDB types, fetched values, NULLs, duplicates and returned row order. A match on this run does not guarantee order for SQL with ties.

- [Sales observations](sales.json), [TPC-H](tpch.json) and [TPC-DS](tpcds.json) include both arms and all trials. Times use seconds, reads use bytes and process memory uses KiB. The synthetic [stock SQL](sales.sql) runs in an empty directory with DuckLake installed.
- Each pair uses the same synthetic files and snapshot. A fresh process runs each arm with a 2 GB DuckDB memory limit. The sales runs use two threads. Each suite uses one thread and one new database instance per pass. Query time includes snapshot pinning, execution, Python fetching and commit. Setup, result fingerprinting and reading the logs are separate.
- The order of the two arms alternates. Local operating system caches may stay warm. FileSystem READ lengths include rereads and are not device or network counters. Peak memory is the highest sampled process high-water mark per worker, including setup and result conversion.
- DuckDB 2.0.1, Linux AMD64, locally built DuckLake 08089b16dc, a private OpenIVM reducer and synthetic data only. No S3 traffic or customer data.
