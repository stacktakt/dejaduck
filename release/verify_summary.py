"""Check that a fresh stock client can use a signed published summary."""
from pathlib import Path
import subprocess
import os
import sys
import tempfile
import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from publish import publish
from build import ENGINE, VERSION, native

fingerprint, dist = sys.argv[1:]
url = "https://raw.githubusercontent.com/stacktakt/dejaduck/" + dist
lake = Path.home() / ".duckdb/extensions" / ENGINE / native() / "ducklake.duckdb_extension"
with tempfile.TemporaryDirectory() as home:
    def cli(sql):
        p = subprocess.run(
            ["duckdb", "-no-init", "-no-agent", "-bail", "-csv"],
            cwd=home, env=dict(os.environ, HOME=home, PYTHONPATH=os.pathsep.join(sys.path)),
            input="SET allow_extension_repositories='allowed';\n" + sql,
            text=True, capture_output=True, timeout=180,
        )
        if p.returncode:
            sys.exit(p.stderr)
        return p.stdout

    if fingerprint not in cli(f"CREATE EXTENSION REPOSITORY dejaduck_v020 WITH PREFIX '{url}';"):
        sys.exit("Unexpected signing key")
    root = Path(home).resolve().as_posix().replace("'", "''")
    attach = f"ATTACH 'ducklake:{root}/meta.db' AS lake (DATA_PATH '{root}/data/', DATA_INLINING_ROW_LIMIT 0)"
    with duckdb.connect() as c:
        c.execute(f"LOAD '{lake}'")
        c.execute(attach)
        c.execute("CREATE SCHEMA lake.gold")
        c.execute("""CREATE TABLE lake.gold.fact_shipments AS
            SELECT i AS shipment_id, i%7 AS region, i%4 <> 0 AS on_time FROM range(200000) t(i)""")
        gen = publish(c, "lake", {("gold", "fact_shipments"): [(["region", "on_time"], [], ["shipment_id"])]})
    query = "SELECT COUNT(shipment_id) AS shipment_count FROM gold.fact_shipments WHERE on_time = FALSE LIMIT 500"
    out = cli(f"""
        LOAD '{lake}';
        INSTALL dejaduck FROM dejaduck_v020;
        LOAD dejaduck FROM dejaduck_v020;
        SELECT extension_version, current_setting('allow_unsigned_extensions') AS unsigned_mode,
               current_setting('dejaduck_scope') AS scope, current_setting('dejaduck_generation')='' AS disabled
        FROM duckdb_extensions() WHERE extension_name='dejaduck';
        {attach};
        SET GLOBAL dejaduck_scope='session';
        SET GLOBAL dejaduck_mode='shared';
        SET GLOBAL dejaduck_tables='lake.gold.fact_shipments';
        SET GLOBAL dejaduck_generation='{gen}';
        SET GLOBAL lock_configuration=true;
        USE lake;
        EXPLAIN {query};
        {query};
    """)
    if f"v{VERSION},false,off,true" not in out or "__dejaduck_v1_" not in out or "shipment_count\n50000" not in out:
        sys.exit(out)
    print("Verified signed summary, default-off settings and 50,000 late shipments on", native())
