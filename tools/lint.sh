#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
target=$(PYTHONPATH=tools python3 -c "from build import native; print(native())")
inc="build/$target/duckdb-2.0.1/external/duckdb"
test -d "$inc/src/include" || { echo "Build with python3 tools/build.py first" >&2; exit 1; }
clang-format --dry-run --Werror --style=file:.clang-format src/*.cpp src/*.hpp
clang-tidy --config-file=.clang-tidy '--header-filter=(^|.*/)src/[^/]+\.hpp$' src/stacktakt_optimizer.cpp -- \
  -std=c++17 -DNDEBUG -fPIC -I"$inc/src/include" -I"$inc/third_party/fmt/include"
