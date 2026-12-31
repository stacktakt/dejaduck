"""Test plumbing for a disposable, local DuckLake database."""

import contextlib
import hashlib
import json
import os
import tempfile
from pathlib import Path

import duckdb

if not __debug__:
    raise RuntimeError("Python assertions must be enabled")
if duckdb.__version__ != "2.0.1":
    raise RuntimeError("Use stock DuckDB 2.0.1")
ROOT = Path(__file__).resolve().parent
OUT = Path(os.environ.get("RESULT_DIR", ROOT / "results")).resolve()
OUT.mkdir(exist_ok=True, parents=True)
BINARY = Path(
    os.environ.get(
        "BINARY",
        ROOT.parent.parent
        / "build/linux_amd64/ducklake_optimizer.duckdb_extension",
    )
).resolve()
SHA = hashlib.sha256(BINARY.read_bytes()).hexdigest()
if SHA != os.environ.get("EXPECTED_SHA256"):
    raise RuntimeError("Check the test candidate and explicitly set EXPECTED_SHA256")


@contextlib.contextmanager
def lake(module=True, threads=1, memory="384MB"):
    with (
        tempfile.TemporaryDirectory(dir=ROOT) as tmp,
        duckdb.connect(
            config={
                "threads": threads,
                "memory_limit": memory,
                "allow_unsigned_extensions": module,
            }
        ) as c,
    ):
        c.execute("SET autoinstall_known_extensions=false")
        c.execute("LOAD ducklake")
        if module:
            c.execute("LOAD '" + str(BINARY).replace("'", "''") + "'")
        else:
            assert not c.execute(
                "SELECT * FROM duckdb_extensions() WHERE loaded AND extension_name='ducklake_optimizer'"
            ).fetchall()
        tmp = tmp.replace("'", "''")
        c.execute(
            f"ATTACH 'ducklake:{tmp}/meta.db' AS lake (DATA_PATH '{tmp}/files/'); USE lake; CREATE SCHEMA sales"
        )
        yield c


def enable(c, mode="hybrid", scope="session", tables="lake.sales.events", trace=True):
    c.execute("USE lake")
    c.execute(f"SET ducklake_optimizer_scope='{scope}'")
    c.execute(f"SET ducklake_optimizer_mode='{mode}'")
    c.execute(f"SET ducklake_optimizer_tables='{tables}'")
    c.execute("SET ducklake_optimizer_min_rows=0")
    c.execute(f"SET ducklake_optimizer_trace={trace}")


def query(c, sql):
    q = c.execute(sql)
    rows = q.fetchall()
    if "ORDER BY" not in sql.upper():
        rows.sort(key=repr)
    return ([(d[0], str(d[1])) for d in q.description], rows)


def digest(answer):
    return hashlib.sha256(repr(answer).encode()).hexdigest()


@contextlib.contextmanager
def recording():
    """Single caller only. Threads sharing one capture should aggregate events."""
    with tempfile.TemporaryFile(dir=ROOT, mode="w+b") as tmp:
        saved = os.dup(2)
        try:
            os.dup2(tmp.fileno(), 2)
            yield tmp
        finally:
            os.dup2(saved, 2)
            os.close(saved)


def events(tmp):
    tmp.flush()
    tmp.seek(0)
    logs = tmp.read().decode().splitlines()
    tmp.seek(0)
    tmp.truncate()
    return [line.split()[1] for line in logs if line.startswith("DUCKLAKE_OPTIMIZER ")]


def rss():
    return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf(
        "SC_PAGE_SIZE"
    )


def report(label, data):
    result = dict(binary=SHA, engine=duckdb.__version__, **data)
    (OUT / (label + ".json")).write_text(json.dumps(result, indent=2) + "\n")
    print(label, json.dumps(result)[:600], flush=True)
