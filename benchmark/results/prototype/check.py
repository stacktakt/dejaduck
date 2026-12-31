"""Verify and summarize the paired S3 results offline with Python 3.12."""
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
ORIGINAL = HERE.with_name("prototype-original")
BASE = HERE.parents[1]
ARMS = ["stock", "combined"]
assert __debug__
CHECKSUMS = {
    filename: digest
    for digest, filename in (line.split() for line in (HERE / "SHA256SUMS").read_text().splitlines())
}


def load(directory=HERE):
    for filename in ("observations.csv", "workers.json"):
        key = f"{directory.name}/{filename}"
        expected = CHECKSUMS[key]
        assert hashlib.sha256((directory / filename).read_bytes()).hexdigest() == expected, key
    runs = json.loads((directory/"workers.json").read_bytes())
    assert [r["worker"] for r in runs] == list(range(4))
    for r in runs:
        assert r["remote"] and r["lines"] == 100000000 and r["ducklake"] == "08089b16dc"
        assert r["inputs"] == runs[0]["inputs"]
        assert r["binaries"] == runs[0]["binaries"] and len(set(r["binaries"].values())) == 2
        assert r["build"]["storage"] > 0 and 0 < r["build"]["wall"] < math.inf and r["build"]["bytes"] > 0
    for name in ("fixture.py", "dashboard.sql", "pages.json"):
        if directory == ORIGINAL and name == "pages.json":
            continue  # Only the rerun recorded the page layout hash.
        assert hashlib.sha256((BASE/name).read_bytes()).hexdigest() == runs[0]["inputs"][name]
    pages = json.loads((BASE/"pages.json").read_bytes())
    assert sum(map(len, pages.values())) == 26 and set(sum(pages.values(), [])) == set(range(20))
    with (directory/"observations.csv").open() as f:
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
        assert min(row["gets"], row["heads"], row["bytes"]) >= 0
    expected = [(w,j,a,p) for w in range(4) for j in range(5)
                for a in (ARMS if (j+w)%2 == 0 else ARMS[::-1]) for p in (0,1)]
    assert [(r["worker"],r["rep"],r["arm"],r["phase"]) for r in samples] == expected
    assert len({r["digest"] for r in samples}) == 1 and len(bytes.fromhex(samples[0]["digest"])) == 32
    for worker in runs:
        group = [r for r in samples if r["worker"] == worker["worker"]]
        assert len({r["version"] for r in group}) == 1
        assert sum(r["requests"] for r in group)+worker["setup"]["requests"]+worker["build"]["requests"] < 190000
    return runs, samples


def cumulative(runs, samples, n):
    """Sum fresh loads within each worker, charging preparation once."""
    totals = {arm: [] for arm in ARMS}
    for worker in runs:
        for arm in ARMS:
            loads = [r["wall"] for r in samples if r["worker"] == worker["worker"]
                     and r["arm"] == arm and r["phase"] == 0 and r["rep"] < n]
            assert len(loads) == n
            prep = worker["build"]["wall"] if arm == "combined" else 0
            totals[arm].append(prep + sum(loads))
    return totals


def report(runs, samples):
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
    print("Mean preparation GET bytes and stored bytes",
          *(mean(w["build"][k] for w in runs) for k in ("bytes", "storage")))
    traffic = samples + [w[step] for w in runs for step in ("setup", "build")]
    print("Logged S3 GET, HEAD, writes, all requests",
          *(sum(row.get(k, 0) for row in traffic) for k in ("gets", "heads", "puts", "requests")))
    for n in (1, 2, 5):
        totals = cumulative(runs, samples, n)
        print(n, "fresh loads including preparation, mean seconds stock and prototype",
              *(mean(totals[a]) for a in ARMS),
              "worker wins", sum(a > b for a, b in zip(totals["stock"], totals["combined"], strict=True)))


if __name__ == "__main__":
    previous, original = load(ORIGINAL)
    current, rerun = load()
    assert current[0]["binaries"]["combined"] != previous[0]["binaries"]["combined"]
    for name, digest in previous[0]["inputs"].items():
        assert current[0]["inputs"][name] == digest
    assert original[0]["digest"] == rerun[0]["digest"]
    print("Original S3 prototype")
    report(previous, original)
    print("S3 prototype rerun")
    report(current, rerun)
