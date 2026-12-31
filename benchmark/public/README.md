# Reproduce the local checks

Use a fresh checkout and the same stock DuckDB 2.0.1 build as the extension. Run from the project root after the main build. The scripts only enable unsigned mode for local test modules. Use modules you built or independently verified. Do not pass untrusted binaries.

```sh
export BINARY="$PWD/build/linux_amd64/stacktakt_optimizer.duckdb_extension"
export EXPECTED_SHA256=$(sha256sum "$BINARY" | cut -d' ' -f1)
python tests/workload.py
python benchmark/compare.py dashboard --out dashboard.json
duckdb -no-init -bail -c 'INSTALL tpch; INSTALL tpcds'
python benchmark/public/make_tpc.py tpch 0.1
python benchmark/public/make_tpc.py tpcds 0.1
python benchmark/public/make_click.py
python benchmark/public/make_bi.py
REPS=1 python benchmark/public/run.py clickbench tpch tpcds bi
python benchmark/public/verify.py benchmark/public/delayed/*.jsonl
python benchmark/compare.py ranked --out ranked.json
```

Change the platform path for ARM64. On macOS use `shasum -a 256`. The scripts use a local DuckLake catalog. They neither provision infrastructure nor use AWS credentials. ClickBench downloads the pinned DuckDB schema and queries plus one public Parquet partition and verifies their SHA-256 values. The generators refuse to overwrite an existing dataset. Retain the generated files and rerun the comparison scripts only. Each coverage run replaces the corresponding JSONL measurements, so save prior results first.

## What the runs mean

The dashboard has 60,000 order lines and 15,000 shipments. Four cursors execute 26 tiles on two DuckDB threads in a single process. The test includes transaction setup, snapshot pinning, query execution, result transfer and digest calculation. It excludes opening the database, loading the extension and configuring the global scope. Each trial uses a new DuckDB instance, followed by an immediate repeat. File caching is on. The script compares names, types and rows against stock, sorts only unordered output and rejects saturated limits.

The public query study measures 22 TPC-H and 99 TPC-DS queries at scale 0.1 from DuckDB's own generators and 43 ClickBench queries against one million rows. The 16 synthetic BI queries are separate. This is a coverage study, not an audited TPC result. One thread executes every query before repeating the sequence. Each query records its SQL digest in the metadata and ordered and multiset result digests in the raw file. The verifier flags any difference, including ordering. Look for a first-pass `projection_hit` on the 35th ClickBench statement. Hits in unrelated suites are not implied.

The ranked experiment uses unchanged ClickBench statements 34 and 35 in file order. The first computes the most common URLs and the second adds a constant grouping label. The experiment measures both queries and their combined elapsed time. This pair was chosen after examining overlap. Its speedup must not be generalized to the rest of the suite.

Both targeted comparisons use 12 trials by default and rotate all permutations of the execution modes. Set `PREVIOUS` to the absolute path of the earlier shared binary to include that comparator. The coverage script checks its archived Linux AMD64 hash. For a local rebuild of the earlier source set `PREVIOUS_SHA256` to the independently verified digest for that build. Set `PREVIOUS_MIN_ROWS` if that comparison build uses a different default than 100000. Leave the comparator variables unset for stock versus current.

The full study needs no StackTakt account, warehouse router or SQL proxy. For S3 follow the [separate dashboard instructions](../README.md) and set a spending limit first. Local timings do not establish S3 performance or cost reductions.
