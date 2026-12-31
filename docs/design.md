# Correctness and limits

The pre-optimizer inspects one bound plan and the select statement. It checks the catalog, direct source, projected measures, supported dimensions, transaction and settings before binding a replacement. It keeps the original plan when eligibility or output types fail. The input SQL stays unchanged. Inside DuckDB the extension builds and binds a new logical plan.

In grouped mode, on a miss the caller performs grouping in its own transaction. A materialized CTE feeds the final aggregation and a volatile capture function observes the typed intermediate rows. A window count protects against publishing partial results. On a hit the new plan reads a typed list of structs while checking the DuckLake snapshot. Boolean predicates apply after grouping by the flag. COUNT states combine with SUM and coalesce to zero on empty input. Nulls and duplicate rows matter.

The grouped key includes the attached catalog and table identity, snapshot, approved sources, scope, generated aggregation and, for session reuse, connection ID. An older read transaction may still consume the matching older entry. A new snapshot forces new work even if an unrelated table changed. Session and snapshot checks run again during execution. A context change at that point raises an error. There is no automatic retry on interruption, OOM or a changed execution context.

## Native final answers

This section covers the grouped, exact and hybrid values of `dejaduck_mode`. See [expanded](expanded.md) and [shared](shared.md) for the additional rules and the physical observer. Unrecognized modes bypass the rewrite. Enabling a mode does not expand source eligibility. A query must pass the existing checks for direct DuckLake tables, approved aggregates, supported filters and transaction state. Require one fixed trusted principal per shared instance. The caller controls SQL settings. They are performance options and do not establish identity.

Both new modes first check a final-answer key for the same catalog and table identifiers, approved sources, scope, session where applicable, snapshot, supported order and arithmetic settings, timezone, calendar, output types and SQL text. The key may retain SQL literals in memory. The lookup is local to one database instance. A hit produces typed rows via a bound read function and reapplies supported ORDER BY terms by projected column position. On a miss, exact mode runs the eligible query with a final capture. Hybrid first tries the existing grouped path and wraps the result in that same capture. The requested SQL never passes through a client cache.

The capture counts all rows after grouping and LIMIT. It only publishes a complete typed result with a verified snapshot. An empty grouped output produces no capture event. Results at a LIMIT boundary are declined even if the actual cardinality happens to equal the limit. A timeout waiting for another producer leaves the caller on the original plan. Readers poll for up to twenty 5 ms intervals. Bound reads and captures recheck the connection, mode, snapshot, approved tables and scope. An execution context change throws an error. Writes create new snapshot keys. Readers pinned to an older snapshot can keep using older entries.

## Memory and scope

| Pool | Entries per database | Row limit per entry | Estimated byte limits |
|---|---:|---:|---|
| Grouped totals | 16 | 512 | 512 KiB per entry, up to 8 MiB |
| Final answers | 32 | 1,000 | 512 KiB per entry, 8 MiB across entries |

The final-answer pool evicts least recently used idle entries and reserves headroom for a new entry. Active producers and readers cannot be evicted. The grouped pool retains its original idle-entry policy. Setting the scope to off or changing modes does not purge old entries. They can remain until eviction or database shutdown. The minimum DuckDB memory limit for eligibility is 128 MiB. These limits **do not bound total process memory**. The C++ pools are outside buffer-manager accounting. The weight estimate covers row data and excludes keys, allocator overhead, per-query copies and execution memory. Keep the table list small. A query can use substantial working memory before admission is checked.

No TTL or background invalidation service is required for snapshot freshness. Permission revocation and mutable policies are outside that guarantee. Use a fresh instance when identity, rights or trusted settings change. Avoid nondeterministic ordering and truncated output when checking equal answers. SQL with ties may return any valid tie order.

## Compatibility

**DuckLake.** Local tests with DuckDB 2.0.1 and DuckLake 08089b16dc cover direct attached DuckLake tables, overlapping snapshots, insert, update, delete, rollback, schema changes, detach and reattach, cache pressure and four readers. The guard does not model external authorization or policy changes. Restrict use to trusted SQL, one principal and a fixed catalog environment. In-memory results stay in the instance. Only an explicit [summary publication](summaries.md) lets fresh instances use stored aggregates.

**OpenIVM.** Optional and independent. With OpenIVM v0.2.0 on Linux x86-64, the test creates a materialized view, changes the base table, explicitly refreshes and checks the view. The optimizer neither maintains nor selects materialized views automatically.

```sh
duckdb -no-init -bail -c 'INSTALL openivm FROM community'
python tests/correctness.py --ivm
```

**Failure tests.** The local isolation suite runs two read transactions across eight commits, checks a new connection defaults to off, resets scope, interrupts a scan and checks refill before reuse. A 900-group result and a three-group result with oversized strings both exercise refusal. The signed installation test verifies that a damaged update fails, the prior copy still loads and a restored artifact installs in a fresh CLI process.

**Function resolution.** A scoped macro can expand to an aggregate plus another expression. Applying the same expression to an intermediate result could change the answer. The optimizer checks the relevant names in the request catalog before reuse and declines the rewrite for shadowed functions. The regression covers SUM, COUNT, a previously populated entry, another reader and removal of the override.

**Concurrent ingestion.** In a synthetic S3 test with 10 million order lines, all four readers kept their original results during an atomic insert of 100,000 order lines and 25,000 shipments. The next refresh saw a new snapshot and all 26 outputs matched the new stock results. Longer-running ingestion, sustained memory pressure and changing permissions still require evaluation. Native CI on Linux AMD64, Linux ARM64 and macOS ARM64 checked local fixtures and disposable signing keys. The current narrow query recognizer does not establish equivalence for every DuckDB expression or every extension combination.


**Operator overrides.** Replacing the division operator with a macro can change a result without changing its SQL or output type. Both new modes check that division resolves to built-in functions before reuse. The suite warms an answer, overrides division, checks new and repeated queries, drops the macro and verifies the original answer again.

## Execution lifetime and prepared statements

Each grouped or final capture owns a single execution. The first chunk records the active query ID and the expected row count under the entry mutex. A later chunk from a different query ID, an inconsistent count or an overrun abandons the entry and wakes waiting readers. The physical pass-through additionally requires a clean query end. A complete result may be read by later queries only after the existing context checks. Each key field is length-prefixed, including the table list, SQL, settings and result types. Both final-answer paths use one settings list.

On stock DuckDB 2.0.1 the SQL PREPARE and EXECUTE forms in tests/replay.py bypass reuse. The test interrupts a parameterless prepared aggregate, retries it, warms a peer connection, prepares again and verifies a subsequent commit. This does not establish that cancellation happened between capture chunks. The execution guard is defensive even if future planning behavior changes. A context mismatch on a previously bound read still raises rather than serving an old result.

Plain EXPLAIN can inspect completed entries but never creates a producer or waits for a fill. An I/O exception during optional pre-optimization leaves the original plan in place. Execution errors, cancellation and internal failures are not converted to successes.
