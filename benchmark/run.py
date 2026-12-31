"""Replay one synthetic scale. No AWS calls unless --s3 and --region are supplied."""

import argparse
import contextlib
import hashlib
import json
import random
import re
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
from fixture import digest, setup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from build import ENGINE, NAME, native

here = Path(__file__).resolve().parent
native_modes = ("grouped", "exact", "hybrid", "shared")
binary = here.parent / "build" / native() / (NAME + ".duckdb_extension")
queries = [
    s.strip() for s in (here / "dashboard.sql").read_text().split(";") if s.strip()
]
pages = json.loads((here / "pages.json").read_text())
if len(queries) != 20 or sum(map(len, pages.values())) != 26:
    raise ValueError("workload changed")


def net(c):
    rows = c.execute("""select request.type,response.status,
        try_cast(coalesce(response.headers['Content-Length'],response.headers['content-length']) AS BIGINT) from duckdb_logs_parsed('HTTP')""").fetchall()
    res = [n for k, s, n in rows if k == "GET" and s and s.endswith(("_200", "_206"))]
    return {
        "gets": len(res),
        "heads": sum(k == "HEAD" for k, _, _ in rows),
        "bytes": sum(n or 0 for n in res),
        "missing": sum(n is None for n in res),
        "responses": len(rows),
    }


@contextlib.contextmanager
def connect(a, mode, prefix):
    with duckdb.connect(
        "control.db",
        config={
            "threads": 2,
            "memory_limit": "4GB",
            "allow_unsigned_extensions": mode in native_modes,
        },
    ) as c:
        c.execute("LOAD ducklake")
        if a.s3:
            c.execute("LOAD httpfs; LOAD aws")
            c.execute(
                f"CREATE TEMPORARY SECRET bench_key (TYPE s3, PROVIDER credential_chain, REGION '{a.region}', SCOPE '{prefix}')"
            )
        c.execute(f"SET enable_external_file_cache={not a.no_file_cache}")
        if mode in native_modes:
            module = str(binary).replace("'", "''")
            c.execute(f"LOAD '{module}'")
        c.execute(f"ATTACH 'ducklake:meta.db' AS lake (DATA_PATH '{prefix}')")
        if mode != "setup":
            c.execute("USE lake; CALL enable_logging('HTTP')")
        yield c


def run(c, pool, mode, rep, workers):
    order = list(pages)
    random.Random(333 + rep).shuffle(order)

    def page(p):
        with c.cursor() as r:
            r.execute("USE lake")
            if mode in native_modes:
                r.execute(f"SET stacktakt_optimizer_mode='{mode}'")
                r.execute(
                    "SET stacktakt_optimizer_tables='lake.gold.fact_order_lines,lake.gold.fact_shipments'"
                )
                r.execute("SET stacktakt_optimizer_scope='trusted_instance'")
            r.execute("BEGIN")
            v = r.execute(
                "select max(snapshot_id) from ducklake_snapshots('lake')"
            ).fetchone()[0]
            r.execute("select 1 from lake.gold.fact_order_lines limit 1").fetchone()
            answers = [digest(r, queries[i]) for i in pages[p]]
            r.execute("commit")
            return v, p, answers

    c.execute("CALL truncate_duckdb_logs()")
    t0 = time.perf_counter()
    cpu = time.process_time()
    rows = list(pool.map(page, order))
    wall = time.perf_counter() - t0
    cpu = time.process_time() - cpu
    if len({v for v, _, _ in rows}) != 1:
        raise ValueError("snapshot mismatch")
    return dict(
        mode=mode,
        rep=rep,
        workers=workers,
        wall=wall,
        cpu=cpu,
        version=rows[0][0],
        digests={p: x for _, p, x in rows},
        **net(c),
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "--lines", type=int, choices=[60000, 10000000, 100000000, 250000000], default=60000
    )
    p.add_argument("--reps", type=int, default=4)
    p.add_argument("--s3")
    p.add_argument("--region")
    p.add_argument("--shared-only", action="store_true", help="Compare stock and shared on four readers")
    p.add_argument("--no-file-cache", action="store_true")
    p.add_argument("--hourly-usd", type=float)
    p.add_argument("--get-per-1000-usd", type=float)
    a = p.parse_args()
    if "v" + duckdb.__version__ != ENGINE or a.reps < 1:
        p.error("check DuckDB version and repetitions")
    if (a.s3 is not None or a.region is not None) and (
        not re.fullmatch("s3://[a-z0-9.-]+/[a-zA-Z0-9/_-]+/", a.s3 or "")
        or not re.fullmatch("[a-z0-9-]+", a.region or "")
    ):
        p.error("use --s3 s3://bucket/prefix/ --region REGION")
    prefix = a.s3 + uuid.uuid4().hex + "/" if a.s3 else "files/"
    if not __debug__:
        p.error("Run with assertions enabled")
    if a.s3:
        print(
            "Remove synthetic objects after review:",
            prefix,
            file=sys.stderr,
            flush=True,
        )
    modules = dict.fromkeys(native_modes, binary)
    if a.shared_only:
        modules = {"shared": binary}
    hashes = {k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in modules.items()}
    with tempfile.TemporaryDirectory() as td, contextlib.chdir(td):
        with connect(a, "setup", prefix) as c:
            setup(c, a.lines)
            lake = c.execute(
                "SELECT extension_version FROM duckdb_extensions() WHERE extension_name='ducklake'"
            ).fetchone()[0]
        reference = None
        for workers in ((4,) if a.shared_only else (1, 4)):
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for rep in range(a.reps):
                    modes = ["stock", *modules]
                    offset = rep % len(modes)
                    modes = modes[offset:] + modes[:offset]
                    for m in modes:
                        with connect(a, m, prefix) as c:
                            for cache in ("fresh", "repeat"):
                                row = run(c, pool, m, rep, workers)
                                if reference is None:
                                    reference = (row["version"], row["digests"])
                                if reference != (row["version"], row["digests"]):
                                    raise ValueError(f"parity failed {m} {rep} {cache}")
                                if a.s3 and (
                                    row["missing"]
                                    or (cache == "fresh" and not row["bytes"])
                                ):
                                    raise ValueError("incomplete HTTP metrics")
                                row.update(
                                    lines=a.lines,
                                    engine=ENGINE,
                                    ducklake=lake,
                                    platform=native(),
                                    sha256=hashes.get(m),
                                    storage="s3" if a.s3 else "local",
                                    region=a.region,
                                    file_cache=not a.no_file_cache,
                                    cache=cache,
                                )
                                if a.hourly_usd is not None:
                                    row.update(
                                        hourly_usd=a.hourly_usd,
                                        compute_usd=row["wall"] * a.hourly_usd / 3600,
                                    )
                                if a.get_per_1000_usd is not None:
                                    row.update(
                                        get_per_1000_usd=a.get_per_1000_usd,
                                        requests_usd=(row["gets"] + row["heads"])
                                        * a.get_per_1000_usd
                                        / 1000,
                                    )
                                print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
