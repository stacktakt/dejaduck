"""Check the published measurements without DuckDB, credentials or network access."""
import csv
import hashlib
import json
import re
import runpy
from pathlib import Path

if not __debug__:
    raise SystemExit("Run with Python assertions enabled")

root = Path(__file__).resolve().parent / "results" / "v0.1.0"


def read_json(path):
    return json.loads((root / path).read_text(encoding="utf-8"))


def read_csv(path):
    with (root / path).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def verify_files():
    for line in (root / "SHA256SUMS").read_text().splitlines():
        expected, name = line.split("  ", 1)
        path = (root / name).resolve()
        assert path.is_relative_to(root)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected, name


def randomized(binary):
    meta = read_json("stress/random-shared.json")
    assert meta["binary"] == binary and meta["seed"] == 104729
    rows = read_csv("stress/random-shared.csv")
    assert len(rows) == len({r["sql_sha256"] for r in rows}) == 2400
    assert {(int(r["state"]), int(r["case"])) for r in rows} == {
        (s, i) for s in range(6) for i in range(400)
    }
    for r in rows:
        assert re.fullmatch("[0-9a-f]{64}", r["stock_sha256"])
        assert r["first_sha256"] == r["repeat_sha256"] == r["stock_sha256"]
    assert meta["matches"] == 2 * len(rows) and meta["mismatches"] == 0
    return 2 * len(rows)


def concurrency(binary):
    total = 0
    for name, start, step in [("shared", 120000, 2000), ("shared-small", 60000, 200)]:
        meta = read_json(f"stress/concurrent-{name}.json")
        rows = read_csv(f"stress/concurrent-{name}.csv")
        assert meta["binary"] == binary and meta["stale_results"] == 0
        assert len(rows) == 480 and meta["typed_checks"] == 5 * len(rows)
        assert {(int(r["round"]), int(r["reader"])) for r in rows} == {
            (i, reader) for i in range(120) for reader in range(4)
        }
        for r in rows:
            n = start + step * int(r["round"])
            m, after = n // 2, (n + step) // 2
            assert int(r["rows"]) == n and float(r["overlap_ms"]) > 0
            assert int(r["new_snapshot"]) == int(r["old_snapshot"]) + 1
            assert int(r["even_pre"]) == int(r["even_during"]) == m * (m - 1)
            assert int(r["odd_during"]) == m * m
            assert int(r["all_after_pinned"]) == n * (n - 1) // 2
            assert int(r["even_fresh"]) == after * (after - 1)
        total += len(rows) * 5
    return total


def suites(binary):
    total = 0
    for suite, size in [("tpch", 22), ("tpcds", 99), ("clickbench", 43), ("bi", 16)]:
        meta = read_json(f"coverage/{suite}.json")
        assert meta["binary"] == binary and len(meta["inputs"]) == size
        entries = (root / "coverage" / (suite + ".jsonl")).read_text().splitlines()
        data = {}
        for line in entries:
            r = json.loads(line)
            assert r["rep"] == 0 and "error" not in r
            data[r["phase"], r["mode"], r["query"]] = r
        assert len(data) == len(entries) == 4 * size
        for phase in ("first", "repeat"):
            hits = 0
            for query in map(int, meta["inputs"]):
                a, b = (data[phase, mode, query] for mode in ("stock", "shared"))
                assert all(a[k] == b[k] for k in ("ordered", "bag", "rows"))
                hits += any(e.endswith("hit") for e in b["events"])
                total += 1
            print(f"{suite:12} {phase:6} {hits}/{size} queries with a hit")
    return total


def main():
    verify_files()
    builds = {r["target"]: r["stacktakt_optimizer.duckdb_extension"]
              for r in read_json("artifacts.json")}
    binary = builds["linux_amd64"]
    boundary = read_json("stress/boundaries.json")
    assert boundary["binary"] == binary and len(boundary["cases"]) == 33
    for case in boundary["cases"]:
        if case["name"] in ("volatile", "unstable"):
            assert case["changed"] and case["events"] == [[], []]
            continue
        first, repeat = case["events"]
        if case["expected"] == "none":
            assert not first and not repeat
        elif case["expected"] == "skip":
            assert not any(e.endswith("hit") for e in first + repeat)
        else:
            assert case["expected"] in repeat
        assert case["stock"] == case["first"] == case["repeat"], case["name"]
    print("33 boundary cases checked separately")
    checks = {"Randomized": randomized(binary), "Concurrent": concurrency(binary),
              "Local suites": suites(binary)}
    aws = runpy.run_path(str(root / "check.py"))
    for run, meta in aws["metadata"].items():
        if run.startswith("worker"):
            assert meta["binary"] == binary
    for group in ("original", "diagnostic"):
        checks["S3 " + group] = aws["counts"][group, "shared"]
    for group, count in checks.items():
        print(f"{group:20} {count:5} matched")
    assert sum(checks.values()) == 12708
    print("PASS 12,708 recorded comparisons across both build cohorts")


if __name__ == "__main__":
    main()
    print("Separate research prototype comparison")
    runpy.run_path(str(root.parent / "prototype/check.py"), run_name="__main__")
    print("Local ad hoc query research")
    runpy.run_path(str(root.parent / "adhoc/check.py"), run_name="__main__")
    print("Published summaries on stock DuckDB")
    runpy.run_path(str(root.parent / "published/check.py"), run_name="__main__")
