# Original prototype study with prebuilt summaries

This is the first set of prototype measurements. The [latest S3 rerun and graphic](../prototype/README.md) use the same dashboard and a newer research build.

On a new DuckDB instance, the same 26 tiles took a median **15.03 s on stock DuckDB and 251 ms on the DejaDuck research prototype**. The prototype read 0.76 MB from S3 instead of 1.36 GB. Dashboard authors kept their SQL. The host prepared five summaries in advance and coordinated duplicate work across four pages.

**Availability.** These are research results. The [released extension](../../../README.md#install-v010) provides in-memory reuse. This experiment additionally used a C++ report runner, a preconfigured grouping, persistent aggregates and an experimental DuckDB aggregation change. Installing v0.1.0 alone does not reproduce these numbers.

| Dashboard time | Stock DuckDB median | Prototype median | Stock p95 | Prototype p95 |
|---|---:|---:|---:|---:|
| First load | 15.03 s | 251 ms | 15.91 s | 272 ms |
| Immediate refresh | 9.42 s | 61 ms | 10.23 s | 67 ms |

The first-load speedup of **about 60×** is the ratio of the two unrounded medians. The prototype completed first in all 20 pairs. Immediate refresh reused the same database instance and snapshot. The [original release study](../../../VALIDATION.md) reported means from another runner. The difference between its refresh time and this one cannot establish a version-to-version change.

## When preparation pays off

Building the summaries took **17.78 s on average** across four workers, read 1.36 GB from S3 and wrote about 22 KB of summary Parquet per worker. That time is separate from the table above. For one isolated dashboard starting with raw files, preparing the summaries can take longer than running the dashboard directly. Multiple fresh readers can use the same preparation. A data change requires a new validated publication.

The median first dashboard issued 8 S3 GETs with summaries and 4,733 on stock. Both immediate refreshes had zero median GETs. The runner shared three duplicate headline results. Its experimental dictionary optimization recorded zero eligible rows here. The comparison measures the combined configuration. It cannot assign the gain to a particular code change.

## What we measured

- Synthetic DuckLake on Amazon S3 in us-west-2 with a local metadata catalog, 100 million order lines and 25 million shipment rows. See the [generator](../../fixture.py), [20 SQL statements](../../dashboard.sql) and [four pages](../../pages.json).
- DuckDB 2.0.1 on Linux AMD64, DuckLake 08089b16dc, two DuckDB threads and a 4 GB memory limit. Four workers ran five pairs each. Execution order alternated, with each arm running first ten times. The 20 pairs share four workers, so the p95 is exploratory.
- Each arm started a fresh process and instance, loaded its dependencies and attached the same lake before timing. The dashboard clock covered reader creation, snapshot pinning, a one-row fact probe per page, execution, fetching, materialization and commit. It excluded process launch, attach, summary preparation and verification. Cold refers to the database instance. Shared upstream caches may still be warm.
- All **1,040 paired tile results** matched across first loads and immediate refreshes. Each dashboard fingerprint includes output positions, names, types, NULLs, values, duplicates and explicit row order. Unordered rows are sorted before comparison. The runner rejects truncated results.
- Median means the average of the two middle observations. The p95 is the 19th ordered value. S3 bytes are sums of GET response lengths. Timings describe this synthetic workload.

## Check the figures

Run `python benchmark/results/prototype/check.py` in the repository root. It needs only Python 3.12. It checks [80 dashboard observations](observations.csv), [worker metadata and preparation costs](workers.json), input hashes, paired order, snapshot agreement and stored fingerprints. It recomputes all reported medians. The experimental executable is outside this distribution, so the checker verifies recorded evidence only.

[Download the benchmark graphic](dejaduck-dashboard.png)

<img src="dejaduck-dashboard.png" width="520" alt="With prebuilt summaries, the research prototype loaded a 26-tile dashboard in 251 milliseconds versus 15.03 seconds on stock DuckDB. Summaries took 17.78 seconds on average to build.">
