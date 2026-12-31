"""Balanced local trials of the small dashboard or a pair of distinct ranked queries."""
import argparse
import contextlib
import hashlib
import itertools
import json
import os
import random
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
from fixture import digest, setup
from run import pages, queries


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def connect(mode, pair=False):
    db = duckdb.connect("control.db" if not pair else ":memory:", config={
        "threads": 1 if pair else 2, "memory_limit": "1350MB" if pair else "4GB",
        "allow_unsigned_extensions": mode in modules,
    })
    db.execute("LOAD ducklake; SET enable_progress_bar=false; SET enable_external_file_cache=true")
    if mode in modules:
        db.execute("LOAD '" + str(modules[mode]).replace("'", "''") + "'")
    db.execute("ATTACH 'ducklake:meta.db' AS lake (DATA_PATH 'files/')")
    if mode != "setup":
        db.execute("USE lake")
    if mode in modules:
        scope = "session" if pair else args.scope
        tables = "lake.main.hits" if pair else "lake.gold.fact_order_lines,lake.gold.fact_shipments"
        # The archived comparator predates the public SQL name.
        legacy = mode == "previous" and modules[mode].stem == "stacktakt_optimizer"
        name = "stacktakt_optimizer" if legacy else "ducklake_optimizer"
        db.execute(f"SET GLOBAL {name}_mode='shared'")
        db.execute(f"SET GLOBAL {name}_scope='{scope}'")
        db.execute(f"SET GLOBAL {name}_tables='{tables}'")
        if args.trace:
            db.execute(f"SET GLOBAL {name}_trace=true")
        if args.adaptive and mode == "candidate":
            db.execute("SET GLOBAL ducklake_optimizer_adaptive=true")
        if mode == "bypass":
            db.execute("SET GLOBAL ducklake_optimizer_min_rows=100000")
        with db.cursor() as probe:
            settings = probe.execute(f"""SELECT current_setting('{name}_mode'),
                current_setting('{name}_scope'), current_setting('{name}_tables')""")
            assert settings.fetchone() == ("shared", scope, tables)
            if args.adaptive:
                assert probe.execute("SELECT current_setting('ducklake_optimizer_adaptive')").fetchone() == (mode == "candidate",)
            if mode == "bypass":
                assert probe.execute("SELECT current_setting('ducklake_optimizer_min_rows')").fetchone() == (100000,)
    return db


def dashboard(db, rep):
    order = list(pages)
    random.Random(333 + rep).shuffle(order)

    def page(name):
        with db.cursor() as reader:
            reader.execute("USE lake; BEGIN")
            version = reader.execute("SELECT max(snapshot_id) FROM ducklake_snapshots('lake')").fetchone()[0]
            reader.execute("SELECT 1 FROM lake.gold.fact_order_lines LIMIT 1").fetchone()
            answers = [digest(reader, queries[i]) for i in pages[name]]
            reader.execute("COMMIT")
            return name, [version, answers]

    cpu = time.process_time_ns()
    start = time.perf_counter_ns()
    rows = dict(pool.map(page, order))
    elapsed = (time.perf_counter_ns() - start) / 1e6
    assert len({r[0] for r in rows.values()}) == 1
    return elapsed, rows, (time.process_time_ns() - cpu) / 1e6


def measure(mode, rep):
    if args.trace:
        print("MODE", mode, file=sys.stderr, flush=True)
    with connect(mode, pair) as db:
        if not pair:
            fresh, a, first_cpu = dashboard(db, rep)
            repeat, b, repeat_cpu = dashboard(db, rep)
            assert a == b
            return dict(first=fresh, repeat=repeat, first_cpu=first_cpu, repeat_cpu=repeat_cpu), a
        digests, durations = [], []
        for sql in pair_sql:
            start = time.perf_counter_ns()
            query = db.execute(sql)
            rows = query.fetchall()
            durations.append((time.perf_counter_ns() - start) / 1e6)
            fields = [(col[0], str(col[1])) for col in query.description]
            digests.append(hashlib.sha256(repr((fields, rows)).encode()).hexdigest())
        return dict(producer=durations[0], consumer=durations[1], total=sum(durations)), digests


def run():
    if not pair:
        with connect("setup") as db:
            setup(db, 60000)
    else:
        assert Path("meta.db").is_file()
    modes = ["stock", *modules]
    schedule = list(itertools.permutations(modes))
    _, reference = measure("stock", 0)
    data = dict(case=args.case, engine=duckdb.__version__, unit="ms", digests=reference,
                binaries={k: fingerprint(p) for k, p in modules.items()}, trials=[])
    if not pair:
        data.update(scope=args.scope, adaptive=args.adaptive)
    for rep in range(args.reps):
        for mode in schedule[rep % len(schedule)]:
            timing, actual = measure(mode, rep)
            assert actual == reference, (rep, mode, actual, reference)
            data["trials"].append(dict(rep=rep, mode=mode, **timing))
        print(rep, "passed", flush=True)
        output.write_text(json.dumps(data, indent=2) + "\n")
    for mode in modes:
        trials = [r for r in data["trials"] if r["mode"] == mode]
        print(mode, {k: round(statistics.median(r[k] for r in trials), 2) for k in timing})


if __name__ == "__main__":
    assert __debug__ and duckdb.__version__ == "2.0.1"
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=["dashboard", "ranked"])
    parser.add_argument("--reps", type=int, default=12)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--bypass", action="store_true",
                        help="Include the candidate with the 100K small-source cutoff")
    parser.add_argument("--trace", action="store_true", help="Log events for separate diagnostic runs")
    parser.add_argument("--adaptive", action="store_true", help="Compare candidate with eager capture on the same binary")
    parser.add_argument("--scope", choices=["session", "trusted_instance"], default="trusted_instance")
    args = parser.parse_args()
    if args.adaptive and (args.case != "dashboard" or os.getenv("PREVIOUS")):
        parser.error("--adaptive requires dashboard and no PREVIOUS")
    if args.bypass and args.case != "dashboard":
        parser.error("--bypass only applies to the small dashboard")
    if not __debug__ or args.reps < 1:
        parser.error("Enable assertions and use at least one trial")
    modules = {"candidate": Path(os.environ["BINARY"]).resolve()}
    assert fingerprint(modules["candidate"]) == os.environ["EXPECTED_SHA256"]
    if os.getenv("PREVIOUS"):
        modules["previous"] = Path(os.environ["PREVIOUS"]).resolve()
    if args.adaptive:
        modules["eager"] = modules["candidate"]
    if args.bypass:
        modules["bypass"] = modules["candidate"]
    output = args.out.resolve()
    pair = args.case == "ranked"
    work = Path(__file__).resolve().parent / "public/.scratch"
    if pair:
        assert fingerprint(work / "queries.sql") == "274ffe1c4f83baad2fc177bbb6773bbdab0db779faeb2970de8cc531292a5dc6"
        pair_sql = (work / "queries.sql").read_text().splitlines()[33:35]
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=4) as pool:
        with contextlib.chdir(work / "clickbench" if pair else tmp):
            run()
