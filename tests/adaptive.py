"""Small-source admission and ranked sharing over independent DuckDB statements."""
import contextlib
import tempfile

import duckdb

from hybrid import binary, observed, select_mode

assert __debug__ and duckdb.__version__ == "2.0.1"


def check(query, expected=None, forbidden=()):
    db.execute("SET stacktakt_optimizer_scope='off'")
    reference, trace = observed(db, query)
    assert not trace
    db.execute("SET stacktakt_optimizer_scope='session'")
    actual, trace = observed(db, query)
    assert actual == reference, (query, actual, reference, trace)
    if expected:
        assert expected in trace, (query, trace)
    assert set(forbidden).isdisjoint(trace), (query, trace)


with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), duckdb.connect(
    config={"allow_unsigned_extensions": True, "threads": 1}
) as db:
    db.execute(f"LOAD '{binary}'; LOAD ducklake")
    db.execute("""ATTACH 'ducklake:demo.db' AS lake (DATA_PATH 'files/'); USE lake;
        CREATE SCHEMA sales;
        CREATE TABLE sales.events AS SELECT (i%4)::INTEGER AS k, i::BIGINT AS amount FROM range(60000) t(i);
        CREATE TABLE sales.many AS SELECT (CASE WHEN i<5 THEN 'a' WHEN i<9 THEN 'b'
           WHEN i<12 THEN 'c' WHEN i<14 THEN 'd' ELSE NULL END) AS region, i%2 AS channel
           FROM range(15) t(i)""")
    select_mode(db, "shared")
    db.execute("SET stacktakt_optimizer_min_rows=10000")
    q = "SELECT SUM(amount) AS amount FROM sales.events LIMIT 500"
    check(q, "exact_fill")
    check(q, "exact_hit")
    db.execute("INSERT INTO sales.events VALUES (0, 99)")
    check(q, "exact_fill", ["exact_hit"])
    db.execute("SET stacktakt_optimizer_min_rows=100000")
    check(q, forbidden=["exact_hit", "exact_fill", "hit", "fill"])
    db.execute("SET stacktakt_optimizer_min_rows=10000")
    limited = "SELECT k, SUM(amount) AS total FROM sales.events GROUP BY k ORDER BY k LIMIT 1"
    for _ in range(2):
        check(limited, forbidden=["exact_hit", "exact_fill"])
    print("PASS small table, saturated limit, explicit threshold and write")
    select_mode(db, "shared")
    producer = "SELECT region, COUNT(*) AS n FROM sales.many GROUP BY region ORDER BY n DESC LIMIT 3"
    consumer = "SELECT 42, region, COUNT(*) AS n FROM sales.many GROUP BY 1, region ORDER BY n DESC LIMIT 3"
    check(producer, "exact_fill")
    check(consumer, "projection_hit")
    check(consumer.replace("42", "7"), "projection_hit")
    for other in (
        consumer.replace("region", "channel"),
        consumer.replace("DESC", "ASC"),
        consumer.replace("LIMIT 3", "LIMIT 2"),
        consumer.replace("GROUP BY", "WHERE channel = 1 GROUP BY"),
        consumer.replace("COUNT(*)", "COUNT(region)"),
        consumer + " OFFSET 1",
    ):
        check(other, forbidden=["projection_hit"])
    db.execute("INSERT INTO sales.many VALUES ('a', 1)")
    check(consumer, forbidden=["projection_hit"])
    check(producer, "exact_fill")
    check(consumer, "projection_hit")
    db.execute("INSERT INTO sales.many VALUES ('d', 1)")
    # The third and fourth keys tie. Neither key can be assumed to win.
    rows, trace = observed(db, producer)
    assert len(rows[1]) == 3 and "exact_fill" not in trace, (rows, trace)
    rows, trace = observed(db, consumer)
    assert [r[2] for r in rows[1]] == [6, 4, 3] and "projection_hit" not in trace
    print("PASS projection reuse, labels, near misses, snapshot change and cutoff tie")

with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), duckdb.connect(
    config={"allow_unsigned_extensions": True, "threads": 2}
) as db:
    db.execute(f"LOAD '{binary}'; LOAD ducklake")
    db.execute("""ATTACH 'ducklake:demo.db' AS lake (DATA_PATH 'files/'); USE lake;
        CREATE SCHEMA sales;
        CREATE TABLE sales.events AS SELECT 1::BIGINT AS amount FROM range(60000)""")

    def configure(conn, scope="session"):
        select_mode(conn, "shared", scope)
        conn.execute("SET stacktakt_optimizer_min_rows=10000")
        conn.execute("SET stacktakt_optimizer_adaptive=true")

    def run(conn, event, value=60000, sql=q):
        (_, rows), trace = observed(conn, sql)
        assert rows == [(value,)] and trace == ([event] if event else []), (rows, trace)

    configure(db)
    # Dashboard tools probe tables before issuing aggregate tiles. A plain
    # projection cannot hit the cache and must not consume an admission slot.
    run(db, None, 1, "SELECT 1 FROM sales.events LIMIT 1")
    run(db, None, 1, "SELECT amount FROM sales.events LIMIT 1")
    run(db, None, 1, "SELECT COUNT(*) FROM range(1)")
    run(db, "deferred")
    with db.cursor() as peer:
        configure(peer)
        run(peer, "deferred")
        run(db, "exact_fill")
        run(peer, "exact_fill")
        run(db, "exact_hit")
        db.execute("SET stacktakt_optimizer_tables=''")
        run(db, None)
        configure(db)
        db.execute("BEGIN")
        run(db, "exact_hit")
        peer.execute("INSERT INTO sales.events VALUES (3)")
        run(db, "exact_hit")
        db.execute("COMMIT")
        run(db, "exact_fill", 60003)
        run(db, "exact_hit", 60003)
        for i in range(128):
            run(db, "deferred", 60003, q.replace("AS amount", f"AS n{i}"))
        run(db, "deferred", 60003)
        configure(db, "trusted_instance")
        configure(peer, "trusted_instance")
        run(db, "exact_fill", 60003)
        run(peer, "exact_hit", 60003)
    print("PASS adaptive admission, bounded history, isolation, approval, snapshots and trusted reuse")
