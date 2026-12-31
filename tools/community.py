"""Render the DuckDB Community Extensions descriptor for a reviewed public commit."""

import re
import sys
from pathlib import Path

from build import NAME, VERSION

if len(sys.argv) != 2 or not re.fullmatch("[0-9a-f]{40}", sys.argv[1]):
    sys.exit("Supply the full public release commit SHA")
demo = Path("demo.sql").read_text()
print(f"""extension:
  name: {NAME}
  description: Reuse small grouped aggregates between DuckLake queries on one DuckDB instance
  version: {VERSION}
  language: C++
  build: cmake
  license: MIT
  maintainers:
    - nicholasnunes-management

repo:
  github: stacktakt/stacktakt-optimizer
  ref: {sys.argv[1]}

docs:
  hello_world: |
    LOAD ducklake;""")
for line in demo.splitlines():
    print("    " + line if line else "")
