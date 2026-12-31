"""Recheck typed-output fingerprints, sample counts and dashboard statistics offline."""

import csv
import json
import statistics as stats
from collections import Counter, defaultdict
from pathlib import Path

if not __debug__:
    raise RuntimeError("Enable assertions to validate the measurements")

root = Path(__file__).resolve().parent
metadata = json.loads((root / "runs.json").read_text())
telemetry = json.loads((root / "telemetry.json").read_text())
with (root / "rounds.csv").open(newline="") as f:
    rows = list(csv.DictReader(f))

groups = defaultdict(dict)
counts = Counter()
requests = Counter()
fingerprints = {}
seen = set()
for r in rows:
    study, run, mode = r["study"], r["run"], r["mode"]
    seq = (run, int(r["seq"]))
    assert seq not in seen
    seen.add(seq)
    assert metadata[run]["engine"] == "2.0.1" and metadata[run]["remote"]
    n = int(r["rows"])
    shape, phase = r["workload"], r["phase"]
    requests[run] += int(r["responses"])
    counts[study, mode] += int(r["outputs"])
    # An overlapping reader must see the original result until it changes snapshot.
    target = "full" if shape == "write" else shape
    part = phase if target in ("different", "mixed") else ""
    key = (n, target, part, r["version"])
    digest = r["result_sha256"]
    assert len(digest) == 64 and fingerprints.setdefault(key, digest) == digest, seq
    if shape == "full":
        bucket = groups[study, n, phase, mode]
        pair = (run, int(r["rep"]))
        assert pair not in bucket
        bucket[pair] = float(r["wall"])

assert len(rows) == 418 and len(requests) == len(metadata) == 10
assert len(telemetry) == 72
assert {(r["run"], r["seq"]) for r in telemetry} == {
    (r["run"], int(r["seq"])) for r in rows if r["study"] == "diagnostic"
}
assert fingerprints[10000000, "full", "", "5"] != fingerprints[10000000, "full", "", "6"]
for run, total in requests.items():
    assert total < (200000 if run == "bi" else 450000)
for study, expected in [("original", 2124), ("diagnostic", 624)]:
    assert counts[study, "shared"] == counts[study, "stock"] == expected
    assert counts[study, "expanded"] == (2072 if study == "original" else 624)
    for n in ([60000, 10000000, 100000000, 250000000] if study == "original" else [100000000]):
        for phase in ("fresh", "repeat"):
            stock = groups[study, n, phase, "stock"]
            assert len(stock) == (12 if study == "diagnostic" else 2 if n == 250000000 else 4)
            for mode in ("stock", "expanded", "shared"):
                data = groups[study, n, phase, mode]
                assert data.keys() == stock.keys()
                values = data.values()
                wins = sum(t < stock[k] for k, t in data.items())
                print(study, n, phase, mode, f"mean {stats.mean(values):.5f}s",
                      f"median {stats.median(values):.5f}s", f"max {max(values):.5f}s",
                      f"faster than stock {wins}/{len(data)}")
