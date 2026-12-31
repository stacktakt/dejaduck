DejaDuck is an experimental DuckDB extension for reusing small results and grouped calculations across queries on the same DuckLake snapshot. Existing SQL works unchanged. Reuse is opt-in and confined to one DuckDB instance.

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

## What to expect

The biggest gains came from immediate dashboard refreshes. Distinct queries often see little benefit, and the first execution can take longer. The [benchmark report](https://github.com/stacktakt/dejaduck/blob/v0.1.0/VALIDATION.md) includes regressions and explains which earlier builds produced the saved measurements.

## Packages and verification

The [native build run](https://github.com/stacktakt/dejaduck/actions/runs/52904725507) produced the three tested binaries from [4bb7ac2](https://github.com/stacktakt/dejaduck/commit/4bb7ac213cab80cf630b18efa9d2ee7b0f3e6986). The final tag also includes release documentation and verification tooling. The extension source and build script are identical. [Public installation tests](https://github.com/stacktakt/dejaduck/actions/runs/52905220347) checked the fingerprint and ran the demo in clean DuckDB homes on all three platforms.

[Signed repository](https://github.com/stacktakt/dejaduck/tree/ec84a9502101132ddb43f63a9f991d97bb7bcfea) and [build hashes and signatures](https://github.com/stacktakt/dejaduck/blob/ec84a9502101132ddb43f63a9f991d97bb7bcfea/provenance.json). The release uses a dedicated RSA-2048 key. The private key was discarded after signing. The public key and packages remain pinned to the distribution commit. Upgrades require explicit registration of the new release.

For offline distribution, verify your platform ZIP against the release's `SHA256SUMS` and extract it to an empty folder. In the registration command, replace the HTTPS prefix with the absolute path to the extracted directory containing `.well-known`. Verify the same fingerprint before installation. DuckLake must already be installed for an offline demo. Each ZIP includes DejaDuck, the MIT license and DuckDB notices.
