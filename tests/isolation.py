"""Local failure and isolation tests. No dashboard replay or network access."""

import contextlib
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import duckdb
from correctness import binary, check, enable, execute, no, total, yes


def verify_sessions(db):
    enable(db, "trusted_instance")
    with db.cursor() as reader:
        reader.execute("USE lake")
        settings = reader.execute(
            "SELECT current_setting('stacktakt_optimizer_scope'), current_setting('stacktakt_optimizer_tables')"
        ).fetchone()
        assert settings == ("off", ""), settings
        check(db, yes, [(9,)], ["fill"])
        reader.execute("SET stacktakt_optimizer_trace=true")
        check(reader, no, [(3,)], [])
        enable(reader, "session")
        check(reader, no, [(3,)], ["fill"])
        enable(reader, "trusted_instance")
        check(reader, no, [(3,)], ["hit"])
        reader.execute("RESET stacktakt_optimizer_scope")
        check(reader, yes, [(9,)], [])
    print("PASS default scope, trusted sharing and reset")


def verify_shadowed_functions(db):
    # Check a warm entry, an unprimed measure and another connection. The
    # optimizer must never apply an overridden aggregate a second time.
    enable(db, "trusted_instance")
    check(db, yes, [(9,)], ["hit"])
    count = "SELECT COUNT(amount) AS n FROM sales.events WHERE delivered = TRUE"
    for fn, body, value, expected_count in [
        ("sum", "system.main.sum(x)+1", 10, 2),
        ("count", "system.main.count(x)+3", 9, 5),
    ]:
        db.execute(f"CREATE TEMP MACRO {fn}(x) AS {body}")
        try:
            for _ in range(2):
                check(db, yes, [(value,)], [])
                check(db, count, [(expected_count,)], [])
            with db.cursor() as reader:
                enable(reader, "trusted_instance")
                check(reader, yes, [(9,)], ["hit"])
        finally:
            db.execute(f"DROP MACRO {fn}")
        check(db, yes, [(9,)], ["hit"])
    print("PASS temporary aggregate macros fall back without changing shared results")


def verify_query_shapes(db):
    from hybrid import observed

    traces = [
        (["skip"], ["skip"]), ([], []), (["fill"], ["hit"]), (["fill"], ["hit"]),
        ([], []), ([], []), (["hit"], ["hit"]), ([], []), (["fill"], ["hit"]), (["fill"], ["hit"]),
    ]
    for expected_events, stmt in zip(traces, [
        "SELECT delivered, SUM(amount) AS total FROM sales.events WHERE DELIVERED = TRUE GROUP BY delivered",
        "SELECT SUM(amount) AS total, SUM(AMOUNT) AS other FROM sales.events",
        "SELECT COUNT(amount) AS total FROM sales.events WHERE delivered = TRUE",
        "SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE GROUP BY ALL",
        "SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE GROUP BY GROUPING SETS ((delivered),())",
        "SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE ORDER BY COUNT(amount) DESC",
        "SELECT SUM(amount) AS total FROM sales.events GROUP BY delivered ORDER BY delivered",
        "SELECT SUM(amount) AS total FROM sales.events WHERE delivered = TRUE LIMIT 0",
        "SELECT SUM(amount) / NULLIF(100,0) AS x FROM sales.events",
        "SELECT COUNT(amount) AS n, SUM(amount) AS x FROM sales.events GROUP BY delivered ORDER BY delivered",
    ], strict=True):
        enable(db, "off")
        expected = execute(db, stmt)
        enable(db)
        for events in expected_events:
            result, trace = observed(db, stmt)
            assert result == expected and trace == events, (stmt, trace, events)
    print("PASS result types, nulls, aliases, limits and grouping")


def verify_writers(db):
    gate = Barrier(3, timeout=25)

    def reader():
        with db.cursor() as c:
            enable(c, "trusted_instance")
            for i in range(8):
                c.execute("BEGIN")
                assert c.execute(yes).fetchone() == (9 + i,)
                gate.wait()
                gate.wait()
                assert c.execute(yes).fetchone() == (9 + i,)
                assert c.execute(no).fetchone() == (3,)
                c.execute("COMMIT")
                assert c.execute(yes).fetchone() == (10 + i,)

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(reader) for _ in range(2)]
        try:
            for _ in range(8):
                gate.wait()
                db.execute("INSERT INTO sales.events VALUES (1, TRUE)")
                gate.wait()
        finally:
            for job in jobs:
                job.result(timeout=30)
    check(db, total, [(20,)])
    print("PASS eight commits with two pinned readers")


def verify_weight_limit(db):
    db.execute(
        "CREATE TABLE sales.wide AS SELECT repeat(s,200000) AS k, 1::BIGINT AS v FROM (VALUES ('a'),('b'),('c')) t(s)"
    )
    enable(db)
    db.execute("SET stacktakt_optimizer_tables='lake.sales.wide'")
    q = "SELECT k, SUM(v) AS x FROM sales.wide GROUP BY k ORDER BY k"
    rows = [(s * 200000, 1) for s in "abc"]
    for _ in range(2):
        check(db, q, rows, ["skip"])
    print("PASS large string state refused even with only three groups")


def verify_interrupt(db):
    # Force a real scan. Query progress is available only after the plan is bound.
    db.execute(
        "SET threads=1; SET enable_progress_bar=true; SET enable_progress_bar_print=false"
    )
    n = 1000000
    db.execute(
        f"CREATE TABLE sales.many AS SELECT i::BIGINT AS amount,i%2=0 AS delivered FROM range({n}) t(i)"
    )
    q = yes.replace("sales.events", "sales.many")
    enable(db)
    stopped = False
    with ThreadPoolExecutor(max_workers=1) as pool:
        for _ in range(5):
            job = pool.submit(execute, db, q)
            until = time.monotonic() + 10
            while not job.done() and time.monotonic() < until:
                if db.query_progress() >= 0:
                    db.interrupt()
                    break
                time.sleep(0.0005)
            try:
                job.result(timeout=10)
            except duckdb.InterruptException:
                stopped = True
                break
            db.execute("INSERT INTO sales.many VALUES (0,TRUE)")
    assert stopped, "could not interrupt a running plan"
    expected = (n // 2) * (n // 2 - 1)
    check(db, q, [(expected,)], ["fill"])
    check(db, q, [(expected,)], ["hit"])
    print("PASS interrupted execution, refill and hit")


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as d,
        contextlib.chdir(d),
        duckdb.connect(config={"threads": 2, "allow_unsigned_extensions": True}) as db,
    ):
        db.execute(
            f"LOAD '{binary}';LOAD ducklake;ATTACH 'ducklake:l.db' as lake (DATA_PATH 'files/');USE lake;CREATE SCHEMA sales;CREATE TABLE sales.events (amount bigint,delivered boolean);insert into sales.events values (7,true),(3,false),(2,true),(NULL,TRUE)"
        )
        verify_sessions(db)
        verify_shadowed_functions(db)
        verify_query_shapes(db)
        verify_writers(db)
        verify_weight_limit(db)
        verify_interrupt(db)
