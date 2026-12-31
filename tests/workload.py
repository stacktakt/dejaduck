"""Offline test of the workload contract. Never execute the dashboard."""

import hashlib
import json
import sys
from pathlib import Path

import duckdb

root = Path(__file__).resolve().parents[1] / "benchmark"
sys.path.insert(0, str(root))
from fixture import digest


def verify():
    expected = {
        "dashboard.sql": "58fcab476853c0253a8ee934286a4e28d25862e7cfec36002ca1c9d6d96e3738",
        "pages.json": "4939efa557bbd5f4621baf28738063500b4d5ed865c039d3d9b09ccd19290fc8",
    }
    for file, sha in expected.items():
        assert hashlib.sha256((root / file).read_bytes()).hexdigest() == sha, file
    statements = duckdb.extract_statements((root / "dashboard.sql").read_text())
    ids = [
        i
        for page in json.loads((root / "pages.json").read_text()).values()
        for i in page
    ]
    assert len(ids) == 26 and len(statements) == 20 and set(ids) == set(range(20))
    assert all(s.type == duckdb.StatementType.SELECT for s in statements)

    class Result:
        def __init__(self, values, kind="BIGINT", label="value"):
            self.description = [(label, kind)]
            self.values = values

        def execute(self, _sql):
            return self

        def fetchall(self):
            return [(v,) for v in self.values]

    sql = "SELECT value FROM fixture LIMIT 5"
    a = Result([None, 2, 2])
    b = Result([2, None, 2])
    assert digest(a, sql) == digest(b, sql)
    ordered = sql.replace(" LIMIT", " ORDER BY value LIMIT")
    assert digest(a, ordered) != digest(b, ordered)
    for changed in [
        Result([2, None]),
        Result([0, 2, 2]),
        Result([None, 2, 2], "INTEGER"),
        Result([None, 2, 2], label="other"),
    ]:
        assert digest(a, sql) != digest(changed, sql)
    try:
        digest(Result(range(5)), sql)
    except RuntimeError:
        pass
    else:
        raise AssertionError("truncation was accepted")
    print(
        "PASS unchanged SQL and page order, duplicate, null, type, alias, sort and limit checks"
    )


if __name__ == "__main__":
    verify()
