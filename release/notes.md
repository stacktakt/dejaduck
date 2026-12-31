# DejaDuck v0.2.0 for DuckDB 2.0.1

A fresh DuckDB instance can now use [grouped totals prepared in DuckLake](https://github.com/stacktakt/dejaduck/blob/v0.2.0/docs/summaries.md). A trusted writer calculates counts and integer sums once. The signed extension can reuse them on the same snapshot without changes to the dashboard SQL. The feature is experimental and off by default.

For example, the on-time and late shipment charts can read the same counts by region and delivery status. In our [synthetic Amazon S3 benchmark](https://github.com/stacktakt/dejaduck/tree/v0.2.0/benchmark/results/published), median first load after preparation fell from 14,573 ms to 236 ms. Preparation averaged 16,810 ms. Include that cost when deciding whether to publish totals for your workload. The benchmark used a pre-release build with the same optimizer and publisher source.

Use a separate locked reader for each tenant, effective role and policy. Publish again after any new snapshot. Missing or stale summaries leave the original scan available. See [security requirements](https://github.com/stacktakt/dejaduck/blob/v0.2.0/SECURITY.md) before enabling reuse.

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

The signing key and repository name are specific to v0.2.0. This release does not require a StackTakt account.

## Packages and verification

The [native build](https://github.com/stacktakt/dejaduck/actions/runs/53031011366) produced the three binaries from [de49f85](https://github.com/stacktakt/dejaduck/commit/de49f852a19186623cdd156b051fcba75bdcb391). The release tag includes the installation guide and release notes. The extension, publisher and build script are identical to the tested revision.

The [public installation checks](https://github.com/stacktakt/dejaduck/actions/runs/53031514518) ran on Linux x86-64, Linux ARM64 and Apple Silicon. Each used a clean home, verified the pinned key, ran the demo with signature enforcement and checked that a fresh reader used a published summary to count 50,000 late shipments.

[Signed repository](https://github.com/stacktakt/dejaduck/tree/67180664e641c4bbd674f6484c753148a011d329) · [Build hashes, public key and signatures](https://github.com/stacktakt/dejaduck/blob/67180664e641c4bbd674f6484c753148a011d329/provenance.json)

This release uses a dedicated RSA-2048 signing key. The private key was discarded after signing. To repeat the public installation check, use the v0.2.0 source tree with OpenSSL 3, Python 3.12, `duckdb==2.0.1`, `duckdb-cli==2.0.1` and the matching DuckLake extension installed.

```sh
python tools/verify_host.py 3631abb4f6867e8de456dab6664ea5205a4b1419250053529e5953e77f781822 67180664e641c4bbd674f6484c753148a011d329
```

For offline use, verify the platform ZIP against the release's `SHA256SUMS`. Extract it to an empty directory and register the absolute path containing `.well-known` in place of the HTTPS prefix. Check the same fingerprint. The ZIP includes the signed extension, demo, public key, provenance and license notices. The offline demo requires DuckLake to be installed separately.
