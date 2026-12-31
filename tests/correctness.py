"""Local contract tests only. No credentials or remote database used."""

import contextlib
import os
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from build import NAME, native

module_dir = (
    Path("build/release/extension") / NAME
    if "--community" in sys.argv
    else Path("build") / native()
)
binary = (module_dir / (NAME + ".duckdb_extension")).resolve()
tables = "lake.sales.events,lake.sales.many"


def enable(c, scope="session", threshold=0):
    c.execute("USE lake")
    c.execute(f"SET dejaduck_scope='{scope}'")
    c.execute(f"SET dejaduck_tables='{tables}'")
    c.execute(f"SET dejaduck_min_rows={threshold}")
    c.execute("SET dejaduck_trace=true")


def execute(c, q):
    r = c.execute(q)
    return [(col[0], str(col[1])) for col in r.description], r.fetchall()


def check(c, q, expected, trace=None):
    with tempfile.TemporaryFile() as f:
        saved = os.dup(2)
        try:
            os.dup2(f.fileno(), 2)
            schema, rows = execute(c, q)
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        f.seek(0)
        got = [
            x.split()[1]
            for x in f.read().decode().splitlines()
            if x.startswith("DEJADUCK ")
        ]
    assert rows == expected, (q, rows[:5], expected[:5])
    if trace is not None:
        assert got == trace, (q, got, trace)
    return schema


yes = "SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE"
no = yes.replace("TRUE", "FALSE")
total = "SELECT SUM(amount) AS total FROM sales.events"


