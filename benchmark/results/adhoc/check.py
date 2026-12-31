"""Offline verification for fresh local readers and the separate SQL coverage runs."""

import hashlib
import json
import math
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
ARMS = ("stock", "candidate")
ROUTES = {
    "filters": ["access_group"],
    "star": ["access_join"],
    "windows": ["access_order", "access_window"],
    "range": ["access_group"],
    "detail": ["access_prune"],
    "distinct": [],
}
ORDER = [("fresh", k) for k in ROUTES] + [("sequence", k) for k in list(ROUTES)[:4]]
assert __debug__


def verify(name, order, pairs):
    data = json.loads((HERE / (name + ".json")).read_text())
    runs = data["runs"]
    assert [(r["rep"], r["arm"]) for r in runs] == [
        (i, arm) for i in range(pairs) for arm in (ARMS if i % 2 == 0 else ARMS[::-1])
    ]
    assert len({row["version"] for run in runs for row in run["rows"]}) == 1
    for run in runs:
        assert [(r["stage"], r["query"]) for r in run["rows"]] == order
        for r in run["rows"]:
            assert r["rows"] >= 0 and r["files"] >= 0 and 0 <= r["fact"] <= r["read"]
            assert min(r["rss"], run["rss"]) > 0 and r["version"] > 0
            assert all(0 < r[k] < math.inf for k in ("wall", "cpu"))
            assert all(len(bytes.fromhex(r[k])) == 32 for k in ("sql", "result"))
            if r["stage"] == "fresh":
                assert r["setup"]["wall"] > 0 and r["setup"]["cpu"] > 0
            if run["arm"] == "stock":
                assert not r["events"]
            elif name == "sales":
                expected = list(ROUTES[r["query"]])
                if r["stage"] == "sequence" and r["query"] != "filters":
                    expected.append("fusion_fill" if r["query"] == "star" else "fusion_hit")
                assert r["events"] == expected, r
                if expected and r["query"] != "detail":
                    assert r["fact"] == 0
                if "fusion_hit" in expected:
                    assert r["read"] == 0
                if r["query"] == "detail":
                    assert r["files"] == 2 and r["fact"] > 0
    for a, b in zip(runs[::2], runs[1::2], strict=True):
        for x, y in zip(a["rows"], b["rows"], strict=True):
            assert all(x[k] == y[k] for k in ("stage", "query", "version", "sql", "rows", "result")), (x, y)
    for i in range(len(order)):
        assert len({r["rows"][i]["sql"] for r in runs}) == 1
    return data["prep"], [[r for r in runs if r["arm"] == arm] for arm in ARMS]


def series(arms, stage, query=None, metric="wall"):
    return [
        [
            sum(
                r[metric]
                for r in run["rows"]
                if r["stage"] == stage and (query is None or r["query"] == query)
            )
            for run in group
        ]
        for group in arms
    ]


def report(arms, stage, query=None):
    stock, candidate = series(arms, stage, query)
    wins = sum(y < x for x, y in zip(stock, candidate, strict=True))
    print(
        f"{stage:9} {str(query or 'total'):9} median ms {1000 * median(stock):8.2f} {1000 * median(candidate):8.2f}"
        f"  ratio {median(stock) / median(candidate):5.2f} wins {wins}/{len(stock)}"
    )
    for key in ("cpu", "read"):
        print(" " * 20, key, *(round(median(g), 5) for g in series(arms, stage, query, key)))


def main():
    for line in (HERE / "SHA256SUMS").read_text().splitlines():
        expected, name = line.split("  ", 1)
        assert Path(name).name == name and hashlib.sha256((HERE / name).read_bytes()).hexdigest() == expected
    prep, arms = verify("sales", ORDER, 12)
    assert prep["source_rows"] == 2_000_002 and prep["images"] == prep["cells"] == 2
    assert (
        prep["storage"] > 0 and prep["descriptor"] > 0 and prep["build"]["fact"] > prep["update"]["fact"] > 0
    )
    for k in ("ingest", "build", "correction", "update"):
        row = prep[k]
        assert min(row["wall"], row["cpu"], row["rss"]) > 0
        print(k, "seconds", round(row["wall"], 4), "read", row["read"])
    print(
        "Peak process KiB",
        *(median(max([r["rss"], *(q["rss"] for q in r["rows"])]) for r in g) for g in arms),
    )
    blocks = (HERE / "sales.sql").read_text().split("-- query ")[1:]
    sql = dict(block.strip().removesuffix(";").split("\n", 1) for block in blocks)
    assert list(sql) == list(ROUTES)
    for group in arms:
        for run in group:
            for row in run["rows"]:
                assert row["sql"] == hashlib.sha256(sql[row["query"]].encode()).hexdigest()
    for query in ROUTES:
        report(arms, "fresh", query)
    report(arms, "fresh")
    report(arms, "sequence")
    print(
        "Fresh queries including instance setup, seconds",
        *(
            median(
                sum(q["wall"] + q["setup"]["wall"] for q in run["rows"] if q["stage"] == "fresh") for run in g
            )
            for g in arms
        ),
    )
    for stage in ("fresh", "sequence"):
        a, b = series(arms, stage)
        delta = median(a) - median(b)
        overhead = prep["build"]["wall"] + prep["update"]["wall"]
        print(stage, "nearest rank p95 seconds", max(a), max(b))
        print(stage, "median query time plus build and maintenance", median(a), median(b) + overhead)
        print(
            stage, "estimated batches to recover prep", math.ceil(overhead / delta) if delta > 0 else "none"
        )
    total = len(ORDER) * 12
    for suite, n, tables in (("tpch", 22, 8), ("tpcds", 99, 24)):
        prep, arms = verify(suite, [("suite", i) for i in range(1, n + 1)], 2)
        assert prep["scale"] == 0.01 and prep["tables"] == tables and prep["published"] == 0
        assert all(set(row["events"]) <= {"exact_fill"} for run in arms[1] for row in run["rows"])
        print(
            suite,
            "queries saving a new answer on each pass",
            [sum(bool(r["events"]) for r in run["rows"]) for run in arms[1]],
        )
        slower = sum(median(g[1]) > median(g[0]) for g in (series(arms, "suite", i) for i in range(1, n + 1)))
        print(suite, "queries with higher median time", slower)
        report(arms, "suite")
        total += n * 2
    print(f"PASS {total} paired outputs across 6 synthetic statements and 121 suite queries")


if __name__ == "__main__":
    main()
