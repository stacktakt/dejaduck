# DejaDuck

DejaDuck (`dejaduck`) is an independent DuckDB extension that reuses results and intermediate calculations across DuckLake queries.

Two charts ask for delivered and undelivered sales. The second chart can use the grouped totals computed for the first. A refresh of the first chart can reuse its finished answer. This experimental C++ extension checks the DuckLake snapshot before either kind of reuse.

Each chart still submits its original SQL separately. The extension runs inside stock DuckDB 2.0.1 without a separate server, proxy or engine patch. MIT licensed. **[v0.2.0](https://github.com/stacktakt/dejaduck/releases/tag/v0.2.0)** is an experimental release. See the [validation report and limitations](VALIDATION.md) before enabling it.

## Install v0.2.0

Use **DuckDB 2.0.1** on Linux x86-64, Linux ARM64 or Apple Silicon. DejaDuck is an independent, experimental extension. The signed packages for this version live in a GitHub repository pinned to a specific commit. Run these commands in a trusted DuckDB CLI session.

```sql
SET allow_extension_repositories = 'allowed';
CREATE EXTENSION REPOSITORY dejaduck_v020
    WITH PREFIX 'https://raw.githubusercontent.com/stacktakt/dejaduck/67180664e641c4bbd674f6484c753148a011d329';
```

Check the displayed SHA-256 fingerprint before installing. Stop if it differs from this value.

```text
3631abb4f6867e8de456dab6664ea5205a4b1419250053529e5953e77f781822
```

Then run the following in the same session. Keep unsigned extensions disabled. To upgrade from an earlier version, start a fresh DuckDB process and use `FORCE INSTALL dejaduck FROM dejaduck_v020;` in place of the DejaDuck install line below.

```sql
INSTALL ducklake;
LOAD ducklake;
INSTALL dejaduck FROM dejaduck_v020;
LOAD dejaduck FROM dejaduck_v020;
```

Reuse starts off. To try it on synthetic data, run [demo.sql](https://github.com/stacktakt/dejaduck/blob/v0.2.0/demo.sql) in an empty working directory after loading both extensions. Expect totals of 9, 9 and 3, then 14 after the insert. For your own workload, explicitly select approved DuckLake tables and use session scope. Read the [isolation requirements](https://github.com/stacktakt/dejaduck/blob/v0.2.0/SECURITY.md) before sharing an instance.

[Release notes and package verification](https://github.com/stacktakt/dejaduck/releases/tag/v0.2.0) · [How to publish and use summaries](https://github.com/stacktakt/dejaduck/blob/v0.2.0/docs/summaries.md)

The signing key and repository name are specific to v0.2.0. This release does not require a StackTakt account.

### Install v0.1.0

For the previous version, use the [original installation instructions and fingerprint](https://github.com/stacktakt/dejaduck/blob/v0.1.0/README.md#install-v010). Its in-memory reuse works within a single instance.

## 62× faster dashboard loads with DejaDuck

**[Published summaries](docs/summaries.md) · available in signed v0.2.0**

Our DuckLake dashboard opened in **236 ms** once the totals were ready. The same SQL took **14,573 ms** on stock DuckDB 2.0.1 without DejaDuck. For example, DejaDuck counted on-time and late shipments in advance so both charts could reuse the totals.

| Median time | Stock DuckDB | With DejaDuck | Faster |
|---|---:|---:|---:|
| First load after preparation | 14,573 ms | 236 ms | **62×** |
| Refresh | 8,787 ms | 50 ms | **175×** |
| Counting late shipments | 1,161 ms | 6 ms | **191×** |

Preparing the totals took **16,810 ms** on average. Including that time, stock DuckDB was quicker for one visit. **DejaDuck saved time by the second load on the same data.**

Every chart matched stock DuckDB in our test with synthetic data on Amazon S3. [See the graphic, benchmark details and reproduction steps](benchmark/results/published/README.md).

This option is off by default. A trusted writer publishes grouped totals for a specific snapshot. Dashboard SQL stays the same. The benchmark used a pre-release build with the same optimizer and publisher source as v0.2.0.

**Earlier results** · [v0.1.0 validation](VALIDATION.md) and the [research prototype](benchmark/results/prototype/README.md) used different builds and measurement methods.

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
- In-memory reuse is bounded to one instance. In v0.2.0, a locked host can also enable [published summaries](docs/summaries.md) in shared mode. A busy in-memory producer can time out and leave another reader to run its original query.

See [safety and compatibility](docs/design.md), [benchmark instructions](benchmark/README.md), and [release notes](docs/v0.2.0.md). The DuckDB C++ ABI is version-specific. Use the exact engine version above.


## Contributing

Use the [DuckDB checks](https://duckdb.org/docs/2.0/dev/building/build_configuration#tidy-check) and the repository configurations from DuckDB v2.0.1. After building, run the following from the repository root. Lint checks include all internal headers and treat warnings in project code as errors. The header filter selects this extension instead of vendored DuckDB files.

```sh
python -m pip install clang-format==18.1.8 clang-tidy==18.1.8
bash tools/lint.sh
```

Keep optimizations optional. Add a positive reuse test, near misses and a write invalidation test. Include the cost of the first query when reporting reuse gains. Keep external extension patches in their own upstream projects.

---

An open-source project by [StackTakt](https://stacktakt.com).
