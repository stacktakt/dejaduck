# DejaDuck

DejaDuck (`dejaduck`) is an independent DuckDB extension that reuses results and intermediate calculations across DuckLake queries.

Two charts ask for delivered and undelivered sales. The second chart can use the grouped totals computed for the first. A refresh of the first chart can reuse its finished answer. This experimental C++ extension checks the DuckLake snapshot before either kind of reuse.

Each chart still submits its original SQL separately. The extension runs inside stock DuckDB 2.0.1 without a separate server, proxy or engine patch. MIT licensed. **[v0.1.0](https://github.com/stacktakt/dejaduck/releases/tag/v0.1.0)** is an experimental release. See the [validation report and limitations](VALIDATION.md) before enabling it.

## Install v0.1.0

Use **DuckDB 2.0.1** on Linux x86-64, Linux ARM64 or Apple Silicon. DejaDuck is an independent, experimental extension. The signed packages for this version live in a GitHub repository pinned to a specific commit. Run these commands in a trusted DuckDB CLI session.

```sql
SET allow_extension_repositories = 'allowed';
CREATE EXTENSION REPOSITORY dejaduck_v010
    WITH PREFIX 'https://raw.githubusercontent.com/stacktakt/dejaduck/ec84a9502101132ddb43f63a9f991d97bb7bcfea';
```

Check the displayed SHA-256 fingerprint before installing. Stop if it differs from this value.

```text
04000e7c9b92b213ea074591bffc64d9031f199757f8de879cf44537e6a7470c
```

Then run the following in the same session. Keep unsigned extensions disabled.

```sql
INSTALL ducklake;
LOAD ducklake;
INSTALL dejaduck FROM dejaduck_v010;
LOAD dejaduck FROM dejaduck_v010;
```

Reuse starts off. To try it on synthetic data, run [demo.sql](https://github.com/stacktakt/dejaduck/blob/v0.1.0/demo.sql) in an empty working directory after loading both extensions. Expect totals of 9, 9 and 3, then 14 after the insert. For your own workload, explicitly select approved DuckLake tables and use session scope. Read the [isolation requirements](https://github.com/stacktakt/dejaduck/blob/v0.1.0/SECURITY.md) before sharing an instance.

The signing key is specific to v0.1.0. Future releases use a separate repository name, URL and key. This release does not require a StackTakt account.

## How long does a dashboard take?

**Unreleased source build.** A trusted writer can now [publish grouped totals](docs/summaries.md) so a fresh instance of stock DuckDB 2.0.1 can answer covered DuckLake queries with unchanged SQL. This experimental option is off by default. It requires a separate preparation step. The signed v0.1.0 package only reuses work in memory.

**Released v0.1.0** reuses work on the same DuckLake snapshot. In the [original 100M-row S3 study](VALIDATION.md), the pre-release build cut mean immediate refresh time from 9.56 s to 52 ms. Mean first load went from 15.18 s to 13.71 s.

**Research prototype** on the same 26-tile dashboard cut median first load from **15.08 s to 258 ms** and median refresh from **9.57 s to 55 ms**. With the same SQL, the first load read 0.76 MB from S3, down from 1.36 GB. All 1,040 paired tile results matched stock DuckDB.

The prototype requires an experimental report runner, an engine build and five prebuilt summaries. Preparing them took **16.67 s on average**. Stock DuckDB was faster for one fresh load including preparation. By the second fresh load on the same snapshot, the prototype saved time on all four workers.

[See the paired timings, preparation costs, graphic and verification script](benchmark/results/prototype/README.md). The release and prototype studies used different runners and statistics. Each compares its build with stock DuckDB.

## Which new queries benefit?

In [a separate local prototype study](benchmark/results/adhoc/README.md), four different queries on 2M synthetic sales took **369 ms on stock DuckDB and 114 ms with prepared data** in one session. Building the summaries and processing one correction took 1.91 s. The benefit depends on how often readers can reuse that work.

The prototype accelerated covered filters, inner joins and windows over grouped sales. Detail queries were about even. Across 121 unpartitioned TPC-H and TPC-DS queries, it recorded zero first-pass hits and higher median suite times. These features are experimental and separate from the signed release.

## Validation

[Read the evidence](VALIDATION.md) or run `python3 benchmark/verify_evidence.py` from the repository root. The offline checker reads the saved measurements and needs only the Python standard library. For a new comparison, follow the [reproduction guide](benchmark/README.md).

The [shared mode](docs/shared.md) experiments measure first loads and refreshes separately. Reuse depends on the SQL shape, snapshot and trust boundary.

## Try it locally

Start in the project root on Linux AMD64, Linux ARM64 or macOS ARM64 with Python 3.12, a C++17 compiler and OpenSSL 3. The build verifies the hashes of DuckDB's published headers and static libraries. It does not build a custom DuckDB executable.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install duckdb==2.0.1 duckdb-cli==2.0.1
duckdb -no-init -bail -c 'INSTALL ducklake'
python tools/build.py
python tests/install.py
python tests/correctness.py
python tests/isolation.py
python tests/hybrid.py
python tests/expanded.py
python tests/shared.py
python tests/summaries.py
python benchmark/summary_example.py
python tests/adaptive.py
python tests/small_snapshot.py
python tests/replay.py
python tests/review.py
python tests/workload.py
```

The install test stages a temporary local repository, signs the build with a throwaway key and runs [demo.sql](demo.sql) in a fresh stock CLI with signature verification on. It checks that a damaged signature is rejected. The separate Python correctness suite loads your locally built binary in an isolated unsigned development process. Never enable unsigned loading for untrusted files.

### Check the community build

DuckDB's community workflow supplies `duckdb/` and `extension-ci-tools/` before invoking the [Makefile](Makefile). Our [Linux CI job](.github/workflows/native.yml) pins both checkouts, uses the release libraries from `tools/build.py` and runs the following checks with `DUCKDB_VERSION=v2.0.1`.

```sh
export DUCKDB_VERSION=v2.0.1
make configure_ci
make release
make test_release
python tests/correctness.py --community
python tests/summaries.py --community
```

The SQL test loads the module from `build/release/extension/dejaduck/` directly. The Python check exercises that same module against DuckLake, including reuse after a filter change and invalidation after a write.

### What to look for

The demo opts in for one table and lowers the row threshold for a four-row example.

```sql
USE lake;
SET dejaduck_tables = 'lake.sales.events';
SET dejaduck_scope = 'session';
SET dejaduck_mode = 'hybrid';
SET dejaduck_min_rows = 0;
SET dejaduck_trace = true;

SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE;
SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE;
SELECT SUM(amount) AS total FROM sales.events WHERE delivered = FALSE;
```

The first query returns **9** and stores both the grouped totals and final answer. The identical repeat returns **9** and logs `exact_hit`. The new filter returns **3** and logs `hit` for grouped reuse. Its plan checks DUCKLAKE_CURRENT_SNAPSHOT and uses the existing totals without a DUCKLAKE_SCAN. After a write adds 5, the original query returns **14** from a fresh scan. Trace messages go to stderr and contain event names only.

## Choose a mode

| Setting for `dejaduck_mode` | What gets reused |
|---|---|
| `grouped` (default) | Intermediate totals from compatible queries |
| `exact` | Small, complete results matching the original SQL and execution context |
| `hybrid` | Exact answers first, then grouped totals on a miss |
| `expanded` (experimental) | Hybrid plus broader exact reuse on eligible aggregate plans. See [expanded mode](docs/expanded.md). |
| `shared` (experimental) | Expanded plus [rollups and distinct counts at different date cutoffs](docs/shared.md). |

Every query goes through DuckDB. A hit still performs binding, validation and result conversion. Hybrid can add first-load overhead. Use the local demo to verify behavior, then compare with your own query mix. The mode alone does not enable reuse. The scope and approved table list must both be set.

## Where it fits

- For service deployments, follow the [instance isolation and configuration lock instructions](SECURITY.md#embedding-in-a-service). The default scope is `off` and the table list is empty. Set both on each participating connection. Use comma-separated, case-sensitive catalog.schema.table names without spaces. Run the queries as schema.table with the lake as the current database.
- Use `session` for one connection. Only use `trusted_instance` across connections in **one trusted security context** in the same DuckDB instance. Never share across tenants, users with different privileges, security policies or changing credentials. Shut down the instance to discard all state.
- The default minimum estimated source size is 10,000 rows. In shared mode, eligible single-table queries below 100,000 rows use final answers only. Setting the minimum to zero also disables this shortcut for small test fixtures. Use 100000 to restore the prior cutoff. A first query may cost more, particularly with selective predicates or many groups.
- In grouped, exact and hybrid modes, eligible shapes include aliased SUM and COUNT of integer columns, simple group keys, boolean equality filters and some date buckets. Grouped reuse requires matching intermediate groups and measures. Exact reuse applies only to the same restricted query family. Joins, DISTINCT, unsupported expressions, time travel, transactions with local writes and ordinary DuckDB tables fall back to their existing plans.
- In-memory reuse is bounded to one instance. On a source build, a locked host can also enable [published summaries](docs/summaries.md) in shared mode. A busy in-memory producer can time out and leave another reader to run its original query.

See [safety and compatibility](docs/design.md), [benchmark instructions](benchmark/README.md), and [release notes](docs/v0.1.0.md). The DuckDB C++ ABI is version-specific. Use the exact engine version above.


## Contributing

Use the [DuckDB checks](https://duckdb.org/docs/2.0/dev/building/build_configuration#tidy-check) and the repository configurations from DuckDB v2.0.1. After building, run the following from the repository root. Lint checks include all internal headers and treat warnings in project code as errors. The header filter selects this extension instead of vendored DuckDB files.

```sh
python -m pip install clang-format==18.1.8 clang-tidy==18.1.8
bash tools/lint.sh
```

Keep optimizations optional. Add a positive reuse test, near misses and a write invalidation test. Include the cost of the first query when reporting reuse gains. Keep external extension patches in their own upstream projects.

---

An open-source project by [StackTakt](https://stacktakt.com).
