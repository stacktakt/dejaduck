"""Paired summary benchmark. Local smoke by default. See results/published for S3."""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import duckdb

from fixture import digest, setup
from run import ENGINE, binary, here, native, net, pages, queries
from summary_example import DEFINITIONS, TABLES, publish

REMOTE = "APPROVED_BUCKET" in os.environ
OFFSET = 0
PREFIX = "files/"
if REMOTE:
    bucket = os.environ["APPROVED_BUCKET"]
    OFFSET = int(os.environ["OFFSET"])
    build = uuid.UUID(os.environ["CODEBUILD_BUILD_ID"].split(":")[-1])
    if (os.environ["AWS_REGION"] != "us-west-2" or bucket != os.environ["FIXTURES"]
            or not re.fullmatch("[a-z0-9-]{3,63}", bucket) or OFFSET not in range(4)):
        raise ValueError("Check worker, region and bucket")
    PREFIX = f"s3://{bucket}/runs/{build}/data/"
LINES, REPS = (100_000_000, 5) if REMOTE else (1_000_000, 1)


def elapsed(start):
    return (time.perf_counter_ns() - start) / 1e6


@contextlib.contextmanager
def instance(generation=None, writer=False):
    config = {"threads": 2, "memory_limit": "4GB",
              "allow_unsigned_extensions": generation is not None or not REMOTE}
    with duckdb.connect(config=config) as c:
        c.execute("LOAD ducklake")
        if REMOTE:
            c.execute("LOAD httpfs; LOAD aws")
            c.execute(f"""CREATE TEMPORARY SECRET bench (TYPE s3, PROVIDER credential_chain,
                       REGION 'us-west-2', SCOPE '{PREFIX}')""")
        c.execute("SET enable_external_file_cache=true")
        if generation is not None:
            if not re.fullmatch(r"[0-9]+_[a-f0-9]{32}", generation):
                raise ValueError("Invalid generation")
            c.execute("LOAD '" + str(binary).replace("'", "''") + "'")
            c.execute("SET GLOBAL dejaduck_mode='shared'")
            c.execute("SET GLOBAL dejaduck_scope='trusted_instance'")
            c.execute(f"SET GLOBAL dejaduck_tables='{TABLES}'")
            c.execute(f"SET GLOBAL dejaduck_generation='{generation}'")
        c.execute(f"ATTACH 'ducklake:meta.db' AS lake (DATA_PATH '{PREFIX}', DATA_INLINING_ROW_LIMIT 0)")
        c.execute("CALL enable_logging('HTTP')")
        if not writer:
            c.execute("SET GLOBAL lock_configuration=true")
        if generation is not None:
            with c.cursor() as probe:
                settings = probe.execute("""
                    SELECT current_setting('lock_configuration'), current_setting('dejaduck_mode'),
                           current_setting('dejaduck_scope'), current_setting('dejaduck_tables'),
                           current_setting('dejaduck_generation')
                """).fetchone()
                if settings != (True, "shared", "trusted_instance", TABLES, generation):
                    raise RuntimeError("Unexpected reader configuration")
        yield c


def measure(c, pool, rep, phase):
    order = list(pages)
    random.Random(333 + rep).shuffle(order)

    def page(name):
        with c.cursor() as r:
            r.execute("USE lake")
            r.execute("BEGIN")
            version = r.execute("FROM ducklake_current_snapshot('lake')").fetchone()[0]
            r.execute("SELECT 1 FROM lake.gold.fact_order_lines LIMIT 1").fetchone()
            answers, times = [], {}
            for i in pages[name]:
                t = time.perf_counter_ns()
                answer = digest(r, queries[i])
                ms = elapsed(t)
                answers.append((i, answer))
                if name == "delivery-performance" and i in (11, 12):
                    times["on_time_ms" if i == 11 else "late_ms"] = ms
            r.execute("COMMIT")
            return version, name, answers, times

    c.execute("CALL truncate_duckdb_logs()")
    cpu = time.process_time_ns()
    t = time.perf_counter_ns()
    rows = list(pool.map(page, order))
    wall = elapsed(t)
    cpu_ms = (time.process_time_ns() - cpu) / 1e6
    if len({v for v, _, _, _ in rows}) != 1:
        raise ValueError("Multiple reader snapshots")
    results = sorted((p, answers) for _, p, answers, _ in rows)
    key = hashlib.sha256(json.dumps(results).encode()).hexdigest()
    times = {k: v for _, _, _, ts in rows for k, v in ts.items()}
    io = net(c)
    if REMOTE and (io["missing"] or (phase == "first" and not io["bytes"])):
        raise ValueError("Missing HTTP telemetry")
    return dict(phase=phase, wall_ms=wall, cpu_ms=cpu_ms, snapshot=rows[0][0],
                digest=key, tiles=sum(len(x) for _, x in results), **times, **io)


