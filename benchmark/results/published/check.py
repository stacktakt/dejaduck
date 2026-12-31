"""Check the recorded S3 runs and recompute the reported numbers offline."""

import hashlib
import json
import math
from pathlib import Path
import re
from statistics import mean, median

if not __debug__:
    raise SystemExit("Run with assertions enabled")

root = Path(__file__).resolve().parent
modes = ["stock", "dejaduck"]
phases = ["first", "refresh"]


def load():
    workers = []
    for i, line in enumerate((root / "SHA256SUMS").read_text().splitlines()):
        sha, name = line.split("  ")
        assert name == f"worker{i}.json"
        data = (root / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == sha
        w = json.loads(data)
        assert w["worker"] == i and w["storage"] == "s3"
        assert w["engine"] == "v2.0.1" and w["source_id"] == "8d78114e90"
        assert w["lines"] == 100_000_000 and w["shipments"] == 25_000_000
        assert w["summary_tables"] == 5 and w["summary_bytes"] > 0 and w["explained"] == 20
        assert w["prep"]["ms"] > 0 and w["ingest"]["ms"] > 0 and w["prep"]["bytes"] > 0
        assert re.fullmatch("[0-9a-f]{64}", w["module_sha256"])
        assert all(re.fullmatch("[0-9a-f]{64}", v) for v in w["files"].values())
        expected = [(n, m, p) for n in range(i * 5, i * 5 + 5)
                    for m in (modes[::-1] if n % 2 else modes) for p in phases]
        assert [(r["rep"], r["mode"], r["phase"]) for r in w["samples"]] == expected
        for r in w["samples"]:
            assert r["tiles"] == 26 and r["missing"] == 0
            assert 0 < r["late_ms"] + r["on_time_ms"] <= r["wall_ms"] < math.inf
            assert r["phase"] == "refresh" or r["bytes"] > 0
            assert re.fullmatch("[0-9a-f]{64}", r["digest"])
        workers.append(w)
    assert len(workers) == 4
    assert all(w[k] == workers[0][k] for w in workers for k in ("files", "ducklake", "platform"))
    assert len({(s["snapshot"], s["digest"]) for w in workers for s in w["samples"]}) == 1
    return workers


def report(workers):
    print("1,040 paired chart comparisons matched (20 pairs × 26 charts × 2 phases)")
    print("Worker means", {k: mean(w[k]["ms"] for w in workers) for k in ["ingest", "prep"]})
    print("Mean summary bytes", mean(w["summary_bytes"] for w in workers))
    print("Mean preparation GET bytes", mean(w["prep"]["bytes"] for w in workers))
    for phase in phases:
        for field in ["wall_ms", "late_ms", "on_time_ms", "bytes", "gets"]:
            obs = [[r[field] for w in workers for r in w["samples"]
                    if r["mode"] == mode and r["phase"] == phase] for mode in modes]
            a, b = map(median, obs)
            print(phase, field, "medians", a, b, "ratio", round(a / b, 3) if b else "-",
                  "p95", *(sorted(v)[18] for v in obs), "means", *(mean(v) for v in obs),
                  "wins", sum(x > y for x, y in zip(*obs)))
    for n in [1, 2, 5]:
        totals = [[sum([r["wall_ms"] for r in w["samples"]
                        if r["mode"] == mode and r["phase"] == "first"][:n])
                   + (w["prep"]["ms"] if mode == "dejaduck" else 0) for w in workers]
                  for mode in modes]
        print(n, "fresh loads including prep, worker means", *map(mean, totals),
              "wins", sum(x > y for x, y in zip(*totals)))


if __name__ == "__main__":
    report(load())
