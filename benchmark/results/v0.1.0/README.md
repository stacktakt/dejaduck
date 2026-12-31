# DuckLake dashboards on S3 · v0.1.0 candidate

A 100-million-line dashboard took 13.71 seconds on average with shared mode and 15.18 seconds on stock DuckDB in the follow-up. The same dashboard refreshed in 52 ms and 9.56 seconds respectively. These are synthetic, paired trials of one dashboard in a single trusted instance. All observations are included.

## Investigating the 21.47-second first load

In the original four trials the candidate took 13.23, 13.06, 13.56 and 21.47 seconds. The slow trial ran last. All four returned identical results, read 1,362,398,170 bytes, and recorded four grouped hits, three exact hits and one rollup hit. The slow trial used 26.92 CPU seconds versus 27.78–28.41 for the others, with 4,724 GETs versus 4,727–4,857. Extra CPU work, extra bytes and lost reuse do not explain the delay. Per-request durations were unavailable for that trial. Its exact cause remains unresolved.

The follow-up instrumented each page, process CPU time and HTTP requests. The three workers each ran a different configuration first. The slowest first load on each worker was its **first** dashboard, regardless of which build ran. The three slow runs had HTTP p99 durations of 101–109 ms versus 46–62 ms for the other 33 loads. The first assortment query (category revenue, index 7) took 9.53–9.75 seconds versus 4.00–5.51 seconds. All 170,208 logged responses were successful partial reads. No additional data was read. The pattern is consistent with variable remote read latency. It cannot identify the cause of the original late outlier.

| Configuration | First-load mean | Median | Maximum | Refresh mean |
|---|---:|---:|---:|---:|
| Stock | 15.18 s | 14.83 s | 20.26 s | 9.56 s |
| Archived expanded build | 14.24 s | 13.84 s | 18.87 s | 52.9 ms |
| Candidate, shared | 13.71 s | 13.26 s | 19.60 s | 52.0 ms |

Across **12 pairs**, the candidate beat stock on 11 first loads and all 12 refreshes. It beat the archived build on 10 first loads. All 624 candidate tile results matched stock. The mean first-load reduction versus stock was 9.7%. The immediate refresh ratio was 184×. Neither build made any refresh GETs. These results do not establish a tail-latency guarantee. As a sensitivity check, omitting the entire first rotation on each worker leaves nine balanced pairs with first-load means of 14.77 s stock, 13.83 s expanded and 13.23 s shared.

## Original seven jobs

These four-reader means include the original slow trial. The 250M mean depends heavily on one slow stock run. All 2,124 candidate outputs matched stock, including repeats and the concurrent append test. The four readers kept their original answers on snapshot 5. After the commit, all 26 tiles changed and matched stock on snapshot 6.

| Order lines | Pairs | Stock first | Shared first | Stock refresh | Shared refresh |
|---|---:|---:|---:|---:|---:|
| 60K | 4 | 128.1 ms | 121.9 ms | 54.6 ms | 25.1 ms |
| 10M | 4 | 1.69 s | 1.50 s | 947 ms | 26.6 ms |
| 100M | 4 | 17.05 s | 15.33 s | 8.87 s | 46.8 ms |
| 250M | 2 | 44.39 s | 32.48 s | 21.48 s | 69.7 ms |

At 60K, removing the duplicate tiles left little difference (130.3 vs 130.4 ms). Four changed filters after two seed queries **regressed** from 23.4 to 24.9 ms, losing all four trials. At 100M the original mean first load was slower than the archived build's 13.92 seconds. On a separate 1M-row fixture, 16 BI queries took 685 vs 511 ms and 40 date cutoffs took 1,003 vs 390 ms on the first pass. These measurements cannot predict arbitrary SQL performance.

## How to interpret the results

