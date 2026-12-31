# Published DuckLake summaries on stock DuckDB

This experimental feature is available in [signed v0.2.0](../README.md#install-v020). Install the extension on the reader. For the writer, use [tools/publish.py](https://github.com/stacktakt/dejaduck/blob/v0.2.0/tools/publish.py) from the same tag. The writer only needs DuckDB and DuckLake.

Use this when several dashboard loads will read the same DuckLake snapshot. A trusted writer computes grouped totals once. A new DuckDB instance can then read those small DuckLake tables for its first query, even when the original table is on S3. Each chart sends its usual SQL. The reader runs entirely inside the loadable extension on stock DuckDB 2.0.1.

Publication still reads the source. Include that time when estimating the cost of a single load. A write requires a new publication for subsequent snapshots. See the [paired 100M-row S3 benchmark on stock DuckDB](../benchmark/results/published/README.md) for preparation costs and dashboard timings.

## Try the benchmark

After the [local build](../README.md#try-it-locally), run the following on a trusted development machine.

```sh
python tests/summaries.py
python benchmark/summary_example.py --lines 1000000 --reps 1
```

The example creates a disposable synthetic lake with one shipment per four order lines. It builds five summaries and checks that all 20 distinct statements can use them. Four concurrent readers execute the [26 charts](../benchmark/pages.json) on stock DuckDB, with in-memory sharing, and with publication enabled. Each trial opens a fresh instance before measuring first load and immediate refresh. The example checks the snapshot and typed result fingerprints on every run. It reports preparation separately in milliseconds, plus summary Parquet storage in bytes. It measures local files and excludes startup and attach. Use `--lines 100000000 --reps 3` for a larger, order-balanced run. The harness allows unsigned development modules in its local test process only.

## Publish from a trusted writer

Use a dedicated writer with DuckLake loaded, binary collation, no function overrides, no active transaction and DejaDuck disabled. Follow the [security requirements](../SECURITY.md). Only use tables whose data and policy are identical for the publisher and all readers. The host owns the reserved table names and generation value.

```python
from tools.publish import publish

# The writer already has the DuckLake catalog attached as lake.
generation = publish(writer, "lake", {
    ("gold", "fact_shipments"): [
        (["region", "on_time"], [], ["shipment_id"]),
    ],
})
```

Each tuple lists grouping columns, integer SUM columns and COUNT columns. Use `"*"` to count rows including NULLs. Supply one to four tuples per source, cheapest first. In this example a count by region and delivery status can serve both on-time and late counts. See [the dashboard definitions](../benchmark/summary_example.py) for a larger example.

The publisher writes all summaries in one DuckLake transaction. Names include the expected next snapshot, a fresh random identifier, a slot and the source table. A competing commit makes the names unreachable at the later snapshot. The publisher returns a generation only after checking the committed version. On failure discard the token, even if the tables were committed. Keep it with the lake and policy that produced it.

## Configure a dedicated reader

Load DejaDuck and DuckLake and attach the same lake on a fresh, trusted instance. Configure and lock the instance before handing out cursors. Never reuse an instance across tenants, effective roles or authorization policies. Reject initialization failures.

```python
import re

if not re.fullmatch(r"[0-9]+_[0-9a-f]{32}", generation):
    raise ValueError("Invalid generation")
host.execute("SET GLOBAL dejaduck_scope='session'")
host.execute("SET GLOBAL dejaduck_mode='shared'")
host.execute("SET GLOBAL dejaduck_tables='lake.gold.fact_shipments'")
host.execute(f"SET GLOBAL dejaduck_generation='{generation}'")
host.execute("SET GLOBAL lock_configuration=true")
with host.cursor() as reader:
    values = reader.execute("""
        SELECT current_setting('lock_configuration'), current_setting('dejaduck_scope'),
               current_setting('dejaduck_mode'), current_setting('dejaduck_tables'),
               current_setting('dejaduck_generation')
    """).fetchone()
    if values != (True, "session", "shared", "lake.gold.fact_shipments", generation):
        raise RuntimeError("Unexpected reader configuration")
    reader.execute("USE lake")
    sql = ("SELECT COUNT(shipment_id) AS shipment_count "
           "FROM gold.fact_shipments WHERE on_time = FALSE")
    print(reader.execute("EXPLAIN " + sql).fetchone()[1])
    print(reader.execute(sql).fetchall())
```

On a fresh reader the plan should scan a table named `__dejaduck_v1_…`. Repeated queries may use a completed in-memory result. The generation defaults to empty. Default shared mode keeps its existing small-table path below 100,000 estimated source rows.

## What the reader checks

- Only the existing shared matcher can select a summary. It must establish an approved direct table scan in a read-only DuckLake transaction with an exact snapshot match. The reader resolves a physical table in the same schema and catalog and checks every required dimension and measure type. It never derives a publication from a user view.
- Counts use BIGINT. Integer sums use DECIMAL(38,0) in Parquet to avoid rounding through DOUBLE. The reader casts them back to HUGEINT before combining groups. Empty counts return zero. Empty sums remain NULL.
- The first version supports additive measures, supported group keys and date buckets, and boolean equality on a stored key. For a grouped LIMIT the reader requires either an exact row bound that fits or a total order on the single grouping key. Selective date filters, joins and distinct counts cannot use these stored totals.
- A missing or stale publication leaves the base scan available. Ordinary result caching can still apply. A pinned reader can finish on its original snapshot while a new reader sees committed changes. Local writes prevent substitution. A query error or interruption while reading a selected summary propagates to the caller.
- Rebuild after any new snapshot, including corrections, deletes, compaction, schema changes and unrelated commits. Rotate readers to the new locked configuration. Retire old tables only after accounting for snapshot retention. Dropping tables also advances the snapshot, so clean up before publishing. There is no background writer or automatic cleanup.
