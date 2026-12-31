# 62× faster dashboard loads with DejaDuck

Our DuckLake dashboard opened in **236 ms** once the totals were ready. The same SQL took **14,573 ms** on stock DuckDB 2.0.1 without DejaDuck. For example, DejaDuck counted on-time and late shipments in advance so both charts could reuse the totals.

| Median time | Stock DuckDB | With DejaDuck | Faster |
|---|---:|---:|---:|
| First load after preparation | 14,573 ms | 236 ms | **62×** |
| Refresh | 8,787 ms | 50 ms | **175×** |
| Counting late shipments | 1,161 ms | 6 ms | **191×** |

Preparing the totals took **16,810 ms** on average. Including that time, stock DuckDB was quicker for one visit. **DejaDuck saved time by the second load on the same data.**

The late shipment query is part of the first load. It ran alongside the other dashboard pages. Refresh used the same instance and snapshot. Each speedup divides the two unrounded median times.

[View the graphic](dashboard.png) · [Enable summaries](../../../docs/summaries.md) · [Inspect the measured source](https://github.com/stacktakt/dejaduck/tree/e9653546c5d703696585bb26abcd093b075873e2)

## When preparation pays off

| Fresh loads on one snapshot | Stock | DejaDuck including preparation | Workers faster with DejaDuck |
|---|---:|---:|---:|
| 1 | 15,022 ms | 17,049 ms | 0 of 4 |
| 2 | 29,584 ms | 17,284 ms | 4 of 4 |
| 5 | 74,033 ms | 17,977 ms | 4 of 4 |

Each row averages the four workers’ totals for their first one, two or five fresh loads. We charge each worker its full publication time once and exclude intervening refreshes. Generating and ingesting the common fixture took 44,898 ms on average, excluded from both columns. Publication wrote an average of 20,126 bytes of summary Parquet per worker, excluding catalog metadata. A new snapshot requires another publication.

First loads read a median 1.36 GB from S3 with stock DuckDB and 0.76 MB with DejaDuck. Median successful GET counts were 4,732 and 8. Data volumes sum successful GET response lengths in decimal units.

## What we measured

- The dashboard has 26 charts across four pages. Some charts ask the same question, so there are 20 distinct SQL statements. The writer stores five sets of grouped totals in DuckLake for those statements to reuse.
- We compared the same dashboard with and without DejaDuck 20 times. Each configuration ran first in half of the pairs to balance the effect of run order.
- Four Linux AMD64 CodeBuild medium workers in us-west-2 each ran five pairs on 100M synthetic order lines and 25M shipments on Amazon S3 with their own local DuckLake metadata catalog.
- First-load p95 was 16,016 ms on stock DuckDB and 248 ms with DejaDuck. Refresh p95 was 9,166 ms and 57 ms respectively.
- Both arms used the stock Python wheel for DuckDB 2.0.1, revision `8d78114e90`, DuckLake `08089b16dc`, two engine threads, a 4 GB memory setting and the external file cache. Only the candidate loaded the development extension. Both read the same post-publication snapshot. The stock arm ran the original SQL on the source tables.
- Each arm started a fresh process and attached the lake before the first-load timer. The timer included four concurrent readers, transaction setup, a one-row fact probe per page, execution, fetching, typed fingerprints and commit. Refresh immediately repeated the SQL in that instance. Timings exclude process startup, extension loading, attach and separate plan checks. Upstream caches could be warm.
- All 20 distinct statements could use the five predefined summaries in a separate EXPLAIN check. This workload measures a covered dashboard. It does not estimate performance for arbitrary SQL. The feature is opt-in in [v0.2.0](../../../README.md#install-v020). These measurements used a pre-release build with the same optimizer and publisher source. See the [security requirements](../../../SECURITY.md).
- All **1,040 paired chart results matched** over 20 pairs × 26 charts × 2 phases. Each dashboard digest covers page and chart positions, output names and types, rows, duplicates, NULLs and explicit ordering. The runner sorts unordered results and rejects potentially truncated output. The files store one composite digest per pass.
- The median averages the middle two observations. Speedups divide unrounded medians. The p95 is the 19th sorted observation out of 20 and is descriptive because pairs share workers. The [earlier prototype](../prototype/README.md) used a different runner and build.

## Verify or reproduce

From the repository root run `python benchmark/results/published/check.py` offline. It checks the four saved worker files against SHA256SUMS, validates the paired runs and recalculates the timing tables. Each JSON file records hashes of the tested sources and binary.

For a local smoke test, [build the module](../../../README.md#try-it-locally) at the measured revision and run `python /path/to/dejaduck/benchmark/published_s3.py` from an empty working directory. With APPROVED_BUCKET unset, this uses local files, 1M order lines and one pair. It writes result.json.

An S3 rerun incurs charges. Use isolated AWS CodeBuild standard 8.0 medium workers in us-west-2 with Python 3.12, the pinned engine and the signed httpfs, ducklake and aws extensions. In each worker build the module with `python tools/build.py` and run [published_s3.py](../../published_s3.py) from a clean working directory. Set FIXTURES and APPROVED_BUCKET to the same dedicated private bucket and OFFSET to a different integer from 0 to 3 on each worker. Use CodeBuild’s actual build ID. Scope access to the synthetic runs prefix, set a timeout and enforce a budget. Preserve each result.json and remove all temporary objects and workers afterwards.

[Fixture](../../fixture.py) · [Dashboard SQL](../../dashboard.sql) · [Page assignments](../../pages.json) · [Summary definitions](../../summary_example.py)
