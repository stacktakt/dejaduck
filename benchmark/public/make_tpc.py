"""Generate small local DuckDB data, then copy unmodified tables into DuckLake."""

import contextlib
import json
import sys
import time
from pathlib import Path

import duckdb

assert duckdb.__version__ == "2.0.1"
root = Path(__file__).resolve().parent
work = root / ".scratch"


def generate(suite, sf):
    dest = work / suite
    dest.mkdir(parents=True, exist_ok=True)
    if (dest / "meta.db").exists():
        raise SystemExit("use a fresh workspace")
    with (
        contextlib.chdir(dest),
        duckdb.connect(
            "generator.db", config={"threads": 1, "memory_limit": "1200MB"}
        ) as c,
    ):
        for e in ("ducklake", suite):
            c.execute("LOAD " + e)
        c.execute("SET enable_progress_bar=false")
        c.execute("ATTACH 'ducklake:meta.db' AS lake (DATA_PATH 'files/')")
        gen = {"tpch": "dbgen", "tpcds": "dsdgen"}[suite]
        start = time.monotonic()
        c.execute(f"CALL {gen}(sf={sf})")
        tabs = [t[0] for t in c.execute("SHOW TABLES").fetchall()]
        print(suite, len(tabs), "generated", time.monotonic() - start)
        counts = {}
        for table in tabs:
            c.execute(f"CREATE TABLE lake.main.{table} AS SELECT * FROM {table}")
            counts[table] = c.execute(
                f"SELECT count(*) FROM lake.main.{table}"
            ).fetchone()[0]
        print("data", counts)
        (dest / "fixture.json").write_text(
            json.dumps(dict(generator=gen, scale=sf, counts=counts))
        )


if __name__ == "__main__":
    generate(sys.argv[1], float(sys.argv[2]))
