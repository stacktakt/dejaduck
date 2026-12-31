"""Four pinned readers and an independent appender on one trusted DuckDB instance."""

import csv
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from common import OUT, enable, events, lake, query, recording, report, rss

readers = 4
commits = int(os.getenv("COMMITS", "120"))
small = os.getenv("SMALL_SNAPSHOT") == "1"
initial = 60_000 if small else 120_000
batch = 200 if small else 2000
mode = os.getenv("MODE", "hybrid")
assert mode in ("shared","expanded","grouped", "exact", "hybrid")
if small:
    assert mode == "shared" and initial + batch * commits < 100000
label = "concurrent-" + mode + ("-small" if small else "")
gate = Barrier(readers + 1, timeout=60)
base = (
    "SELECT SUM(amount+0) AS amount_sum, COUNT(amount) AS amount_count FROM sales.events"
)
if small:
    base = "SELECT SUM(amount) AS amount_sum, COUNT(amount) AS amount_count FROM sales.events"
yes = base + " WHERE delivered=TRUE"
no = base + " WHERE delivered=FALSE"


def expected(sql, n):
    m = n // 2
    s, q = {yes: (m * (m - 1), m), no: (m * m, m), base: (n * (n - 1) // 2, n)}[sql]
    return ([("amount_sum", "HUGEINT"), ("amount_count", "BIGINT")], [(s, q)])


def verify(c, sql, n):
    value = query(c, sql)
    assert value == expected(sql, n), (sql, n, value, expected(sql, n))
    return value[1][0][0]


def version(c):
    return c.execute("FROM ducklake_current_snapshot('lake')").fetchone()[0]


def reader(k):
    out = []
    try:
        with db.cursor() as c:
            enable(c, mode, "trusted_instance")
            if small:
                c.execute("SET stacktakt_optimizer_min_rows=10000")
            for i in range(commits):
                n = initial + batch * i
                c.execute("BEGIN")
                old = version(c)
                pre = verify(c, yes, n)
                gate.wait()
                start = time.monotonic()
                same = verify(c, yes, n)
                different = verify(c, no, n)
                end = time.monotonic()
                gate.wait()
                pinned = verify(c, base, n)
                assert version(c) == old
                c.execute("COMMIT")
                new = version(c)
                assert new == old + 1, (new, old)
                fresh = verify(c, yes, n + batch)
                out.append(
                    {
                        "round": i,
                        "reader": k,
                        "rows": n,
                        "old_snapshot": old,
                        "new_snapshot": new,
                        "even_pre": pre,
                        "even_during": same,
                        "odd_during": different,
                        "all_after_pinned": pinned,
                        "even_fresh": fresh,
                        "read_start": start,
                        "read_end": end,
                    }
                )
                gate.wait()
    except Exception:
        gate.abort()
        raise
    return out


def write():
    out = []
    try:
        with db.cursor() as c:
            c.execute("USE lake")
            for i in range(commits):
                n = initial + batch * i
                gate.wait()
                start = time.monotonic()
                c.execute(
                    f"BEGIN; INSERT INTO sales.events SELECT i::BIGINT, i%2=0 FROM range({n},{n + batch}) t(i); COMMIT"
                )
                end = time.monotonic()
                gate.wait()
                gate.wait()
                out.append((start, end, rss()))
                if (i + 1) % 10 == 0:
                    print(
                        "commits", i + 1, "elapsed", round(end - origin, 2), flush=True
                    )
    except Exception:
        gate.abort()
        raise
    return out


origin = time.monotonic()
with lake(threads=2, memory="512MB") as db:
    db.execute(
        f"CREATE TABLE sales.events AS SELECT i::BIGINT AS amount,i%2=0 AS delivered FROM range({initial}) t(i)"
    )
    with recording() as logs, ThreadPoolExecutor(max_workers=readers + 1) as pool:
        jobs = [pool.submit(reader, i) for i in range(readers)]
        append = pool.submit(write)
        try:
            rows = [r for job in jobs for r in job.result(timeout=600)]
            updates = append.result(timeout=60)
        finally:
            if gate.broken:
                for j in [*jobs, append]:
                    if j.done() and j.exception():
                        print(repr(j.exception()), flush=True)
        traces = Counter(events(logs))
    assert db.execute("SELECT count(*) FROM sales.events").fetchone() == (
        initial + commits * batch,
    )
overlap = set()
for r in rows:
    s, e, mem = updates[r["round"]]
    r["overlap_ms"] = max(0, min(e, r["read_end"]) - max(s, r["read_start"])) * 1000
    if r["overlap_ms"] > 0:
        overlap.add(r["round"])
    r.update(write_start=s, write_end=e, rss_bytes=mem)
    for f in ("read_start", "read_end", "write_start", "write_end"):
        r[f] = round(r[f] - origin, 8)
rows.sort(key=lambda r: (r["round"], r["reader"]))
with (OUT / (label + ".csv")).open("w", newline="") as f:
    w = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
assert traces["exact_hit" if mode != "grouped" else "hit"] > 0 and overlap
if small:
    assert traces["exact_fill"] >= commits and not traces["fill"], traces
report(
    label,
    {
        "readers": readers,
        "commits": commits,
        "initial_rows": initial,
        "final_rows": initial + commits * batch,
        "typed_checks": len(rows) * 5,
        "stale_results": 0,
        "read_transactions_pinned_across_commit": len(rows),
        "commits_with_timing_overlap": len(overlap),
        "reader_windows_with_timing_overlap": sum(r["overlap_ms"] > 0 for r in rows),
        "seconds": time.monotonic() - origin,
        "events": dict(traces),
    },
)
