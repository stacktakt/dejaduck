"""Check a live repository against its independently supplied public fingerprint."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from build import ENGINE, NAME, native
from demo_check import verify_demo
from sign import openssl

host = "extensions.stacktakt.com"
base = "https://" + host


def fetch(path):
    with urllib.request.urlopen(base + "/" + path, timeout=60) as response:
        if response.geturl() != base + "/" + path:
            raise ValueError("unexpected redirect")
        return response.read()


if len(sys.argv) != 2 or not re.fullmatch("[0-9a-f]{64}", sys.argv[1]):
    sys.exit("Supply the independently verified public-key fingerprint in hex")
meta = json.loads(fetch(".well-known/duckdb-extension-repo.json"))
if (
    meta["version"] != 1
    or meta["repository_url"] != base
    or len(meta["signature_keys"]) != 1
):
    sys.exit("Unexpected repository metadata")
pub = meta["signature_keys"][0]
digest = hashlib.sha256(
    openssl("pkey", "-pubin", "-outform", "DER", data=pub.encode())
).hexdigest()
if digest != sys.argv[1]:
    sys.exit("Untrusted public key")
with tempfile.TemporaryDirectory() as home:

    def cli(sql):
        p = subprocess.run(
            ["duckdb", "-no-init", "-no-agent", "-bail", "-csv"],
            env=dict(os.environ, HOME=home, PYTHONPATH=os.pathsep.join(sys.path)),
            cwd=home,
            input=sql,
            text=True,
            capture_output=True,
            timeout=180,
            check=True,
        )
        return p.stdout

    platform = native()
    if digest not in cli(f"CREATE EXTENSION REPOSITORY {host};"):
        sys.exit("CLI did not confirm the pinned key")
    lake = (
        Path.home()
        / ".duckdb/extensions"
        / ENGINE
        / platform
        / "ducklake.duckdb_extension"
    )
    output = cli(
        f"""LOAD '{lake}';
INSTALL {NAME} FROM {host};
LOAD {NAME} FROM {host};
SELECT current_setting('allow_unsigned_extensions') AS unsigned_mode;
"""
        + Path("demo.sql").read_text()
    )
    verify_demo(output)
    print("Verified", host, platform, digest)
