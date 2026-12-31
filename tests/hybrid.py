"""Exercise native final-result reuse inside stock DuckDB and one local DuckLake."""

import contextlib
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import duckdb
from correctness import binary, enable, execute, no, yes


def select_mode(db, mode, scope="session"):
    enable(db, scope)
    db.execute(f"SET ducklake_optimizer_mode='{mode}'")


def observed(db, sql):
    # Capture only our own stderr diagnostics. No concurrent calls use this helper.
    with tempfile.TemporaryFile() as log:
        fd = os.dup(2)
        try:
            os.dup2(log.fileno(), 2)
            result = execute(db, sql)
        finally:
            os.dup2(fd, 2)
            os.close(fd)
        log.seek(0)
        events = [
            line.split()[1]
            for line in log.read().decode().splitlines()
            if line.startswith("DUCKLAKE_OPTIMIZER ")
        ]
    return result, events


def expect(db, sql, rows, events=None):
    (schema, actual), trace = observed(db, sql)
    assert rows == actual, (sql, len(actual), actual[:2], trace)
    if events is not None:
        assert trace == events, (sql, trace, events)
    return schema


def verify_modes(db, mode):
    assert db.execute(
        "SELECT current_setting('ducklake_optimizer_mode')"
    ).fetchone() == ("grouped",)
    select_mode(db, mode)
    first = ["exact_fill"] if mode == "exact" else ["fill", "exact_fill"]
    related = ["exact_fill"] if mode == "exact" else ["hit", "exact_fill"]
    assert expect(db, yes, [(9,)], first) == [("total", "HUGEINT")]
    assert expect(db, yes, [(9,)], ["exact_hit"]) == [("total", "HUGEINT")]
    expect(db, no, [(3,)], related)
    expect(db, no, [(3,)], ["exact_hit"])
    renamed = yes.replace(" AS total", " AS renamed")
    assert expect(db, renamed, [(9,)], related) == [("renamed", "HUGEINT")]
    assert expect(db, renamed, [(9,)], ["exact_hit"]) == [("renamed", "HUGEINT")]
    # A separate connection can share only explicitly trusted entries.
    with db.cursor() as second:
        select_mode(second, mode)
        expect(second, yes, [(9,)], first)
        select_mode(second, mode, "trusted_instance")
        expect(second, yes, [(9,)], first)
        select_mode(db, mode, "trusted_instance")
        expect(db, yes, [(9,)], ["exact_hit"])
        db.execute("SET ducklake_optimizer_tables=''")
        expect(db, yes, [(9,)], [])
        select_mode(db, mode, "off")
        expect(db, yes, [(9,)], [])
    print("PASS", mode, "typed hits, predicate and alias changes, scope isolation")


def verify_order(db, mode):
    select_mode(db, mode)
    groups = (
        "SELECT delivered, COUNT(amount) AS n, SUM(amount) AS total "
        "FROM sales.events GROUP BY delivered"
    )
    a, b, c = (False, 1, 3), (True, 2, 9), (None, 0, None)
    schema = [("delivered", "BOOLEAN"), ("n", "BIGINT"), ("total", "HUGEINT")]
    for order, rows in [
        ("ASC NULLS LAST", [a, b, c]),
        ("DESC NULLS FIRST", [c, b, a]),
    ]:
        sql = f"{groups} ORDER BY delivered {order} LIMIT 20"
        assert expect(db, sql, rows) == schema
        assert expect(db, sql, rows, ["exact_hit"]) == schema
        # A different limit must never return the previous answer.
        expect(db, sql.replace("LIMIT 20", "LIMIT 1"), rows[:1])
    for _ in range(2):
        (fields, rows), trace = observed(db, groups + " LIMIT 1")
        assert fields == schema and len(rows) == 1 and rows[0] in (a, b, c)
        assert "exact_hit" not in trace and "exact_fill" not in trace, trace
        expect(db, groups + " LIMIT 0", [])
    sql = groups + " ORDER BY delivered LIMIT 10"
    try:
        for direction, nulls, rows in [
            ("asc", "nulls_last", [a, b, c]),
            ("desc", "nulls_last", [b, a, c]),
            ("desc", "nulls_first", [c, b, a]),
        ]:
            db.execute(f"SET default_order='{direction}'")
            db.execute(f"SET default_null_order='{nulls}'")
            expect(db, sql, rows)
            expect(db, sql, rows)
    finally:
        db.execute("RESET default_order; RESET default_null_order")
    print("PASS", mode, "ordered, nullable, truncated and empty output")


