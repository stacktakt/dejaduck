"""Verify and summarize the paired S3 results offline with Python 3.12."""
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
ARMS = ["stock", "combined"]
assert __debug__


def load():
    runs = json.loads((HERE/"workers.json").read_bytes())
    assert [r["worker"] for r in runs] == list(range(4))
    for r in runs:
        assert r["remote"] and r["lines"] == 100000000 and r["ducklake"] == "08089b16dc"
        assert r["inputs"] == runs[0]["inputs"]
        assert r["binaries"] == runs[0]["binaries"] and len(set(r["binaries"].values())) == 2
        assert r["build"]["storage"] > 0 and r["build"]["wall"] > 0 and r["build"]["bytes"] > 0
    for name in ("fixture.py", "dashboard.sql"):
        assert hashlib.sha256((BASE/name).read_bytes()).hexdigest() == runs[0]["inputs"][name]
    pages = json.loads((BASE/"pages.json").read_bytes())
    assert sum(map(len, pages.values())) == 26 and set(sum(pages.values(), [])) == set(range(20))
    with (HERE/"observations.csv").open() as f:
        samples = list(csv.DictReader(f))
    for row in samples:
        for k, v in row.items():
            if k not in ("arm", "digest"):
                row[k] = float(v) if k in ("wall", "cpu", "first", "all_first") else int(v)
        assert 0 < row["first"] <= row["all_first"] <= row["wall"] and math.isfinite(row["wall"])
        assert row["cpu"] > 0 and row["rss"] > 0 and row["count"] == 26 and not row["bad"]
        assert row["shared"] == (3 if row["arm"] == "combined" else 0)
        assert not row["producers"] and not row["consumers"]
        assert row["phase"] or (row["gets"] > 0 and row["bytes"] > 0)
        assert row["requests"] >= row["gets"] + row["heads"]
    expected = [(w,j,a,p) for w in range(4) for j in range(5)
                for a in (ARMS if (j+w)%2 == 0 else ARMS[::-1]) for p in (0,1)]
    assert [(r["worker"],r["rep"],r["arm"],r["phase"]) for r in samples] == expected
    assert len({r["digest"] for r in samples}) == 1 and len(bytes.fromhex(samples[0]["digest"])) == 32
    for worker in runs:
        group = [r for r in samples if r["worker"] == worker["worker"]]
        assert len({r["version"] for r in group}) == 1
        assert sum(r["requests"] for r in group)+worker["setup"]["requests"]+worker["build"]["requests"] < 190000
    return runs, samples


def report():
    runs, samples = load()
    print("Verified", sum(r["count"] for r in samples if r["arm"]=="combined"), "paired tile outputs")
    print("Build seconds mean and median", *(f(r["build"]["wall"] for r in runs) for f in (mean,median)))
    for phase in (0, 1):
        times = {}
        for arm in ARMS:
            group = [r for r in samples if r["phase"] == phase and r["arm"] == arm]
            times[arm] = [r["wall"] for r in group]
            print(phase, arm, "median, p95, mean", median(times[arm]), sorted(times[arm])[18], mean(times[arm]))
            print("Median CPU, GET, bytes, peak KiB, first, all pages started",
                  *(median(r[k] for r in group) for k in ("cpu", "gets", "bytes", "rss", "first", "all_first")))
        print("Ratio of medians", median(times["stock"])/median(times["combined"]),
              "wins", sum(a>b for a,b in zip(times["stock"], times["combined"], strict=True)))
    print("Paired dictionary rows", sum(r["paired_rows"] for r in samples))


if __name__ == "__main__":
    report()
