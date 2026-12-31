# A fresh 26-tile dashboard in 258 ms with prebuilt summaries

The DejaDuck research prototype loaded a 26-tile dashboard in **258 ms** on a fresh instance. Stock DuckDB took **15.08 s** with the same SQL. The first load read **0.76 MB** from Amazon S3 with the prototype and **1.36 GB** with stock DuckDB.

**The tradeoff is preparation.** A host built five summaries in advance, taking **16.67 s on average**. Stock DuckDB finished sooner for one fresh load. By the second fresh load on the same snapshot, the prototype had saved time on all four workers.

| Dashboard time | Stock DuckDB median | Prototype median | Stock p95 | Prototype p95 |
|---|---:|---:|---:|---:|
| First load | 15.08 s | 258 ms | 15.84 s | 278 ms |
| Immediate refresh | 9.57 s | 55 ms | 10.48 s | 64 ms |

The prototype finished first in all 20 pairs for both phases. The unrounded medians give a **59× first-load speedup** and a **173× refresh speedup**, rounded to the nearest whole number. Refresh used the same instance and snapshot.

## When the summaries pay off

| Fresh dashboard loads on one snapshot | Stock DuckDB | Prototype including preparation | Workers faster with prototype |
|---|---:|---:|---:|
| 1 | 15.19 s | 16.93 s | 0 of 4 |
| 2 | 30.02 s | 17.19 s | 4 of 4 |
| 5 | 75.75 s | 17.96 s | 4 of 4 |

For each worker we summed its first one, two or five fresh loads and added its measured preparation time once for the prototype. The table shows the **mean of the four worker totals**. This calculation excludes the intervening refreshes, shared ingestion and process startup. When data changes, the host must validate the summaries for the new snapshot before readers reuse them.

Preparing the summaries read 1.36 GB and stored about 22 KB of Parquet per worker. A fresh dashboard issued a median of 4,733 S3 GETs on stock and 8 on the prototype. Both immediate refreshes had zero median GETs. Data volumes use decimal units and count GET response lengths.

## What changed in this rerun

We reran the [original dashboard study](../prototype-original/README.md) on research revision `e48a09a`, which includes the new planner for ad hoc SQL. The dashboard's unpartitioned tables cannot use its automatic index. The runner used the same five summaries, one configured grouping and three shared headline results as before. The experimental dictionary optimization processed zero eligible rows. This comparison measures the combined build against stock. It cannot isolate the effect of a single change. See the [separate ad hoc study](../adhoc/README.md) for new filters, joins and windows.

The [released extension](../../../README.md#install-v010) provides in-memory reuse. These research figures also require persistent summaries, a C++ report runner and an experimental DuckDB build. The [v0.1.0 study](../../../VALIDATION.md) used a different runner and reports means.

## How we measured

- Synthetic DuckLake on Amazon S3 in us-west-2 with a local metadata catalog, 100 million order lines and 25 million shipment rows. See the [generator](../../fixture.py), [20 SQL statements](../../dashboard.sql) and [four pages](../../pages.json).
- DuckDB 2.0.1 on Linux AMD64 with DuckLake 08089b16dc, two DuckDB threads and a 4 GB memory limit. Four workers ran five pairs each. Order alternated, with each arm first ten times. The median averages the two middle observations. The p95 is the 19th ordered observation. The 20 pairs share four workers, so the p95 is exploratory.
- Each arm started a fresh process and database instance, loaded dependencies and attached the lake before timing. The clock covered reader creation, snapshot pinning, one fact-row probe per page, execution, fetching, materialization and commit. It excluded startup, attach, summary preparation and verification. Upstream caches may still be warm.
- **All 1,040 paired tile results matched** across first loads and refreshes. Each dashboard fingerprint includes tile positions, column names, types, NULLs, values, duplicates and explicit row order. The runner sorts unordered rows and rejects truncated results. The fingerprints also matched the earlier study.

The rerun cost an estimated **$0.28** at [CodeBuild](https://aws.amazon.com/codebuild/pricing/) and [S3](https://aws.amazon.com/s3/pricing/) list rates in Oregon. This covers 23 rounded medium build minutes, 106,720 logged GETs, 664 writes and temporary storage. Four attempts stopped during dependency installation. They account for four of the 23 minutes and contributed no dashboard samples. The estimate excludes minor control requests and billing adjustments.

## Check the figures

Run `python benchmark/results/prototype/check.py` from the repository root with Python 3.12. It verifies the [80 dashboard observations](observations.csv), [worker metadata and preparation costs](workers.json), input hashes, paired order, snapshot agreement and stored fingerprints. It checks both sets of measurements offline. The experimental executable is outside this distribution.

[Download the benchmark graphic](dejaduck-dashboard.png)

<img src="dejaduck-dashboard.png" width="520" alt="With prebuilt summaries, the prototype loaded a 26-tile dashboard in 258 milliseconds versus 15.08 seconds on stock DuckDB. Summary preparation averaged 16.67 seconds.">
