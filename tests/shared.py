"""Cross-query checks in stock DuckDB. Run from the native project root."""
import contextlib
import tempfile

import duckdb

from hybrid import binary, observed, select_mode

assert __debug__ and duckdb.__version__ == '2.0.1'


def check(conn, statement, event=None, blocked=()):
    previous = conn.execute("SELECT current_setting('stacktakt_optimizer_scope')").fetchone()[0]
    conn.execute("SET stacktakt_optimizer_scope='off'")
    ref, empty = observed(conn, statement)
    assert not empty
    conn.execute(f"SET stacktakt_optimizer_scope='{previous}'")
    actual, events = observed(conn, statement)
    assert actual == ref, (statement, ref, actual, events)
    assert not set(blocked).intersection(events), (statement, events)
    if event:
        assert event in events, (statement, events)
    return events


def buyers(bound, op=">=", key="k", table="events"):
    return (f"SELECT {key}, COUNT(DISTINCT buyer) AS customers FROM sales.{table} "
            f"WHERE day_key {op} DATE '2025-01-01' + {bound} GROUP BY 1 ORDER BY 1")


with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), duckdb.connect(
        config={"allow_unsigned_extensions": True, "threads": 2}
) as db:
    db.execute(f"LOAD '{binary}'; LOAD ducklake")
    db.execute("""ATTACH 'ducklake:demo.db' AS lake (DATA_PATH 'files/'); USE lake;
        CREATE SCHEMA sales;
        CREATE TABLE sales.events(k INTEGER, channel INTEGER, day_key DATE, buyer BIGINT, amt BIGINT);
        INSERT INTO sales.events VALUES
        (1,10,'2025-01-01',4,10),(1,10,'2025-01-06',4,30),
        (1,11,'2025-01-06',4,NULL),(1,12,'2025-01-02',7,-10),
        (2,12,'2025-01-09',NULL,NULL),(2,11,NULL,2,50),
        (3,12,'2025-01-03',4,NULL),(NULL,12,'2025-01-06',4,10);
        CREATE TABLE sales.many AS SELECT * FROM sales.events WHERE k=3""")
    select_mode(db, 'shared')
    detailed = ("SELECT k,channel, SUM(amt) AS s,COUNT(buyer) AS b,COUNT(*) AS n "
                "FROM sales.events GROUP BY 1,2 ORDER BY 1,2")
    check(db, detailed, 'fill')
    check(db, "SELECT channel,SUM(amt) AS a FROM sales.events GROUP BY 1 ORDER BY 1", 'rollup_hit')
    check(db, "SELECT k,COUNT(*) AS z, SUM(amt) AS t FROM sales.events WHERE k IN (1,2) "
              "GROUP BY k ORDER BY k", 'rollup_hit')
    check(db, "SELECT COUNT(buyer) AS z, SUM(amt) AS t FROM sales.events", 'rollup_hit')
    check(db, "SELECT k,SUM(buyer) AS s FROM sales.events GROUP BY k ORDER BY k", blocked=['rollup_hit'])
    check(db, "SELECT SUM(amt) AS s FROM sales.many", blocked=['rollup_hit'])
    check(db, "SELECT k,COUNT(DISTINCT buyer) AS n FROM sales.events GROUP BY 1 ORDER BY 1",
          blocked=['range_hit','rollup_hit'])
    print('PASS dimension and measure subsets, NULLs, IN, distinct fallback and source identity')

    for op in ['>=','<=']:
        check(db, buyers(1,op), blocked=['range_hit'])
        check(db, buyers(2,op), 'fill')
        check(db, buyers(3,op), 'range_hit')
        check(db, buyers(3,op), 'exact_hit')
        check(db, buyers(5,op[0]), 'range_hit')
    check(db, buyers(4,key='channel'), blocked=['range_hit'])
    check(db, buyers(4,table='many'), blocked=['range_hit'])
    check(db, "SELECT k,COUNT(DISTINCT buyer) AS n FROM sales.events "
          "WHERE day_key BETWEEN DATE '2025-01-03' AND DATE '2025-01-07' GROUP BY k ORDER BY k",
          blocked=['range_hit'])
    check(db, "SELECT day_key, SUM(amt) AS cents FROM sales.events GROUP BY 1 ORDER BY 1",'fill')
    check(db, "SELECT SUM(amt) AS a FROM sales.events WHERE day_key BETWEEN DATE '2025-01-02' "
          "AND DATE '2025-01-07'",'hit')
    print('PASS both bound directions, strict comparisons, duplicate IDs, NULL-only groups and date ranges')

    other = db.cursor()
    select_mode(other,'shared')
    check(other, buyers(4), blocked=['range_hit','exact_hit'])
    other.close()
    db.execute("BEGIN")
    check(db, buyers(4), 'range_hit')
    db.execute("INSERT INTO sales.events VALUES (2,11,'2025-01-10',8,100)")
    check(db, buyers(4), blocked=['range_hit','exact_hit'])
    db.execute("ROLLBACK")
    check(db, buyers(4), 'exact_hit')
    db.execute("INSERT INTO sales.events VALUES (2,11,'2025-01-10',8,100)")
    check(db, buyers(4), blocked=['range_hit','exact_hit'])
    check(db, "SELECT channel,SUM(amt) AS a FROM sales.events GROUP BY 1 ORDER BY 1",
          blocked=['rollup_hit','exact_hit'])
    print('PASS session isolation, local writes, rollback and committed invalidation')

    db.execute("""INSERT INTO sales.many SELECT 1,1,DATE '2025-01-01'+i::INT,
                  i+100,1 FROM range(5000) t(i)""")
    for bound in (1,2,3):
        check(db, buyers(bound,table='many'), 'skip' if bound>1 else None, blocked=['range_hit'])
    print('PASS oversized frequency table cannot become a hit')
