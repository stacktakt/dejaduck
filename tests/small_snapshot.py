"""Ensure small-query snapshot reuse stays within the reader's transaction and catalog."""
import contextlib
import tempfile

import duckdb
from hybrid import binary, observed, select_mode

assert __debug__ and duckdb.__version__ == "2.0.1"
with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), duckdb.connect(
    config={"threads": 2, "allow_unsigned_extensions": True}
) as db:
    db.execute(f"LOAD '{binary}'; LOAD ducklake")
    for catalog, amount in (("lake", 1), ("other", 5)):
        db.execute(f"""ATTACH 'ducklake:{catalog}.db' AS {catalog} (DATA_PATH '{catalog}/');
            CREATE SCHEMA {catalog}.sales;
            CREATE TABLE {catalog}.sales.events AS SELECT {amount}::BIGINT AS amount
            FROM range(60000)""")
    select_mode(db, "shared", "trusted_instance")
    db.execute("SET stacktakt_optimizer_min_rows=10000")
    db.execute("SET stacktakt_optimizer_tables='lake.sales.events,other.sales.events'")
    sql = "SELECT SUM(amount) AS amount FROM sales.events LIMIT 500"

    def expect(value, events, statement=sql):
        (_, rows), actual = observed(db, statement)
        assert rows == [(value,)] and actual == events, (rows, actual, statement)

    fill, hit = ["exact_fill"], ["exact_hit"]
    with db.cursor() as writer:
        db.execute("BEGIN")
        expect(60000, fill)
        v = db.execute("FROM ducklake_current_snapshot('lake')").fetchone()[0]
        writer.execute("INSERT INTO lake.sales.events VALUES (10)")
        expect(60000, hit)
        db.execute("USE other")
        expect(300000, fill)
        db.execute("USE lake")
        expect(60000, hit)
        db.execute("SET order_by_non_integer_literal=true")
        expect(60000, fill)
        db.execute("SET order_by_non_integer_literal=false")
        expect(60000, hit)
        db.execute("SET old_implicit_casting=true")
        expect(60000, fill)
        db.execute("SET old_implicit_casting=false; COMMIT; BEGIN")
        expect(60010, fill)
        expect(60010, hit)
        db.execute("INSERT INTO lake.sales.events VALUES (30)")
        expect(60040, [])
        db.execute("ROLLBACK")
        writer.execute("INSERT INTO lake.sales.events VALUES (100)")
        db.execute("BEGIN")
        expect(60110, fill)
        expect(60000, [], sql.replace("events", f"events AT (VERSION => {v})"))
        db.execute("SET stacktakt_optimizer_tables=''")
        expect(60110, [])
        db.execute("COMMIT")
    print("PASS pinned reader, second catalog, settings, commits, own writes, rollback and time travel")