def main(db):
    db.execute(f"LOAD '{binary}'")
    db.execute(
        "create schema sales;create table sales.events as select 42::BIGINT amount"
    )
    check(db, total, [(42,)], [])
    db.execute(
        "LOAD ducklake; ATTACH 'ducklake:lake.db' AS lake (DATA_PATH 'files/');USE lake"
    )
    db.execute(
        "CREATE SCHEMA sales; CREATE TABLE sales.events(amount BIGINT, delivered BOOLEAN)"
    )
    db.execute("SET dejaduck_trace=true")
    check(db, total, [(None,)], [])
    enable(db)
    check(db, total, [(None,)], ["fill"])
    check(db, yes, [(None,)], [])
    db.execute(
        "insert into sales.events values (7,true),(3,false),(2,true),(null,true),(99,null)"
    )
    enable(db, scope="off")
    check(db, yes, [(9,)], [])
    enable(db)
    counts = "SELECT COUNT(amount) AS n FROM sales.events WHERE delivered = TRUE"
    check(db, counts, [(2,)], ["fill"])
    check(db, counts.replace("TRUE", "FALSE"), [(1,)], ["hit"])
    check(
        db,
        "SELECT delivered, COUNT(amount) AS n FROM sales.events GROUP BY delivered ORDER BY delivered NULLS LAST",
        [(False, 1), (True, 2), (None, 1)],
        ["hit"],
    )
    enable(db, threshold=100000)
    check(db, yes, [(9,)], [])
    enable(db)
    assert check(db, yes, [(9,)], ["fill"]) == [("total", "HUGEINT")]
    check(db, no, [(3,)], ["hit"])
    with db.cursor() as other:
        enable(other)
        check(other, no, [(3,)], ["fill"])
        enable(other, "trusted_instance")
        check(other, yes, [(9,)], ["fill"])
        enable(db, "trusted_instance")
        check(db, no, [(3,)], ["hit"])
        db.execute("SET dejaduck_tables=''")
        check(db, no, [(3,)], [])
        enable(db, "trusted_instance")
        db.execute("begin")
        check(db, yes, [(9,)], ["hit"])
        v = db.execute("from ducklake_current_snapshot('lake')").fetchone()[0]
        other.execute("begin;insert into sales.events values (5,true)")
        check(other, yes, [(14,)], [])
        check(db, yes, [(9,)], ["hit"])
        other.execute("commit")
        check(other, yes, [(14,)], ["fill"])
        check(db, yes, [(9,)], ["hit"])
        check(db, total, [(111,)], ["fill"])
        db.execute("commit")
        check(db, yes, [(14,)], ["hit"])
        check(db, total + f" AT (VERSION => {v})", [(111,)], [])
        other.execute("begin;update sales.events set amount=80 where amount=5")
        check(other, yes, [(89,)], [])
        other.execute("rollback")
        check(other, yes, [(14,)], ["hit"])
        other.execute("delete from sales.events where amount=5")
        check(db, yes, [(9,)], ["fill"])
        other.execute("update sales.events set amount=8 where amount=7")
        check(db, yes, [(10,)], ["fill"])
    db.execute(
        "create view sales.filtered as select * from sales.events where delivered"
    )
    for q, expected in [
        (total.replace("events", "filtered"), 10),
        ("SELECT COUNT(DISTINCT amount) AS x FROM sales.events", 4),
        (total + " WHERE amount > 5", 107),
        (total + " CROSS JOIN (SELECT 1)", 112),
        ("SELECT MAX(amount) AS x FROM sales.events", 99),
        (
            "WITH v AS (SELECT amount FROM sales.events) SELECT SUM(amount) AS x FROM v",
            112,
        ),
        ("SELECT SUM(amount + 1) AS x FROM sales.events", 116),
    ]:
        check(db, q, [(expected,)], [])
    db.execute("prepare held as " + yes)
    check(db, "execute held", [(10,)], [])
    db.execute("begin;insert into sales.events values (8,true)")
    check(db, "execute held", [(18,)], [])
    db.execute("rollback")
    db.execute(
        "CREATE TABLE sales.many AS SELECT i::BIGINT AS val, i::INTEGER AS k FROM range(900) t(i)"
    )
    q = "SELECT k, SUM(val) AS amount FROM sales.many GROUP BY k ORDER BY k"
    for _ in range(2):
        check(db, q, [(i, i) for i in range(900)], ["skip"])
    db.execute("set memory_limit='64MB'")
    check(db, yes, [(10,)], [])
    db.execute("set memory_limit='256MB'")
    for q in [
        "SELECT dejaduck_read(1::UBIGINT)",
        "SELECT dejaduck_final_read(1::UBIGINT)",
        "SELECT dejaduck_final_capture(1,1,1::UBIGINT)",
        "SELECT dejaduck_capture(1,1,1::UBIGINT)",
    ]:
        try:
            db.execute(q)
        except duckdb.BinderException:
            pass
        else:
            raise AssertionError("unexpected public bind")
    for i in range(20):
        db.execute("insert into sales.events values (1,true)")
        check(db, yes, [(11 + i,)], ["fill"])
    print("PASS guards, filters, snapshot isolation, DML, overflow bypass, eviction")
    db.execute("alter table sales.events add column extra bigint")
    check(db, yes, [(30,)], ["fill"])
    db.execute(
        "use host;detach lake;ATTACH 'ducklake:other.db' as lake (DATA_PATH 'other/');use lake; create schema sales;create table sales.events(amount bigint,delivered boolean);insert into sales.events values (44,true),(7,false)"
    )
    check(db, yes, [(44,)], ["fill"])
    db.execute(
        "drop table sales.events;create table sales.events(amount bigint,delivered boolean);insert into sales.events values (55,true),(8,false)"
    )
    check(db, yes, [(55,)], ["fill"])
    db.execute("insert into sales.events values (5,true)")
    gate = threading.Barrier(4)

    def read(i):
        with db.cursor() as r:
            enable(r, "trusted_instance")
            gate.wait(timeout=10)
            return r.execute(yes if i % 2 == 0 else no).fetchone()[0]

    with ThreadPoolExecutor(max_workers=4) as tp:
        assert list(tp.map(read, range(4))) == [60, 8, 60, 8]
    print("PASS schema, reattachment and simultaneous reads")
    if "--ivm" in sys.argv:
        db.execute("LOAD openivm")
        db.execute(
            "CREATE MATERIALIZED VIEW lake.sales.totals AS SELECT delivered,SUM(amount) AS total FROM lake.sales.events GROUP BY delivered"
        )
        view = "SELECT delivered,total FROM lake.sales.totals ORDER BY delivered"
        check(db, view, [(False, 8), (True, 60)], [])
        db.execute("insert into sales.events values (5,true)")
        check(db, yes, [(65,)], ["fill"])
        db.execute("pragma refresh('lake.sales.totals')")
        check(db, view, [(False, 8), (True, 65)], [])
        print("PASS explicit OpenIVM refresh")


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as d,
        contextlib.chdir(d),
        duckdb.connect(
            "host.db", config={"threads": 2, "allow_unsigned_extensions": True}
        ) as c,
    ):
        main(c)
