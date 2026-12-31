"""Build one native module using the unmodified DuckDB release archives."""

import hashlib
import json
import os
import platform
import subprocess
import tarfile
import urllib.request
from pathlib import Path

ENGINE = "v2.0.1"
VERSION = "0.1.0"
NAME = "stacktakt_optimizer"
SHA = {
    "linux_amd64": "2d5655fd5948dfb0cd16df5fc8f7cdf0b37948374cf0629af995cf4a5e3a4c82",
    "linux_arm64": "3d581ff935f1836363cc459e640737cdc1892ab3ed69e74853e93f01d9d071f0",
    "osx_arm64": "adaada35202db67d010b06277320aa700f1313d9997b549a948349c9fd749a41",
    "headers": "5b3f493140e35b75298ee0fc606d98e3065e8601e64fe81b09326de7a6fd68e0",
}


def native():
    osname = {"Darwin": "osx", "Linux": "linux"}[platform.system()]
    arch = {"x86_64": "amd64", "aarch64": "arm64", "arm64": "arm64"}[platform.machine()]
    key = f"{osname}_{arch}"
    if key not in SHA:
        raise SystemExit(f"Unsupported platform {key}")
    return key


def fetch(path, url, key):
    if not path.exists():
        with urllib.request.urlopen(url, timeout=120) as src:
            path.write_bytes(src.read())
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA[key]:
        raise SystemExit(f"Invalid digest for {path}")


def footer(target):
    fields = ["4", target, ENGINE, "v" + VERSION, "CPP", "", "", ""]
    return (
        bytes([0, 147, 4, 16])
        + b"duckdb_signature"
        + bytes([128, 4])
        + b"".join(s.encode().ljust(32, b"\0") for s in reversed(fields))
        + bytes(256)
    )


def build(target):
    root = Path("build") / target
    root.mkdir(exist_ok=True, parents=True)
    meta = json.load(
        urllib.request.urlopen("https://pypi.org/pypi/duckdb/2.0.1/json", timeout=30)
    )
    fetch(
        root / "headers.tgz",
        next(f["url"] for f in meta["urls"] if f["packagetype"] == "sdist"),
        "headers",
    )
    url = f"https://github.com/duckdb/duckdb/releases/download/{ENGINE}/duckdb-static-libs-{target.replace('_', '-')}.tar.gz"
    fetch(root / "static.tgz", url, target)
    with tarfile.open(root / "static.tgz") as t:
        t.extractall(root, filter="data")
    notices = []
    with tarfile.open(root / "headers.tgz") as t:
        for f in t:
            if "/external/duckdb/" not in f.name:
                continue
            if "/src/include/" in f.name or "/third_party/fmt/include/" in f.name:
                t.extract(f, root, filter="data")
            if (
                f.isfile()
                and Path(f.name).name in ["LICENSE", "NOTICES"]
                and "/benchmark/" not in f.name
            ):
                notices.append(
                    f.name + "\n" + t.extractfile(f).read().decode(errors="replace")
                )
    inc = root / "duckdb-2.0.1/external/duckdb"
    path = root / (NAME + ".duckdb_extension")
    args = [
        os.environ.get("CXX", "c++"),
        "-std=c++17",
        "-O2",
        "-g0",
        "-DNDEBUG",
        "-fPIC",
        "-I" + str(inc / "src/include"),
        "-I" + str(inc / "third_party/fmt/include"),
        "src/stacktakt_optimizer.cpp",
        "-L" + str(root),
    ]
    libs = [
        "-lduckdb_static",
        "-lduckdb_loadable_extensions",
        "-lduckdb_httplib",
        "-lcore_functions_extension",
    ]
    if target == "osx_arm64":
        args += [
            "-dynamiclib",
            "-Wl,-dead_strip",
            "-Wl,-exported_symbol,_stacktakt_optimizer_duckdb_cpp_init",
        ] + libs
    else:
        args += (
            ["-shared", "-Wl,--exclude-libs,ALL", "-Wl,--start-group"]
            + libs
            + ["-Wl,--end-group", "-Wl,-z,defs"]
        )
    subprocess.run(args + ["-o", str(path)], check=True)
    with path.open("ab") as f:
        f.write(footer(target))
    (root / "NOTICES.txt").write_text("\n\n".join(notices))
    print(path)


if __name__ == "__main__":
    build(native())