All measurements use synthetic data in Oregon (us-west-2) on Linux AMD64 CodeBuild standard 8.0 medium workers. Each dashboard has four page readers, 26 SQL submissions and 20 distinct statements. Each run uses two DuckDB threads, a 4 GB DuckDB memory setting, local DuckLake metadata and an enabled external file cache. Order lines have a quarter as many shipments. The clock starts after loading extensions, attaching the catalog and creating fixtures. It includes reader configuration, snapshot selection, a table probe, SQL execution and typed result checks. Each first pass uses a fresh DuckDB instance. The immediate refresh uses new cursors on that instance. This does not measure a full process startup.

All workers used stock DuckDB 2.0.1, DuckLake 08089b16dc and Python 3.12. Stock loads no optimizer. The candidate uses shared mode with a single trusted security context across dashboard connections. BI runs use a single session. Expanded is a historical binary with its own mode. Its comparison includes both implementation and configuration differences. SQL, page definitions and snapshot contents stay fixed within each pair. These trials measure elapsed time. They establish no S3 billing savings.

The first seven jobs used a local Linux AMD64 build. The three follow-up jobs used the [Linux AMD64 candidate](artifacts.json) from the native build pipeline. The optimizer source was identical. The binary digests differ, so we report the cohorts separately. The original workers ran four rotations except at 250M, which had two. The diagnostic workers varied the starting mode across three independent fixtures. Each ran four rotations, so each configuration occupied each position four times. Queries on a page retained their order.

## Inspect or reproduce

Start with the [public two-way runner](../../README.md). It compares the current build with stock and needs no historical binaries. The archived three-way scripts below document the exact study protocol. They require a separate comparator binary that is not distributed here.

- Run `python benchmark/results/v0.1.0/check.py` from the repository root. It validates the saved sample counts, grouped result fingerprints, snapshot change and request limits, then prints seconds per dashboard. Each fingerprint summarizes all typed query digests for one phase, preserving page contents and order within each page. The workers also compared each individual result before accepting a run.
- [Individual phases](rounds.csv) include wall and process CPU seconds, bytes, requests, optimizer events and a zero-based sequence within each worker. Pair by study, run, workload, phase and repetition. [Worker metadata](runs.json) records input and binary hashes, versions and the original result file checksums. The [diagnostics](telemetry.json) join on run and sequence. Samples contain elapsed and process CPU seconds. Page timings are cumulative from the start of a phase, with -1 for setup. Request durations are count, maximum, sum and p99 in microseconds followed by maximum milliseconds. Concurrent requests overlap. Counters are differences over the timed phase, where the host exposes them.
- The original dashboard [job matrix](dashboard/jobs.json) and [worker](dashboard/verify.py) use [these statements](../../dashboard.sql), [pages](../../pages.json) and [fixture](../../fixture.py). Copy these three inputs next to the worker. The follow-up uses [diagnostic.py](dashboard/diagnostic.py) as verify.py with CASE=main, LINES=100000000, REPS=4 and OFFSET=0, 1 or 2. The [BI worker](bi/verify.py) uses its adjacent fixture, SQL and module pins.
- The [build commands](dashboard/job.yml) expect an isolated CodeBuild project and private synthetic S3 bucket. Supply FIXTURES and APPROVED_BUCKET with the same bucket name, SOURCE_KEY beneath runs/, SOURCE_SHA for the input archive and EXPECTED_SHA256 for the candidate. The archive contains the worker, its inputs and trusted local modules named stacktakt_optimizer.duckdb_extension. Place the candidate at the root and the archived control under previous/ for dashboard runs. BI uses shared/ and expanded/. Preserve signature checks on deployed systems. The benchmark workers alone load unsigned local builds.
- These scripts preserve the historical build pins. Rebuilding without the archived comparator requires substituting a known baseline and updating the pins. Record any such run as a new comparison. Without CodeBuild the scripts run against local files. Remove the temporary project, role and synthetic bucket after collecting results.

## Resource accounting

The original jobs used 37 rounded worker minutes and logged 430,276 HTTP responses. The follow-up used 16 rounded minutes and logged 170,208 responses on three Intel Xeon Platinum 8488C workers. At the study assumptions of $0.01 per worker minute and $0.0000004 per logged response, estimated incremental costs were $0.54 and $0.23 respectively. This is a comparison estimate. It excludes storage, setup, writes, logs and other charges.
