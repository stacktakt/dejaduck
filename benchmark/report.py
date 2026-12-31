"""Summarize retained measurements without querying DuckDB or S3."""

import csv
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path


def report(path):
    rows = defaultdict(list)
    with path.open() as f:
        history = path.suffix == ".csv"
        for r in csv.DictReader(f) if history else map(json.loads, f):
            if not history and sum(len(v) for v in r["digests"].values()) != 26:
                raise ValueError("missing tile")
            key = (int(r["lines"]), int(r["workers"]), r["cache"], r["mode"])
            rows[key].append(r)
    if not rows:
        raise ValueError("empty input")
    print(
        "lines readers phase mode n mean_s median_s p95_s mean_cpu_s mean_GET mean_HEAD mean_MB"
    )
    for key, batch in sorted(rows.items()):
        times = sorted(float(r["wall"]) for r in batch)
        print(
            *key,
            len(times),
            *(
                f"{x:.4f}"
                for x in [
                    statistics.mean(times),
                    statistics.median(times),
                    times[math.ceil(0.95 * len(times)) - 1],
                    *[
                        statistics.mean(float(r[m]) for r in batch)
                        for m in ("cpu", "gets", "heads")
                    ],
                    statistics.mean(float(r["bytes"]) for r in batch) / 1e6,
                ]
            ),
        )


if __name__ == "__main__":
    report(Path(sys.argv[1]))
