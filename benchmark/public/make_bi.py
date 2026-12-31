"""Deterministic BI-shaped local fixture. No production inputs."""

import contextlib
import json

import duckdb

from make_tpc import work

dest = work / "bi"
dest.mkdir(parents=True, exist_ok=True)
if (dest / "meta.db").exists():
    raise SystemExit("use a fresh workspace")
with (
    contextlib.chdir(dest),
    duckdb.connect(config={"threads": 1, "memory_limit": "600MB"}) as c,
):
    c.execute("LOAD ducklake; SET enable_progress_bar=false")
    c.execute("ATTACH 'ducklake:meta.db' AS lake (DATA_PATH 'files/'); USE lake")
    c.execute("CREATE SCHEMA mart")
    c.execute("""CREATE TABLE mart.sales AS
       SELECT i::BIGINT AS line_id, (hash(i+437)%10000)::INTEGER AS buyer_id,
              DATE '2025-01-01'+(hash(i+421)%365)::INT AS sold_on,
              'area-' || (hash(i+12)%8) AS region,
              'sku-' || (hash(i+53)%200) AS sku,
              (hash(i+80)%12)::INTEGER AS segment_id,
              CASE WHEN i%113=0 THEN NULL ELSE (hash(i+7)%97500)::BIGINT-3000 END AS net_cents,
              CASE WHEN i%11=0 THEN NULL ELSE (hash(i+14)%10)<8 END AS delivered
       FROM range(1000000) r(i)""")
    c.execute(
        """CREATE TABLE mart.segments AS SELECT i::INTEGER AS segment_id, 'segment-'||i AS label FROM range(12) r(i)"""
    )
    counts = {
        k: c.execute("SELECT count(*) FROM mart." + k).fetchone()[0]
        for k in ["sales", "segments"]
    }
    print(counts)
    (dest / "fixture.json").write_text(
        json.dumps(dict(generator="make_bi.py", counts=counts))
    )
