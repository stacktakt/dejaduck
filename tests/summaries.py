"""The first result in a fresh, locked instance can use one exact publication."""
import contextlib
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

import duckdb

from correctness import binary, execute
from publish import publish
from hybrid import observed

assert __debug__ and duckdb.__version__ == "2.0.1"
DEFS = {("sales", "events"): [(["k", "flag"], ["v"], ["v", "*"])]}
TOTAL = "SELECT SUM(v) AS n FROM sales.events"
GROUPED = ("SELECT k, COUNT(v) AS n, SUM(v) AS s, COUNT(*) AS m FROM sales.events "
           "GROUP BY k ORDER BY k DESC NULLS FIRST LIMIT 10")


def attach():
    c = duckdb.connect(config={"threads": 2, "allow_unsigned_extensions": True})
    c.execute("LOAD ducklake; ATTACH 'ducklake:test.db' AS lake "
              "(DATA_PATH 'files/', DATA_INLINING_ROW_LIMIT 0); USE lake")
    return c


def reader(generation, lock=True, scope="session", tables="lake.sales.events", minimum=0, trace=False):
    c = attach()
    c.execute(f"LOAD '{binary}'")
    assert c.execute("SELECT current_setting('dejaduck_generation')").fetchone() == ("",)
    c.execute(f"""SET GLOBAL dejaduck_scope='{scope}';
                  SET GLOBAL dejaduck_tables='{tables}';
                  SET GLOBAL dejaduck_mode='shared';
                  SET GLOBAL dejaduck_min_rows={minimum};
                  SET GLOBAL dejaduck_trace={trace};
                  SET GLOBAL dejaduck_generation='{generation}'""")
    if lock:
        c.execute("SET GLOBAL lock_configuration=true")
    return c


def matches(c, query):
    return "__dejaduck_v1_" in c.execute("EXPLAIN " + query).fetchone()[1]


def version(c):
    return c.execute("FROM ducklake_current_snapshot('lake')").fetchone()[0]


def setup():
    with attach() as c:
        c.execute("""CREATE SCHEMA sales;
            CREATE TABLE sales.events (k INTEGER, flag BOOLEAN, v BIGINT);
            INSERT INTO sales.events VALUES (1,true,10), (1,true,10), (2,true,NULL);
            INSERT INTO sales.events VALUES (2,NULL,NULL),(NULL,false,-1),(NULL,true,NULL)""")
        return publish(c, "lake", DEFS)