def verify_guards(db, mode):
    select_mode(db, mode)
    for stmt, value in [
        ("SELECT COUNT(DISTINCT amount) AS n FROM sales.events", 3),
        ("SELECT MAX(amount) AS n FROM sales.events", 7),
        ("SELECT SUM(amount+1) AS n FROM sales.events", 15),
    ]:
        for _ in range(2):
            expect(db, stmt, [(value,)], [])
    expect(db, yes, [(9,)], ["exact_hit"])
    db.execute("CREATE TEMP MACRO sum(x) AS system.main.sum(x)+1")
    try:
        expect(db, yes, [(10,)], [])
    finally:
        db.execute("DROP MACRO sum")
    expect(db, yes, [(9,)], ["exact_hit"])
    # A user-supplied operator may keep the same output type and change its value.
    ratio = "SELECT SUM(amount)/NULLIF(3,0) AS ratio FROM sales.events"
    expect(db, ratio, [(4.0,)])
    expect(db, ratio, [(4.0,)], ["exact_hit"])
    db.execute('CREATE TEMP MACRO "/"(x,y) AS CAST(x+y AS DOUBLE)')
    try:
        expect(db, ratio, [(15.0,)], [])
        expect(db, ratio.replace("ratio", "other"), [(15.0,)], [])
    finally:
        db.execute('DROP MACRO "/"')
    expect(db, ratio, [(4.0,)], ["exact_hit"])
    sql = "SELECT SUM(amount)/NULLIF(0,1) AS x FROM sales.events LIMIT 10"
    try:
        db.execute("SET error_on_division_by_zero=false")
        for setting, value in [("true", float("inf")), ("false", None)]:
            db.execute("SET ieee_floating_point_ops=" + setting)
            for _ in range(2):
                expect(db, sql, [(value,)])
    finally:
        db.execute("RESET ieee_floating_point_ops; RESET error_on_division_by_zero")
    print("PASS", mode, "unsupported shapes, shadowed aggregate and division settings")


def verify_simultaneous_readers(db, mode):
    # Duplicate cold requests may time out and run as stock. All readers must
    # see the same complete result and a later reader must be able to reuse it.
    select_mode(db, mode, "trusted_instance")
    sql = "SELECT SUM(amount) AS combined FROM sales.events LIMIT 10"
    start = Barrier(4, timeout=20)

    def reader(_):
        with db.cursor() as other:
            select_mode(other, mode, "trusted_instance")
            other.execute("SET ducklake_optimizer_trace=false")
            start.wait()
            return execute(other, sql)

    expected = ([("combined", "HUGEINT")], [(12,)])
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(reader, range(4), timeout=30)) == [expected] * 4
    expect(db, sql, expected[1], ["exact_hit"])
    print("PASS", mode, "four concurrent readers and trusted reuse")


def verify_snapshots(db, mode):
    select_mode(db, mode, "trusted_instance")
    with db.cursor() as writer:
        select_mode(writer, mode, "trusted_instance")
        db.execute("BEGIN")
        expect(db, yes, [(9,)], ["exact_hit"])
        writer.execute("BEGIN; INSERT INTO sales.events VALUES (4, TRUE)")
        expect(writer, yes, [(13,)], [])
        writer.execute("ROLLBACK")
        expect(writer, yes, [(9,)], ["exact_hit"])
        writer.execute("INSERT INTO sales.events VALUES (4, TRUE)")
        expect(writer, yes, [(13,)])
        expect(writer, yes, [(13,)], ["exact_hit"])
        expect(db, yes, [(9,)], ["exact_hit"])
        db.execute("COMMIT")
        expect(db, yes, [(13,)], ["exact_hit"])
        writer.execute("DELETE FROM sales.events WHERE delivered = TRUE")
        expect(db, yes, [(None,)])
        expect(db, yes, [(None,)], ["exact_hit"])
        for _ in range(2):
            expect(db, yes + " GROUP BY delivered", [])
    print("PASS", mode, "rollback, old and new snapshots, NULL sum and empty group")


