# Expanded SQL compatibility

Opt in after setting a scope and an approved DuckLake table list on each connection. Use the exact stock DuckDB version used to compile the module.

```sql
USE lake;
SET stacktakt_optimizer_scope='session';
SET stacktakt_optimizer_tables='lake.mart.sales,lake.mart.segments';
SET stacktakt_optimizer_mode='expanded';
SET stacktakt_optimizer_trace=true;
SELECT "s"."region", COUNT(DISTINCT "s"."buyer_id") AS buyers
FROM "mart"."sales" AS "s"
GROUP BY 1 ORDER BY 1;
```

The SQL runs as submitted. Repeat it and look for `exact_hit` on stderr. Try a compatible grouped query with a different filter and look for `hit`. A first load can cost more. Inspect your actual query mix before enabling this mode.

## Which work can be shared?

The original grouped path recognizes a single approved table with simple keys, SUM and COUNT. Expanded mode normalizes a limited set of aliases, literal filters on grouping keys, ordinal references, quotes and COUNT(*) expressions for this path. A shared intermediate is useful even when the next statement has a different final answer.

For other eligible queries the pre-optimizer checks the parsed SQL and the bound plan. It requires aggregation, a single DuckLake catalog and explicit approval for all scanned tables. Supported plans can include joins, distinct counts, dates, HAVING, CASE, MIN, MAX, AVG, and some subqueries and common table expressions. A function and operator allowlist limits eligibility. A query can still miss because of its plan, settings, data type or resource limits.

On an expanded exact miss the post-optimizer attaches a pass-through operator at the root. It observes the final typed rows in stream order. Its single consumer can slow the final pipeline. The result becomes eligible only after end of input and successful query end. Incomplete or rejected observations cannot serve hits. The hit path reuses a small typed answer with an execution-time DuckLake snapshot check. It never shares a complete answer between different SQL texts. Top-N ties can have multiple valid orders. Include a deterministic tiebreaker when it matters.

## Limits

- The default scope stays off. Session reuse stays on one connection. Use trusted-instance sharing only within one unchanged security context. Entries, including SQL literals, can remain in process memory after toggling settings. Close the entire instance before changing credentials or privileges. No independent authorization layer, durable cache or cross-process sharing is provided.
- The new exact path allows up to 128 small answers with an estimated 8 MiB combined allowance. Keys and bookkeeping incur an extra estimated charge in expanded mode. Individual entries still have a 512 KiB admission limit and at most 1,000 rows. The separate grouped pool has 16 slots and a 512-row cap. Neither allowance bounds total process memory.
- A different snapshot requires new work. No append-only maintenance is included. Try the original modes for comparison. Reuse is inappropriate for untrusted SQL, changing identities and users who require fresh recomputation of nondeterministic expressions. Avoid relying on this experiment for arbitrary SQL or security enforcement.
- Window plans, arbitrary user functions, general set operations, ordinary local tables, many parameterized statements, time travel, multi-catalog plans, oversize results, and transactions with local writes are outside the intended new path. Report unexpected hits or incorrect answers with the SQL shape and versions, excluding confidential data.
- The [validation report](../VALIDATION.md) distinguishes the current build from the historical expanded comparator.