with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
    gen = setup()
    for kwargs in (dict(lock=False), dict(scope="off"), dict(tables="lake.sales.other"),
                   dict(minimum=10000)):
        with reader(gen, **kwargs) as c:
            assert not matches(c, TOTAL)
    for missing in ("", gen[:-1], gen + ";", gen.split("_")[0] + "_" + "0"*32):
        with reader(missing) as c:
            assert not matches(c, TOTAL)
            assert c.execute(TOTAL).fetchall() == [(19,)]
    queries = [GROUPED, TOTAL, TOTAL + " WHERE flag=false",
               "SELECT COUNT(*) AS n, SUM(v) AS s FROM sales.events WHERE flag=true",
               "SELECT k AS x, SUM(v) AS y FROM sales.events GROUP BY k ORDER BY x LIMIT 1"]
    misses = ["SELECT SUM(k) AS s FROM sales.events",
              "SELECT COUNT(DISTINCT v) AS n FROM sales.events",
              "SELECT k, SUM(v) AS s FROM sales.events GROUP BY k LIMIT 1",
              "SELECT v, COUNT(*) AS n FROM sales.events GROUP BY v ORDER BY v",
              "SELECT SUM(v) AS s FROM sales.events WHERE k=1",
              TOTAL + " AT (VERSION => 3)",
              "SELECT SUM(x.v) AS s FROM sales.events x JOIN sales.events y USING(k)"]
    with attach() as stock:
        expected = [execute(stock, q) for q in queries]
    with reader(gen) as c:
        for q, answer in zip(queries, expected, strict=True):
            assert matches(c, q), q
            assert execute(c, q) == answer, q
        assert all(not matches(c, q) for q in misses)
        with c.cursor() as peer:
            peer.execute("USE lake")
            for statement in ("RESET dejaduck_generation",
                              "SET GLOBAL dejaduck_generation='x'",
                              "SET dejaduck_generation='x'"):
                try:
                    peer.execute(statement)
                except duckdb.InvalidInputException as exc:
                    assert "lock" in str(exc).lower()
                else:
                    raise AssertionError(statement)
    print("PASS fresh instance, typed NULLs, duplicates, order, filters, lock and unsupported plans")

    with reader(gen) as c:
        c.execute("BEGIN; INSERT INTO sales.events VALUES (9, false, 3)")
        assert not matches(c, TOTAL)
        assert c.execute(TOTAL).fetchone() == (22,)
        c.execute("ROLLBACK")
        assert matches(c, TOTAL)
        c.execute("PREPARE report AS " + TOTAL)
        c.execute("BEGIN")
        before = version(c)
        with c.cursor() as writer:
            writer.execute("USE lake")
            writer.execute("BEGIN; UPDATE sales.events SET v=6 WHERE k=1; "
                           "DELETE FROM sales.events WHERE flag=false; COMMIT")
            assert version(writer) > before and not matches(writer, GROUPED)
            assert writer.execute(TOTAL).fetchone() == (12,)
        assert matches(c, GROUPED)
        assert execute(c, GROUPED) == expected[0]
        c.execute("COMMIT")
        assert c.execute("EXECUTE report").fetchone() == (12,)
        assert not matches(c, TOTAL)
        c.execute(f"CALL ducklake_expire_snapshots('lake', versions => [{before}])")
        assert not c.execute(f"FROM ducklake_snapshots('lake') WHERE snapshot_id={before}").fetchall()
        assert c.execute(TOTAL).fetchone() == (12,)
    print("PASS local writes, rollback, concurrent correction and delete, pinned reads, PREPARE and expiry")

    with attach() as c:
        gen = publish(c, "lake", DEFS)
    with reader(gen) as c:
        assert matches(c, TOTAL)
        before = version(c)
        c.execute("CALL ducklake_rewrite_data_files('lake','events',schema=>'sales',delete_threshold=>0.0)")
        assert version(c) > before and not matches(c, TOTAL)
        assert c.execute(TOTAL).fetchone() == (12,)
    for update, expected_value in [
        ("DELETE FROM sales.__dejaduck_v1_{gen}_0_events", 12),
        ("DROP TABLE sales.events; CREATE TABLE sales.events AS "
         "SELECT 42::BIGINT AS v, 1::INT AS k, true AS flag", 42),
    ]:
        with attach() as c:
            gen = publish(c, "lake", DEFS)
        with reader(gen) as c:
            assert matches(c, TOTAL)
            c.execute(update.format(gen=gen))
            assert not matches(c, TOTAL)
            assert c.execute(TOTAL).fetchone() == (expected_value,)
    print("PASS compaction, publication edits and same-name schema replacement")

    with attach() as c:
        before = version(c)
        try:
            publish(c, "lake", {**DEFS, ("sales", "missing"): DEFS["sales", "events"]})
        except duckdb.CatalogException:
            pass
        else:
            raise AssertionError("partial publication accepted")
        assert version(c) == before
        c.execute("DELETE FROM sales.events")
        gen = publish(c, "lake", DEFS)
    with reader(gen) as c:
        empty = "SELECT COUNT(v) AS n, COUNT(*) AS m, SUM(v) AS s FROM sales.events"
        assert matches(c, empty)
        assert c.execute(empty).fetchall() == [(0, 0, None)]
        assert c.execute(GROUPED).fetchall() == []
    print("PASS failed build rolls back every table and empty results preserve COUNT vs SUM")

    with attach() as c:
        c.execute("INSERT INTO sales.events SELECT i::BIGINT, i::INT, true FROM range(400000) t(i)")
        gen = publish(c, "lake", DEFS)
    with reader(gen, scope="trusted_instance") as c:
        assert matches(c, TOTAL)
        done = threading.Event()

        def cancel():
            while not done.wait(0.0005):
                c.interrupt()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(cancel)
            try:
                c.execute(TOTAL).fetchall()
            except duckdb.InterruptException:
                pass
            else:
                raise AssertionError("execution completed before cancellation")
            finally:
                done.set()
                pending.result()
        assert matches(c, TOTAL)
        assert c.execute(TOTAL).fetchone() == (79999800000,)
        assert c.execute(TOTAL).fetchone() == (79999800000,)
    print("PASS interrupted summary query and retry")


