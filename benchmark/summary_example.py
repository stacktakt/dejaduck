"""Local, synthetic end-to-end check for the stock DuckDB summary path."""

import argparse
import contextlib
import json
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb

from run import ENGINE, binary, queries, run, setup
from publish import publish

DEFINITIONS = {
    ("gold", "fact_order_lines"): [
        (["category", "product"], ["revenue_cents", "units"], ["line_id"]),
        (["segment", "channel", "region"], ["revenue_cents"], []),
        (["order_date"], ["revenue_cents"], []),
    ],
    ("gold", "fact_shipments"): [
        (["region", "on_time"], [], ["shipment_id"]),
        (["order_date", "on_time"], [], ["shipment_id"]),
    ],
}
TABLES = "lake.gold.fact_order_lines,lake.gold.fact_shipments"


@contextlib.contextmanager
def instance(generation=None):
    # Use only the locally built development modules in a temporary test lake.
    options = {"threads": 2, "memory_limit": "4GB", "allow_unsigned_extensions": True}
    with duckdb.connect("control.db", config=options) as c:
        c.execute("LOAD ducklake")
        c.execute("ATTACH 'ducklake:meta.db' AS lake (DATA_PATH 'files/', DATA_INLINING_ROW_LIMIT 0)")
        if generation is not None:
            c.execute("LOAD '" + str(binary).replace("'", "''") + "'")
            c.execute("SET GLOBAL dejaduck_mode='shared'")
            c.execute("SET GLOBAL dejaduck_scope='trusted_instance'")
            c.execute(f"SET GLOBAL dejaduck_tables='{TABLES}'")
            c.execute(f"SET GLOBAL dejaduck_generation='{generation}'")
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


def compare(lines, reps):
    with tempfile.TemporaryDirectory() as td, contextlib.chdir(td):
        with instance() as writer:
            setup(writer, lines)
            start = time.perf_counter()
            generation = publish(writer, "lake", DEFINITIONS)
            elapsed = time.perf_counter() - start
            files = list(Path("files").glob("**/__dejaduck_v1_*/*.parquet"))
            print(json.dumps(dict(lines=lines, build_ms=elapsed * 1000,
                                  parquet_bytes=sum(f.stat().st_size for f in files))))
        with instance(generation) as probe:
            probe.execute("USE lake")
            for q in queries:
                if "__dejaduck_v1_" not in probe.execute("EXPLAIN " + q).fetchone()[1]:
                    raise ValueError(f"Summary did not cover {q}")
        expected = None
        # These names use the locked host settings above. Each reader still
        # submits dashboard.sql verbatim and compares the complete typed rows.
        modes = [("stock", None), ("memory", ""), ("published", generation)]
        for i in range(reps):
            offset = i % len(modes)
            for name, token in modes[offset:] + modes[:offset]:
                with instance(token) as c, ThreadPoolExecutor(max_workers=4) as pool:
                    for phase in ("first", "refresh"):
                        row = run(c, pool, name, i, 4)
                        result = row["version"], row["digests"]
                        if expected is None:
                            expected = result
                        if result != expected:
                            raise ValueError(f"Snapshot or result mismatch for {name}, {phase}")
                        print(json.dumps(dict(mode=name, rep=i, phase=phase, ms=row["wall"] * 1000)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lines", type=int, default=1_000_000)
    parser.add_argument("--reps", type=int, default=1)
    args = parser.parse_args()
    if "v" + duckdb.__version__ != ENGINE or args.lines < 1_000_000 or args.reps < 1:
        parser.error("Use the pinned engine, at least 1M lines and at least one repetition")
    compare(args.lines, args.reps)
