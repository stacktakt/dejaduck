# Additional local checks

From the repository root, choose your native platform and check the binary digest against the build under review. Use an isolated environment with DuckDB 2.0.1 and DuckLake installed. These checks only create temporary local data. No test requires credentials.

```sh
export BINARY="$PWD/build/linux_amd64/stacktakt_optimizer.duckdb_extension"
export EXPECTED_SHA256=$(sha256sum "$BINARY" | cut -d' ' -f1)
export MODE=shared
python tests/stress/boundaries.py
python tests/stress/concurrency.py
python tests/stress/differential.py
```

Keep the resulting CSV and JSON files under tests/stress/results for review. The differential test generates 2,400 distinct SQL statements across six data states with seed 104729. It compares two executions of each with stock. The concurrency test pins four readers while a separate writer commits 120 batches. These tests deliberately lower the row threshold to exercise cache eligibility on small synthetic data. Run tests/adaptive.py to check threshold behavior separately.

To stress the small-table snapshot path, run the following with the same binary and digest.

```sh
MODE=shared SMALL_SNAPSHOT=1 COMMITS=120 python tests/stress/concurrency.py
```

Four readers each hold an explicit transaction open across a writer commit. The fixture grows from 60,000 to 84,000 rows. The test requires exact fills, hits, overlapping readers and writes, correct answers for old and new snapshots, and no grouped fills.