def verify_limits(db, mode):
    select_mode(db, mode)
    for expr, count in [("i::INTEGER", 1001), ("repeat(i::VARCHAR,200000)", 3)]:
        db.execute(
            f"CREATE OR REPLACE TABLE sales.many AS SELECT {expr} AS k, "
            f"i::BIGINT AS amount FROM range({count}) t(i)"
        )
        sql = "SELECT k, SUM(amount) AS v FROM sales.many GROUP BY k ORDER BY k"
        with db.cursor() as stock:
            stock.execute("USE lake")
            baseline = execute(stock, sql)
        for _ in range(2):
            actual, trace = observed(db, sql)
            assert actual == baseline
            assert "exact_hit" not in trace and "exact_fill" not in trace, trace
    print("PASS", mode, "row and byte admission limits")


def verify_small_final(db, mode):
    # Date and flag give 730 intermediate groups. The final result has 12 rows.
    select_mode(db, mode)
    db.execute(
        "CREATE OR REPLACE TABLE sales.many AS SELECT "
        "DATE '2025-01-01'+(i%365)::INTEGER AS order_date, "
        "i>=365 AS delivered, i::BIGINT AS amount FROM range(730) t(i)"
    )
    sql = (
        "SELECT DATE_TRUNC('month',order_date) AS month_key, COUNT(amount) AS n "
        "FROM sales.many WHERE delivered=TRUE GROUP BY DATE_TRUNC('month',order_date) "
        "ORDER BY month_key ASC NULLS LAST LIMIT 500"
    )
    with db.cursor() as stock:
        stock.execute("USE lake")
        baseline = execute(stock, sql)
    assert len(baseline[1]) == 12
    actual, events = observed(db, sql)
    assert actual == baseline and "exact_fill" in events, events
    if mode == "hybrid":
        assert "skip" in events, events
    actual, events = observed(db, sql)
    assert actual == baseline and events == ["exact_hit"], events
    print("PASS", mode, "small final result over large intermediate")


def verify_interruption(db, mode):
    select_mode(db, mode)
    db.execute(
        "SET threads=1; SET enable_progress_bar=true; SET enable_progress_bar_print=false"
    )
    n = 1000000
    db.execute(
        "CREATE OR REPLACE TABLE sales.many AS SELECT i::BIGINT AS amount, "
        f"i%2=0 AS delivered FROM range({n}) t(i)"
    )
    sql = yes.replace("sales.events", "sales.many")
    with ThreadPoolExecutor(max_workers=1) as pool:
        for _ in range(5):
            task = pool.submit(execute, db, sql)
            deadline = time.monotonic() + 10
            while not task.done() and time.monotonic() < deadline:
                if db.query_progress() >= 0:
                    db.interrupt()
                    break
                time.sleep(0.0005)
            try:
                task.result(timeout=10)
            except duckdb.InterruptException:
                break
            db.execute("INSERT INTO sales.many VALUES (0, TRUE)")
        else:
            raise AssertionError("could not interrupt a running query")
    rows = [((n // 2) * (n // 2 - 1),)]
    expect(db, sql, rows)
    expect(db, sql, rows, ["exact_hit"])
    print("PASS", mode, "interrupted producer, retry and reuse")


def run(mode):
    with (
        tempfile.TemporaryDirectory() as d,
        contextlib.chdir(d),
        duckdb.connect(config={"threads": 2, "allow_unsigned_extensions": True}) as db,
    ):
        db.execute(
            f"LOAD '{binary}'; LOAD ducklake; "
            "ATTACH 'ducklake:l.db' AS lake (DATA_PATH 'files/'); USE lake; "
            "CREATE SCHEMA sales; CREATE TABLE sales.events(amount BIGINT, delivered BOOLEAN); "
            "INSERT INTO sales.events VALUES (7,TRUE),(2,TRUE),(3,FALSE),(NULL,TRUE),(NULL,NULL)"
        )
        verify_modes(db, mode)
        verify_order(db, mode)
        verify_guards(db, mode)
        verify_simultaneous_readers(db, mode)
        verify_snapshots(db, mode)
        verify_limits(db, mode)
        verify_small_final(db, mode)
        verify_interruption(db, mode)


if __name__ == "__main__":
    for choice in ("exact", "hybrid"):
        run(choice)
