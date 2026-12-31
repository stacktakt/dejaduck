# Sharing work across different queries

This experimental mode includes [expanded](expanded.md) and adds three ways to answer different SQL statements in a trusted DuckLake session. Each statement still runs through the stock DuckDB optimizer. There is no view catalog, persistent storage or coordination of future queries. Reuse is off until you choose a scope and approve the tables.

## Try it

Use a table in the current DuckLake catalog with integer sales amounts, integer customer IDs, a DATE, and simple region and channel columns. Measure the default and the previous 100,000-row threshold on your workload. The contract tests use a smaller fixture.

```sql
USE lake;
SET stacktakt_optimizer_tables='lake.mart.sales';
SET stacktakt_optimizer_scope='session';
SET stacktakt_optimizer_mode='shared';
SET stacktakt_optimizer_trace=true;

SELECT region, channel, SUM(cents) AS revenue, COUNT(buyer) AS orders
FROM mart.sales GROUP BY 1,2 ORDER BY 1,2;

SELECT region, SUM(cents) AS revenue
FROM mart.sales GROUP BY 1 ORDER BY 1;
```

Look for `rollup_hit` on the second statement. A completed breakdown by region and channel can supply totals by region or channel. The requested measures must be a subset of the stored measures. The extension maps each measure to its original state column. COUNT and integer SUM can be combined in this way. A distinct count generally cannot. Compatible IN lists on a grouping column and ISO date comparisons can reuse raw grouped keys. An ordinary same-grain hit still logs `hit`.

A separate rule supports distinct buyers above or below a date cutoff.

```sql
SELECT region, COUNT(DISTINCT buyer) AS buyers FROM mart.sales
WHERE sold_on >= DATE '2025-01-01' GROUP BY 1 ORDER BY 1;
SELECT region, COUNT(DISTINCT buyer) AS buyers FROM mart.sales
WHERE sold_on >= DATE '2025-02-01' GROUP BY 1 ORDER BY 1;
SELECT region, COUNT(DISTINCT buyer) AS buyers FROM mart.sales
WHERE sold_on >= DATE '2025-03-01' GROUP BY 1 ORDER BY 1;
```

The first cutoff runs through the existing path. On a different cutoff in the same family, the extension groups each buyer by their last date in each region, then counts buyers by last date. A buyer qualifies if their last date passes the cutoff. The third statement can sum these counts and log `range_hit`. For upper bounds it builds separate counts by earliest date. One buyer contributes at most once per group. NULL IDs are excluded from counts while preserving groups with only NULL IDs. The rule accepts a single COUNT DISTINCT on an integer column and at most one ordinary grouping key. Two-sided distinct ranges cannot use these summaries. An unchanged SQL repeat can log `exact_hit`.

## Small inputs

At the default 10,000-row minimum, a single approved source estimated between 10,000 and 99,999 rows uses only the narrow aggregate recognizer. On a miss, a physical observer collects the original plan's final rows. Only successful, complete streams below the SQL limit and within the existing result budget can be reused. Repeats still validate the snapshot. There is no grouped precomputation in this band. Joins and other multi-source queries follow the normal eligibility rules. Setting the minimum to 0 requests full sharing on tiny fixtures.

## Reusing ranked counts

```sql
SELECT region, count(*) AS n FROM mart.sales GROUP BY region ORDER BY n DESC LIMIT 5;
SELECT 7, region, count(*) AS n FROM mart.sales GROUP BY 1, region ORDER BY n DESC LIMIT 5;
```

The second query can prepend an integer label to the first answer. The optimizer checks the resolved column and table, a single unfiltered grouped COUNT(*), descending order on that count, a constant limit of 1–999 and no offset. A positive match uses the same snapshot, settings and trust boundary. The producer must run first. Its TopN reads one extra group behind an outer limit. A tie in the visible counts or at the cutoff prevents reuse. Unsupported plans and missing answers execute normally. Equal counts have no specified secondary ordering in SQL. The observer does not make those ties deterministic. The consumer emits `projection_hit`. This is a narrow rule for ranked counts, with no reuse of arbitrary joins or subqueries.

## Tradeoffs and trust

- The 16 grouped entries can supply rollups only after completion. A consumer can miss if it arrives too early. No engine scheduler or batch API is assumed. Large or ineligible results can fall back to normal execution or finish without retention.
- The date rule retains at most two additional tables of up to 4,096 rows and an estimated 4 MiB each, plus up to 32 boundary observations. These are separate from the estimated 8 MiB exact pool. The estimates exclude transient aggregation, sorting, allocator overhead and other DuckDB memory. Building the complete date distribution can cost more than one selective scan. Measure skew and high-cardinality cases before enabling.
- The rules identify the approved source, catalog, snapshot, scope and session where applicable. They do not manage privileges or refresh materialized views. Use session scope unless every connection has identical trusted access. Close the instance before changing access. Do not use with arbitrary untrusted SQL. Writes require new work. A hit in the same instance says nothing about a fresh process.
- Test with `python tests/shared.py`. Inspect the actual SQL trace when measuring. Compare the complete first sequence including misses, the first statement alone, and subsequent repeats separately. A high hit count does not guarantee a faster workload.

## Small dashboard first loads

On eligible small tables, the first execution still scans the data and records the final answer. Repeated statements can reuse the result within the selected scope. In an explicit read transaction the optimizer remembers one pinned DuckLake version per connection, keyed by transaction and catalog. A change of catalog requires a fresh lookup. Autocommit queries still look up their own version. Every replay rechecks the snapshot and context.

For short-lived sessions with no repeat traffic, try `SET stacktakt_optimizer_min_rows=100000` to skip small scans. This also gives up refresh hits for those scans. Compare both passes against stock on your own data. See the [reproduction guide](../benchmark/README.md).

### Opt-in adaptive capture

For short-lived connections, enable the following after configuring approved tables and session scope.

```sql
SET stacktakt_optimizer_mode = 'shared';
SET stacktakt_optimizer_adaptive = true;
```

For a small single-source scan at or above the positive row threshold and below 100,000 estimated rows, the first planning request for a SELECT records a fingerprint and runs the original plan. The next matching request can store a result. A third can hit. Trace events for a simple eligible query are `deferred`, `exact_fill` and `exact_hit`. Leave this setting off if the first refresh matters more than reducing one-off writes.

Each connection remembers at most 128 distinct SQL fingerprints in insertion order, about 1 KiB of fingerprint storage on a 64-bit build. These hints can outlive a transaction or a settings change. A repeated fingerprint or a collision only triggers normal eligibility checks. No fingerprint identifies cached rows. Snapshot, table, settings, write and session checks still govern reuse. A deferred query can be ineligible on a later execution.

The option defaults to false. Trusted instances keep eager capture because another connection can reuse the first result. Large scans, a zero row threshold and other optimizer modes retain their existing behavior. Never broaden access to improve cache hits.
