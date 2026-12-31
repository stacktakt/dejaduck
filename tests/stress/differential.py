"""Seeded, typed stock-vs-extension checks with programmatically generated SQL."""

import collections
import csv
import json
import os
import random
import time

from common import OUT, digest, enable, events, lake, query, recording, report

seed = 104729
rng = random.Random(seed)
mode = os.getenv("MODE", "hybrid")
assert mode in ("shared","expanded", "hybrid", "grouped", "exact")
gkeys = [
    "zone",
    "route",
    "ship_day",
    "paid",
    "urgent",
    "date_trunc('month',ship_day)",
    "date_trunc('quarter',ship_day)",
    "date_trunc('year',ship_day)",
    "date_trunc('week',ship_day)",
]
measures = [
    "SUM(cents)",
    "COUNT(cents)",
    "SUM(units)",
    "COUNT(units)",
    "SUM(tax)",
    "COUNT(tax)",
    "SUM(cents)/NULLIF(100,0)",
    "SUM(units)/NULLIF(0,0)",
    "SUM(tax)/NULLIF(7,0)",
]
unsupported = [
    "AVG(units)",
    "COUNT(DISTINCT units)",
    "SUM(units+1)",
    "MIN(cents)",
    "MAX(units)",
    "SUM(tax) FILTER(WHERE urgent)",
    "SUM(cents)::VARCHAR",
]


def make_sql(unsupported_case):
    dims = rng.sample(gkeys, rng.choice([0, 1, 1, 1, 2, 2, 3]))
    choices = rng.sample(measures, rng.randint(1, 3))
    if unsupported_case:
        choices[0] = rng.choice(unsupported)
    projections = [f"{expr} AS k{i}" for i, expr in enumerate(dims)] + [
        f"{expr} AS v{i}" for i, expr in enumerate(choices)
    ]
    rng.shuffle(projections)
    sql = "SELECT " + ", ".join(projections) + " FROM sales.events"
    sql += rng.choice(
        [
            "",
            "",
            " WHERE paid=TRUE",
            " WHERE paid=FALSE",
            " WHERE urgent=TRUE",
            " WHERE urgent=FALSE",
        ]
    )
    if dims:
        sql += " GROUP BY " + ", ".join(dims)
        if rng.random() < 0.72:
            keys = [f"k{i}" for i in range(len(dims))]
            rng.shuffle(keys)
            sql += " ORDER BY " + ", ".join(
                k
                + rng.choice([" ASC", " DESC"])
                + rng.choice([" NULLS FIRST", " NULLS LAST"])
                for k in keys
            )
            sql += rng.choice(["", " LIMIT 1", " LIMIT 17", " LIMIT 999"])
    return sql


schema = """CREATE TABLE sales.events AS SELECT
 if(i%13=0,NULL,(i%55-28)*1000)::BIGINT AS cents,
 if(i%5=0,NULL,i%3-1)::INTEGER AS units,
 if(i%17=0,NULL,i%11-8)::BIGINT AS tax,
 if(i%8=0,NULL,i%2=0)::BOOLEAN AS paid,
 if(i%9=0,NULL,i%3=0)::BOOLEAN AS urgent,
 if(i%19=0,NULL,['A','z','Z','α','🎯','北',''][1+i%7])::VARCHAR AS zone,
 (i%4)::INTEGER AS route,
 if(i%51=0,NULL,DATE '2023-12-17'+(i%108)::INT) AS ship_day
 FROM range(600) t(i)"""
states = [
    schema,
    "INSERT INTO sales.events VALUES (9223372036854775807,NULL,-11,TRUE,NULL,'Σ',4,DATE '2024-02-29'), (-9223372036854775807,0,0,FALSE,TRUE,'é',5,DATE '2025-01-02'), (NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL)",
    "UPDATE sales.events SET paid=NOT paid, units=units+17, zone='ß' WHERE route=0",
    "DELETE FROM sales.events WHERE urgent IS NULL OR paid IS FALSE",
    "INSERT INTO sales.events SELECT * FROM sales.events WHERE route=2",
    "DELETE FROM sales.events WHERE true",
]
seen = set()
counters = collections.Counter()
tags = collections.Counter()
started = time.monotonic()
label = "random-" + mode
with (
    lake(False) as stock,
    lake() as optimized,
    (OUT / (label + ".csv")).open("w", newline="") as f,
):
    w = csv.writer(f, lineterminator="\n")
    w.writerow(
        [
            "state",
            "case",
            "shape",
            "sql",
            "stock_sha256",
            "first_sha256",
            "repeat_sha256",
            "first_events",
            "repeat_events",
        ]
    )
    enable(optimized, mode)
    for block, statement in enumerate(states):
        for db in (stock, optimized):
            db.execute(statement)
        with recording() as log:
            for index in range(400):
                fallback = index % 8 == 0
                sql = make_sql(fallback)
                while sql in seen:
                    sql = make_sql(fallback)
                seen.add(sql)
                ref = query(stock, sql)
                values = []
                tr = []
                for _ in range(2):
                    answer = query(optimized, sql)
                    trace = events(log)
                    values.append(digest(answer))
                    tr.append(trace)
                    counters["comparisons"] += 1
                    if answer != ref:
                        counters["incorrect"] += 1
                        with (OUT / (label + "-failures.jsonl")).open("a") as bad:
                            bad.write(
                                json.dumps(
                                    {
                                        "sql": sql,
                                        "block": block,
                                        "expected": repr(ref)[:400],
                                        "actual": repr(answer)[:400],
                                        "trace": trace,
                                    }
                                )
                                + "\n"
                            )
                    tags.update(trace)
                    if fallback:
                        if mode not in ("expanded","shared"): assert not trace, (sql, trace)
                if fallback:
                    counters["previous_fallback_sql"] += 1
                if any(tr):
                    counters["sql_with_events"] += 1
                if any("hit" in tag for tag in tr[1]):
                    counters["repeat_hits"] += 1
                w.writerow(
                    [
                        block,
                        index,
                        "extended" if fallback else "aggregate",
                        sql,
                        digest(ref),
                        *values,
                        *[" ".join(t) for t in tr],
                    ]
                )
                if index % 100 == 99:
                    f.flush()
                    print(
                        block,
                        index,
                        round(time.monotonic() - started, 1),
                        dict(counters),
                        flush=True,
                    )
report(
    label,
    {
        "seed": seed,
        "unique_sql": len(seen),
        "states": len(states),
        "matches": counters["comparisons"] - counters["incorrect"],
        "mismatches": counters["incorrect"],
        "counters": dict(counters),
        "events": dict(tags),
        "seconds": time.monotonic() - started,
    },
)
assert counters["incorrect"] == 0 and counters["repeat_hits"] > 0
