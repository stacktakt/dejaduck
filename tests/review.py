"""Check shared-mode concurrency, scope locking and plan admission on stock DuckDB."""
import contextlib
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import duckdb
from correctness import binary, execute
from hybrid import observed, select_mode

assert __debug__ and duckdb.__version__ == "2.0.1"


def readers(queries, event):
    with db.cursor() as stock:
        stock.execute("USE lake; SET ducklake_optimizer_scope='off'")
        expected = [execute(stock, q) for q in queries]
    gate = Barrier(len(queries), timeout=30)

    def read(sql):
        with db.cursor() as c:
            select_mode(c, "shared", "trusted_instance")
            gate.wait()
            return execute(c, sql)

    # Redirect once around the batch. Per-thread redirection would race on fd 2.
    with tempfile.TemporaryFile() as log:
        saved = os.dup(2)
        try:
            os.dup2(log.fileno(), 2)
            with ThreadPoolExecutor(max_workers=len(queries)) as pool:
                actual = list(pool.map(read, queries))
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        log.seek(0)
        trace = log.read().decode().splitlines()
    assert expected == actual
    assert trace.count("DUCKLAKE_OPTIMIZER " + event) == len(queries), trace
    print("PASS", len(queries), "simultaneous readers", event)


def buyers(day):
    return ("SELECT k, COUNT(DISTINCT buyer) AS n FROM sales.events "
            f"WHERE day_key >= DATE '2025-01-01' + {day} GROUP BY k ORDER BY k")


with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), duckdb.connect(
    config={"threads": 2, "allow_unsigned_extensions": True}
) as db:
    db.execute(f"LOAD '{binary}'; LOAD ducklake")
    db.execute("""ATTACH 'ducklake:demo.db' AS lake (DATA_PATH 'files/'); USE lake;
        CREATE SCHEMA sales;
        CREATE TABLE sales.events AS SELECT (i%8)::INTEGER AS k, (i%5)::INTEGER AS channel,
            DATE '2025-01-01'+(i%30)::INTEGER AS day_key, (i%43)::BIGINT AS buyer, i::BIGINT AS amt
            FROM range(5000) t(i);
        CREATE TABLE sales.many ("order" INTEGER, "item name" BIGINT);
        INSERT INTO sales.many VALUES (1,7),(1,NULL),(2,19)""")
    select_mode(db, "shared", "trusted_instance")
    detail = "SELECT k,channel,SUM(amt) AS s FROM sales.events GROUP BY k,channel ORDER BY k,channel"
    plan, trace = observed(db, "EXPLAIN " + detail)
    assert not trace and "ducklake_optimizer_capture" not in str(plan).lower()
    assert "fill" in observed(db, detail)[1]
    readers([f"SELECT k, SUM(amt) AS v{i} FROM sales.events GROUP BY k ORDER BY k" for i in range(4)], "rollup_hit")
    observed(db, buyers(0))
    assert "fill" in observed(db, buyers(1))[1]
    readers([buyers(i) for i in range(2, 6)], "range_hit")
    quoted = 'SELECT "order", SUM("item name") AS n FROM sales.many GROUP BY "order" ORDER BY "order"'
    for _ in range(2):
        result, events = observed(db, quoted)
        assert result[1] == [(1, 7), (2, 19)]
        assert set(events).isdisjoint({"hit", "rollup_hit", "range_hit", "fill"}), events
    print("PASS quoted reserved columns bypass grouped SQL regeneration")
    q = "SELECT SUM(amt) AS cents FROM sales.events"
    for suffix in ("|a", "|b"):
        db.execute("SET ducklake_optimizer_tables='lake.sales.events," + suffix + "'")
        first, cold = observed(db, q)
        second, hot = observed(db, q)
        assert first == second and "exact_fill" in cold and "exact_hit" in hot
    db.execute("SET old_implicit_casting=true")
    assert "exact_hit" not in observed(db, q)[1]
    print("PASS delimiter-containing table settings and changed casting policy")

# Lock the configuration before handing any cursor to a caller.
with duckdb.connect(config={"allow_unsigned_extensions": True}) as host:
    host.execute(f"LOAD '{binary}'")
    host.execute("""SET GLOBAL ducklake_optimizer_scope='session';
                    SET GLOBAL ducklake_optimizer_tables='lake.sales.events';
                    SET GLOBAL lock_configuration=true""")
    with host.cursor() as user:
        for statement in (
            "SET ducklake_optimizer_scope='trusted_instance'",
            "SET GLOBAL ducklake_optimizer_scope='trusted_instance'",
            "RESET ducklake_optimizer_scope",
            "SET ducklake_optimizer_tables='lake.sales.other'",
            "SET lock_configuration=false",
        ):
            try:
                user.execute(statement)
            except duckdb.InvalidInputException as exc:
                assert "lock" in str(exc).lower(), str(exc)
            else:
                raise AssertionError(statement)
        assert user.execute("""SELECT current_setting('ducklake_optimizer_scope'),
            current_setting('ducklake_optimizer_tables')""").fetchone() == ("session", "lake.sales.events")
    print("PASS locked host configuration rejects local and global changes")
