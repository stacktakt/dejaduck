# Reproduce the measurements

Run `python benchmark/results/published/check.py` for the [stock DuckDB dashboard with published summaries](results/published/README.md). The report includes local and S3 reproduction steps.

Run `python benchmark/results/prototype/check.py` to verify both the [S3 prototype rerun](results/prototype/README.md) and the [original prototype study](results/prototype-original/README.md). The checker reports first loads, refreshes and the time for one, two and five fresh loads including summary preparation. It compares the recorded output fingerprints across studies.

The [local ad hoc study](results/adhoc/README.md) includes six sales queries and the TPC-H and TPC-DS coverage results. Run `python benchmark/results/adhoc/check.py` for that study. The instructions below cover the released extension.

Use [the offline checker](../VALIDATION.md#verify-the-evidence) to inspect the saved measurements. To collect new results, follow the [build instructions](../README.md#try-it-locally) with DuckDB 2.0.1 and the matching DuckLake extension. Run all commands below from the repository root. Only use a module you built yourself or independently verified.

## Quick local dashboard

```sh
python tests/workload.py
python benchmark/run.py --shared-only --lines 60000 --reps 4 > dashboard.jsonl
python benchmark/report.py dashboard.jsonl
```

The runner creates a temporary local DuckLake fixture, checks all 26 outputs against stock, alternates the order of the two configurations and records both passes. The [SQL](dashboard.sql), [page order](pages.json) and [generator](fixture.py) define the synthetic workload. Without `--shared-only`, the runner also compares grouped, exact and hybrid modes with one and four readers. Local timings depend on hardware and cache state.

## SQL suites and reliability

[Public SQL instructions](public/README.md) cover TPC-H, TPC-DS, ClickBench and synthetic BI queries. ClickBench requires a separate download of a public data partition. The [stress tests](../tests/stress/README.md) include the randomized SQL generator and concurrent appends.

For a fresh reliability run on Linux AMD64, use the following commands. On other platforms replace the target directory and use the local equivalent of sha256sum.

```sh
export BINARY="$PWD/build/linux_amd64/dejaduck.duckdb_extension"
export EXPECTED_SHA256=$(sha256sum "$BINARY" | cut -d' ' -f1)
export MODE=shared
python tests/stress/boundaries.py
python tests/stress/differential.py
python tests/stress/concurrency.py
SMALL_SNAPSHOT=1 COMMITS=120 python tests/stress/concurrency.py
```

The generated results go to tests/stress/results. The published randomized records replace generated SQL with statement fingerprints. The seed and generator are public. The [coverage verifier](public/verify.py) compares ordered and multiset result fingerprints for each first pass and repeat.

## Optional S3 run

This step incurs AWS charges. Choose an isolated, disposable prefix in your own bucket and set a spending limit. Use credentials scoped to that prefix. Configure the AWS credential chain outside the repository. Replace the bucket, region and scale as needed.

```sh
duckdb -no-init -bail -c 'INSTALL httpfs; INSTALL aws'
python benchmark/run.py --shared-only --lines 100000000 --reps 4 \
  --s3 s3://your-bucket/optimizer-bench/ --region us-west-2 > s3.jsonl
python benchmark/report.py s3.jsonl
```

The runner prints a unique prefix to standard error. Remove that run's synthetic objects after use. The public two-way runner uses the same SQL and dashboard shape. The archived [three-way study](results/v0.1.0/README.md) also included a historical comparator, instrumentation and additional scenarios. Its worker scripts document the original protocol and require the original binary pins. Keep new results separate from the recorded trials.
