"""Contract tests for the opt-in expanded mode. Run from the source root."""
import contextlib
import tempfile

import duckdb

from hybrid import expect, select_mode, binary

assert __debug__ and duckdb.__version__ == "2.0.1"

with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), duckdb.connect(
    config={"allow_unsigned_extensions": True, "threads": 2}
) as c:
    c.execute(f"LOAD '{binary}'; LOAD ducklake")
    c.execute("""ATTACH 'ducklake:demo.db' AS lake (DATA_PATH 'files/');
        USE lake;
        CREATE SCHEMA sales;
        CREATE TABLE sales.events(k INTEGER, amount BIGINT);
        INSERT INTO sales.events VALUES (1,10),(1,10),(2,20),(2,NULL);
        CREATE TABLE sales.many(id INTEGER, label VARCHAR);
        INSERT INTO sales.many VALUES (1,'one'),(2,'two')""")
    select_mode(c, "expanded")
    sql = """/* chart 1 */
        SELECT "d"."label", COUNT(DISTINCT "t"."amount") AS "Unique amounts"
        FROM "sales"."events" AS "t" JOIN sales.many d ON d.id=t.k
        GROUP BY 1 ORDER BY 1"""
    rows = [("one", 1), ("two", 1)]
    expect(c, sql, rows, ["exact_fill"])
    expect(c, sql, rows, ["exact_hit"])
    c.execute("SET stacktakt_optimizer_tables='lake.sales.events'")
    expect(c, sql, rows, [])
    select_mode(c, "expanded")
    c.execute("UPDATE sales.many SET label='second' WHERE id=2")
    expect(c, sql, [("one", 1), ("second", 1)], ["exact_fill"])
    q = 'SELECT "s"."k", COUNT(*) AS n FROM "sales"."events" AS "s" WHERE "s"."k"='
    expect(c, q+"1 GROUP BY 1 ORDER BY 1", [(1, 2)], ["fill", "exact_fill"])
    expect(c, q+"2 GROUP BY 1 ORDER BY 1", [(2, 2)], ["hit", "exact_fill"])
    print("PASS quoted join, distinct count, table approval, snapshot and changed filters")
    series = [f"SELECT MAX(amount) FROM sales.events WHERE k <= {i}" for i in range(2,42)]
    for trace in ["exact_fill", "exact_hit"]:
        for query in series:
            expect(c, query, [(20,)], [trace])
    print("PASS 40 query results retained under expanded mode")
