"""Build a local DuckLake fixture from one official ClickBench Parquet partition."""

import contextlib
import hashlib
import json
import shutil
import urllib.request

import duckdb

from make_tpc import work

COMMIT = "6a24dbfc49a683e588ee3603e7fd02dc91509a69"
SQL = "https://raw.githubusercontent.com/ClickHouse/ClickBench/" + COMMIT + "/duckdb/"
DATA = (
    "https://datasets.clickhouse.com/hits_compatible/athena_partitioned/hits_0.parquet"
)
inputs = {
    "create.sql": (
        SQL + "create.sql",
        "8065807651b163ab7006b8e451d820e2f6ddc757a6c6bd033800fe1dbc3f81e7",
    ),
    "queries.sql": (
        SQL + "queries.sql",
        "274ffe1c4f83baad2fc177bbb6773bbdab0db779faeb2970de8cc531292a5dc6",
    ),
    "hits_0.parquet": (
        DATA,
        "fa134fe101e68324e0de851146fda69624f5cbb707d387141d1c2a88a219a16d",
    ),
}


def download():
    work.mkdir(exist_ok=True)
    for name, (url, sha) in inputs.items():
        f = work / name
        if not f.exists():
            with urllib.request.urlopen(url, timeout=180) as src, f.open("wb") as dst:
                shutil.copyfileobj(src, dst)
        with f.open("rb") as h:
            assert hashlib.file_digest(h, "sha256").hexdigest() == sha, name


def generate():
    download()
    dest = work / "clickbench"
    dest.mkdir(exist_ok=True)
    if (dest / "meta.db").exists():
        raise SystemExit("use a fresh workspace")
    with (
        contextlib.chdir(dest),
        duckdb.connect(config={"threads": 1, "memory_limit": "1350MB"}) as c,
    ):
        c.execute("LOAD ducklake;SET enable_progress_bar=false")
        c.execute("ATTACH 'ducklake:meta.db' AS lake (DATA_PATH 'files/')")
        c.execute((work / "create.sql").read_text())
        # The partition encodes times as Unix seconds, dates as epoch days and strings as bytes.
        source = dict(
            (r[0], r[1])
            for r in c.execute("DESCRIBE SELECT * FROM '../hits_0.parquet'").fetchall()
        )
        target = c.execute("DESCRIBE hits").fetchall()
        assert set(source) == set(r[0] for r in target)
        fields = []
        for name, typ, *_ in target:
            expr = '"' + name + '"'
            if typ == "DATE":
                expr = "DATE '1970-01-01' + " + expr + "::INTEGER"
            elif typ == "TIMESTAMP":
                expr = "make_timestamp(" + expr + "::BIGINT * 1000000)"
            elif source[name] == "BLOB":
                expr = "decode(" + expr + ",'replace')"
            fields.append("CAST(" + expr + " AS " + typ + ') AS "' + name + '"')
        c.execute(
            "CREATE TABLE lake.main.hits AS SELECT "
            + ",".join(fields)
            + " FROM '../hits_0.parquet'"
        )
        count = c.execute("SELECT count(*) FROM lake.main.hits").fetchone()[0]
        assert count == 1000000, count
        print("clickbench", count)
        (dest / "fixture.json").write_text(
            json.dumps(dict(inputs=inputs, counts={"hits": count}))
        )


if __name__ == "__main__":
    generate()