class InterveningWriter:
    """Commit a correction on a separate connection just before publication."""
    def __init__(self, db):
        self.db = db

    def execute(self, sql):
        if sql == "COMMIT":
            with self.db.cursor() as peer:
                peer.execute("INSERT INTO lake.sales.events VALUES (7,true,100)")
        return self.db.execute(sql)

    def rollback(self):
        self.db.rollback()


with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
    setup()
    with attach() as c:
        before = version(c)
        try:
            publish(InterveningWriter(c), "lake", DEFS)
        except RuntimeError as exc:
            assert "Intervening commit" in str(exc)
        else:
            raise AssertionError("publisher exposed a stale generation")
        assert version(c) == before + 2
        name, = c.execute(f"""SELECT table_name FROM ducklake_table_info('lake')
            WHERE starts_with(table_name,'__dejaduck_v1_{before+1}_')""").fetchone()
        stale = name.removeprefix("__dejaduck_v1_").removesuffix("_0_events")
    # Even if a host hands out the discarded token, it cannot select the table.
    with reader(stale) as c:
        assert not matches(c, TOTAL)
        assert c.execute(TOTAL).fetchone() == (119,)
    print("PASS intervening publication commit is unreachable")


with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
    with attach() as c:
        c.execute("""CREATE SCHEMA sales;
            CREATE TABLE sales.days AS SELECT DATE '2025-01-01' + i::INT AS d, i AS v
            FROM range(365) t(i)""")
        gen = publish(c, "lake", {("sales", "days"): [(["d"], ["v"], [])]})
    with reader(gen, tables="lake.sales.days", trace=True) as c:
        q = ("SELECT SUM(v) AS total FROM sales.days "
             "WHERE d BETWEEN DATE '2025-02-07' AND DATE '2025-02-07' LIMIT 500")
        assert not matches(c, q)
        result, trace = observed(c, q)
        assert result == ([("total", "HUGEINT")], [(37,)])
        assert "fill" not in trace and "hit" not in trace, trace
        assert observed(c, q)[0] == result
    print("PASS publication mode preserves the original date range scan")


# Expose a low bit that would disappear on a HUGEINT -> DOUBLE Parquet round trip.
with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
    with attach() as c:
        c.execute("""CREATE SCHEMA sales;
            CREATE TABLE sales.events (k INTEGER, flag BOOLEAN, v BIGINT);
            INSERT INTO sales.events VALUES
              (1,true,9007199254740992), (1,true,1), (2,false,NULL), (3,NULL,-1)""")
        gen = publish(c, "lake", DEFS)
        types = c.execute(f"DESCRIBE sales.__dejaduck_v1_{gen}_0_events").fetchall()
        assert dict(row[:2] for row in types)["sum_v"] == "DECIMAL(38,0)"
    with reader(gen, trace=True) as c:
        q = TOTAL + " WHERE flag=true"
        assert matches(c, q)
        result, trace = observed(c, q)
        assert result == ([("n", "HUGEINT")], [(9007199254740993,)])
        assert "exact_fill" in trace
        assert observed(c, q) == (result, ["exact_hit"])
    print("PASS exact Parquet sums above 2^53 and same-snapshot result reuse")


# Storage types, table identity and the publisher's row marker are part of
# the format. A lookalike view or an old DOUBLE-backed state must not match.
for kind, projection in [
    ("TABLE", "99::HUGEINT AS sum_v, true AS __dd_rows_1"),
    ("TABLE", "99::DECIMAL(38,0) AS sum_v"),
    ("VIEW", "99::DECIMAL(38,0) AS sum_v, true AS __dd_rows_1"),
]:
    with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
        setup()
        with attach() as c:
            gen = f"{version(c)+1}_" + "1"*32
            c.execute(f"CREATE {kind} sales.__dejaduck_v1_{gen}_0_events AS SELECT {projection}")
            assert version(c) == int(gen.split("_")[0])
        with reader(gen) as c:
            assert not matches(c, TOTAL)
            assert c.execute(TOTAL).fetchone() == (19,)
print("PASS malformed, legacy and view publications fall back to the base table")
