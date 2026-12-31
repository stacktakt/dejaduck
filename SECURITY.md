# Security

Treat any native extension as code running with the host process's privileges. Only install a release after checking the repository fingerprint through an independent channel. A valid signature establishes provenance. It does not isolate native code.

The experimental [publisher](docs/summaries.md) creates persistent tables containing derived source data. Restrict the tables, underlying files, catalog, backups and generation record to the same tenant, effective role and authorization policy as their sources. Reserve the `__dejaduck_v1_` prefix for the trusted publisher. The host must authenticate the publisher and control the generation value. Never accept one from an untrusted caller. Disable this option if the host cannot enforce these boundaries or the data or policy can change outside DuckLake.

Use a separate database instance per trust boundary. Scope settings and table lists are performance controls, not access controls. Do not enable the optimizer on untrusted SQL or across identities. To disable it, set dejaduck_scope to 'off' on every connection and restart the instance to clear cached data.

Use GitHub private vulnerability reporting when enabled. Otherwise open a minimal issue asking for a private contact. Keep credentials, private queries, data, traces and exploit details out of public reports.

## Embedding in a service

Create a separate DuckDB instance for each tenant, effective role and authorization policy. Never return an instance to a different trust boundary. A connection pool within one instance is not tenant isolation. Destroy and replace the instance when access or identity changes. Setting the scope to off stops new use but does not scrub memory. SQL options cannot authenticate callers.

For a dedicated worker, have the trusted host load the extension, attach the allowed lake, finish setup, and then set and lock configuration **before** giving out any cursors. Start with session scope. Only the host should select trusted_instance when every connection is equally trusted. Test your other settings first. The lock applies to the entire DuckDB configuration for the life of this instance.

```sql
SET GLOBAL dejaduck_scope = 'session';
SET GLOBAL dejaduck_mode = 'shared';
SET GLOBAL dejaduck_tables = 'lake.mart.sales';
SET GLOBAL lock_configuration = true;
```

The host must fail closed if initialization or locking fails. Check the effective settings on a fresh cursor. The test in tests/review.py verifies local SET, global SET, RESET, table changes and attempts to unlock. This example does not establish that any particular service has deployed these controls. Continue to block untrusted SQL and native extensions independently.
