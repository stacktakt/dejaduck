"""Publish complete grouped totals for a single trusted DuckLake snapshot."""

import re
import secrets


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,79}", value):
        raise ValueError("Expected a simple SQL identifier")
    return f'"{value}"'


def _projection(dims, sums, counts):
    if not dims or not (sums or counts):
        raise ValueError("Each summary needs a dimension and a measure")
    for fields in (dims, sums, counts):
        if not isinstance(fields, (list, tuple)) or len({k.lower() for k in fields}) != len(fields):
            raise ValueError("Use a list of distinct column names for each field group")
    fields = [f'src.{_identifier(k)} AS "d_{k}"' for k in dims]
    # DuckDB 2.0.1 can write HUGEINT to Parquet through DOUBLE. Reject overflow
    # instead of losing precision. The reader casts these states back to HUGEINT.
    fields.extend(
        f'system.sum(src.{_identifier(k)})::DECIMAL(38,0) AS "sum_{k}"' for k in sums
    )
    fields.extend(
        "system.count(*) AS n_all"
        if k == "*"
        else f'system.count(src.{_identifier(k)}) AS "count_{k}"'
        for k in counts
    )
    return ", ".join(fields)


def publish(connection, lake, definitions):
    """Build one generation on a clean, dedicated writer with DejaDuck off.

    Each (schema, table) maps to up to four (dimensions, sums, counts) tuples.
    Protect the tables and returned generation with the source access policy.
    """
    db = _identifier(lake)
    if not definitions or connection.execute("SELECT current_setting('default_collation')").fetchone()[0]:
        raise ValueError("Require nonempty definitions and binary collation")
    snapshot_sql = f"SELECT * FROM ducklake_current_snapshot('{lake}')"
    connection.execute("BEGIN")
    try:
        expected = connection.execute(snapshot_sql).fetchone()[0] + 1
        generation = f"{expected}_{secrets.token_hex(16)}"
        tmp = f"__dd_build_{generation}"
        for (schema, table), specs in definitions.items():
            namespace = f"{db}.{_identifier(schema)}"
            source = f"{namespace}.{_identifier(table)}"
            if not 1 <= len(specs) <= 4:
                raise ValueError("Use one to four summaries per source")
            for slot, spec in enumerate(specs):
                fields = _projection(*spec)
                target = f'{namespace}."__dejaduck_v1_{generation}_{slot}_{table}"'
                connection.execute(
                    f"CREATE TEMP TABLE {tmp} AS SELECT {fields} FROM {source} src GROUP BY ALL"
                )
                # The reader needs an exact upper bound for unordered LIMIT.
                rows = connection.execute(f"SELECT system.count(*) FROM temp.main.{tmp}").fetchone()[0]
                if rows >= 1_000_000_000:
                    raise ValueError("Too many summary groups")
                connection.execute(
                    f"CREATE TABLE {target} AS SELECT *, true AS __dd_rows_{rows} FROM temp.main.{tmp}"
                )
                connection.execute(f"DROP TABLE temp.main.{tmp}")
        connection.execute("COMMIT")
    except Exception:
        connection.rollback()
        raise

    # A competing commit may have taken the predicted version. The generated
    # names are unusable at any later version, even if a token leaks early.
    if connection.execute(snapshot_sql).fetchone()[0] != expected:
        raise RuntimeError("Intervening commit. Discard this publication and rebuild.")
    return generation
