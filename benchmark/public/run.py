"""External-workload coverage study on local, single-threaded DuckLake instances."""

import contextlib
import hashlib
import json
import os
import platform
import sys
import tempfile
import time
from pathlib import Path

import duckdb

from make_tpc import root, work

if not __debug__:
    raise RuntimeError("Enable Python assertions")
binary = Path(os.environ["BINARY"]).resolve()
def sha(b):
    return hashlib.sha256(b).hexdigest()


fingerprint = sha(binary.read_bytes())
assert fingerprint == os.environ["EXPECTED_SHA256"]
assert duckdb.__version__ == "2.0.1"
previous = Path(os.environ["PREVIOUS"]).resolve() if os.getenv("PREVIOUS") else None
if previous:
    assert sha(previous.read_bytes()) == os.environ.get(
        "PREVIOUS_SHA256", "073aa8b6d564a6a1889d738b4a5cab424b5f57d48ea3fe621f1790269a90568e"
    )
delayed = os.environ.get("DELAYED","1")=="1"
raw = root / ("delayed" if delayed else "raw")
raw.mkdir(exist_ok=True)


def inputs(suite):
    if suite in ("tpch", "tpcds"):
        with duckdb.connect(config={"threads": 1}) as c:
            c.execute("LOAD " + suite)
            rows = c.execute(
                "select query_nr,query from " + suite + "_queries() order by 1"
            ).fetchall()
            assert len(rows) == dict(tpch=22, tpcds=99)[suite]
            return rows, c.execute(
                "select extension_version from duckdb_extensions() where extension_name=?",
                [suite],
            ).fetchone()[0]
    if suite == "clickbench":
        lines = (work / "queries.sql").read_text().splitlines()
        assert len(lines) == 43 and all(
            line.startswith("SELECT ") and line.endswith(";") for line in lines
        )
        return list(enumerate(lines, 1)), None
    assert suite == "bi"
    return list(enumerate((root / "bi.sql").read_text().strip().splitlines(), 1)), None


def timed(db, sql, log, trace_prefix):
    log.seek(0)
    log.truncate()
    started = time.perf_counter_ns()
    out = {}
    try:
        q = db.execute(sql)
        rows = q.fetchall()
        delta = time.perf_counter_ns() - started
        fields = [(x[0], str(x[1])) for x in q.description]
        out = dict(
            ns=delta,
            rows=len(rows),
            ordered=sha(repr((fields, rows)).encode()),
            bag=sha(repr((fields, sorted(rows, key=repr))).encode()),
        )
    except duckdb.Error as e:
        out = {"ns": time.perf_counter_ns() - started, "error": type(e).__name__}
    log.seek(0)
    out["events"] = [
        s.split()[1]
        for s in log.read().decode(errors="replace").splitlines()
        if s.startswith(trace_prefix)
    ]
    return out


def benchmark(suite):
    location = work / suite
    fixture = json.loads((location / "fixture.json").read_text())
    queries, gen = inputs(suite)
    query_hashes = {str(n): sha(s.encode()) for n, s in queries}
    schema = "main" if suite != "bi" else "mart"
    tables = ",".join("lake." + schema + "." + x for x in fixture["counts"])
    assert len(tables) <= 1024
    meta = {
        "suite": suite,
        "generator_version": gen,
        "inputs": query_hashes,
        "duckdb": duckdb.__version__,
        "binary": fingerprint, "previous":sha(previous.read_bytes()) if previous else None,
        "fixture": fixture,
        "threads": 1,
        "memory_limit": "1350MB",
        "python": platform.python_version(),
        "arch": platform.machine(),
        "scope": "session",
        "min_rows": {"previous": int(os.getenv("PREVIOUS_MIN_ROWS", "100000")), "shared": 10000},
    }
    with (raw / (suite + ".jsonl")).open("w") as dst:
        for rep in range(int(os.getenv("REPS","3"))):
            modes=["stock","previous","shared"] if previous else ["stock","shared"]
            offset = rep % len(modes)
            for mode in modes[offset:]+modes[:offset]:
                config = {
                    "threads": 1,
                    "memory_limit": "1350MB",
                    "allow_unsigned_extensions": mode != "stock",
                }
                with contextlib.chdir(location), duckdb.connect(config=config) as c:
                    c.execute("SET enable_progress_bar=false;LOAD ducklake")
                    module = previous if mode == "previous" else binary
                    name = "dejaduck"
                    if mode == "previous" and module.stem in ("stacktakt_optimizer", "ducklake_optimizer"):
                        name = module.stem
                    trace_prefix = "STACKTAKT " if name == "stacktakt_optimizer" else name.upper() + " "
                    if mode != "stock":
                        c.execute("LOAD '" + str(module).replace("'", "''") + "'")
                    assert c.execute(
                        "SELECT loaded FROM duckdb_extensions() WHERE extension_name='ducklake'"
                    ).fetchone() == (True,)
                    assert bool(
                        c.execute(
                            f"SELECT 1 FROM duckdb_extensions() WHERE extension_name='{name}' AND loaded"
                        ).fetchone()
                    ) == (mode != "stock")
                    c.execute(
                        "ATTACH 'ducklake:meta.db' AS lake (DATA_PATH 'files/');USE lake"
                    )
                    assert c.execute(
                        "SELECT current_database(),current_schema()"
                    ).fetchone() == ("lake", "main")
                    if mode != "stock":
                        c.execute(
                            f"SET {name}_scope='session'; SET {name}_mode='shared'; SET {name}_trace=true"
                        )
                        c.execute(f"SET {name}_tables='" + tables + "'")
                        assert (
                            c.execute(
                                f"SELECT current_setting('{name}_min_rows')"
                            ).fetchone()[0]
                            == meta["min_rows"][mode]
                        )
                    info = {
                        "snapshot": c.execute(
                            "select * from ducklake_current_snapshot('lake')"
                        ).fetchone()[0],
                        "ducklake": c.execute(
                            "select extension_version from duckdb_extensions() where extension_name='ducklake'"
                        ).fetchone()[0],
                    }
                    if rep == 0 and mode == "stock":
                        meta.update(info)
                        (raw / (suite + ".json")).write_text(
                            json.dumps(meta, indent=2) + "\n"
                        )
                    else:
                        assert all(meta[k] == v for k, v in info.items())
                    started = time.monotonic()
                    print("start", suite, rep, mode, flush=True)
                    with tempfile.TemporaryFile() as log:
                        old = os.dup(2)
                        os.dup2(log.fileno(), 2)
                        try:
                            phases=("first","repeat")
                            schedule=([(i,q,ph) for ph in phases for i,q in queries] if delayed else
                                      [(i,q,ph) for i,q in queries for ph in phases])
                            for i,sql,phase in schedule:
                                ans = timed(c, sql, log, trace_prefix)
                                row = dict(
                                        query=i, rep=rep, mode=mode, phase=phase, **ans
                                    )
                                print(
                                        json.dumps(row, separators=(",", ":")),
                                        file=dst,
                                        flush=True,
                                    )
                        finally:
                            os.dup2(old, 2)
                            os.close(old)
                    print(
                        "end",
                        suite,
                        rep,
                        mode,
                        round(time.monotonic() - started, 2),
                        flush=True,
                    )


if __name__ == "__main__":
    for suite in sys.argv[1:]:
        benchmark(suite)