def compare():
    with instance(writer=True) as c:
        info = c.execute("PRAGMA version").fetchone()
        lake = c.execute("""SELECT extension_version FROM duckdb_extensions()
                            WHERE extension_name='ducklake'""").fetchone()[0]
        start = time.perf_counter_ns()
        setup(c, LINES)
        ingest = dict(ms=elapsed(start), **net(c))
    with instance(writer=True) as c:
        start = time.perf_counter_ns()
        generation = publish(c, "lake", DEFINITIONS)
        prep = dict(ms=elapsed(start), **net(c))
        count, size = c.execute("""SELECT count(*), sum(file_size_bytes)
            FROM ducklake_table_info('lake') WHERE starts_with(table_name, ?)""",
            ["__dejaduck_v1_" + generation + "_"]).fetchone()
        if count != 5 or not size:
            raise ValueError("Expected five summary tables")
    with instance(generation) as c:
        c.execute("USE lake")
        for i, sql in enumerate(queries):
            if "__dejaduck_v1_" not in c.execute("EXPLAIN " + sql).fetchone()[1]:
                raise ValueError(f"Query {i} missed summaries")
        probe_io = net(c)
    print(f"Worker {OFFSET} prepared and verified", flush=True)
    samples = []
    reference = None
    requests = sum(x["responses"] for x in (ingest, prep, probe_io))
    for i in range(REPS):
        rep = OFFSET * REPS + i
        modes = ["stock", "dejaduck"]
        if rep % 2:
            modes.reverse()
        for mode in modes:
            if requests > 100_000:
                raise RuntimeError("Request budget exhausted")
            command = [sys.executable, str(Path(__file__).resolve()), mode, generation, str(rep)]
            phases = json.loads(subprocess.check_output(command, text=True))
            for row in phases:
                requests += row["responses"]
                result = row["snapshot"], row["digest"]
                if reference is None:
                    reference = result
                if reference != result or row["tiles"] != 26 or row["snapshot"] != int(generation.split("_")[0]):
                    raise ValueError("Snapshot or typed results differ")
                samples.append(dict(rep=rep, mode=mode, **row))
            print(rep, mode, [round(x["wall_ms"]) for x in phases], flush=True)
    files = [here / p for p in ("fixture.py", "dashboard.sql", "pages.json", "run.py",
                                "summary_example.py", "published_s3.py")]
    files += list((here.parent / "src").rglob("*.hpp")) + [here.parent / "src/dejaduck.cpp"]
    files += [here.parent / "tools" / p for p in ("build.py", "publish.py")]
    hashes = {str(p.relative_to(here.parent)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(files)}
    return dict(worker=OFFSET, lines=LINES, shipments=LINES // 4, storage="s3" if REMOTE else "local",
                engine=info[0], source_id=info[1], ducklake=lake, platform=native(),
                module_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(), files=hashes,
                summary_tables=count, summary_bytes=size, explained=len(queries),
                ingest=ingest, prep=prep, probe=probe_io, samples=samples)


if __name__ == "__main__":
    if "v" + duckdb.__version__ != ENGINE or not __debug__:
        raise RuntimeError("Need the pinned DuckDB version and assertions")
    if len(sys.argv) == 1:
        with tempfile.TemporaryDirectory() as td, contextlib.chdir(td):
            result = compare()
        Path("result.json").write_text(json.dumps(result, indent=2) + "\n")
    else:
        _, mode, generation, rep = sys.argv
        with instance(generation if mode == "dejaduck" else None) as c:
            with ThreadPoolExecutor(max_workers=4) as pool:
                print(json.dumps([measure(c, pool, int(rep), p) for p in ("first", "refresh")]))
