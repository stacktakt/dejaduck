"""Stage an HTTPS repository. Run only against locally reviewed native builds."""

import argparse
import gzip
import hashlib
import json
import subprocess
from pathlib import Path

from build import ENGINE, NAME, SHA, VERSION, footer


def openssl(*args, data=None):
    return subprocess.run(
        ["openssl", *args], input=data, stdout=subprocess.PIPE, check=True
    ).stdout


def sign(key, source, target):
    b = source.read_bytes()
    if not b.endswith(footer(target)) or len(b) <= len(footer(target)):
        raise ValueError("Wrong engine, platform, version or unsigned footer")
    data = b[:-256]
    size = 1 << 20
    digest = hashlib.sha256(
        b"".join(
            hashlib.sha256(data[i : i + size]).digest()
            for i in range(0, len(data), size)
        )
    ).digest()
    sig = openssl(
        "pkeyutl", "-sign", "-inkey", str(key), "-pkeyopt", "digest:sha256", data=digest
    )
    if len(sig) != 256:
        raise ValueError("Expected RSA-2048")
    return gzip.compress(data + sig, compresslevel=6, mtime=0)


def stage(key, repository, targets, build):
    key = key.resolve()
    if key.is_relative_to(Path.cwd()) or key.is_relative_to(repository.resolve()):
        raise ValueError("Use a signing key stored outside the checkout and output")
    if key.stat().st_mode & 0o077:
        raise ValueError("Signing key must be private")
    pub = openssl("pkey", "-in", str(key), "-pubout")
    der = openssl("pkey", "-pubin", "-outform", "DER", data=pub)
    fingerprint = hashlib.sha256(der).hexdigest()
    print("Key fingerprint", fingerprint)
    metadata = {
        "version": 1,
        "repository_url": "https://extensions.stacktakt.com",
        "signature_keys": [pub.decode()],
    }
    repository.mkdir(parents=True, exist_ok=False)
    well = repository / ".well-known"
    well.mkdir()
    (well / "duckdb-extension-repo.json").write_text(
        json.dumps(metadata, indent=2) + "\n"
    )
    (repository / ".nojekyll").touch()
    (repository / "CNAME").write_text("extensions.stacktakt.com\n")
    (repository / "LICENSE").write_bytes(Path("LICENSE").read_bytes())
    (repository / "index.html").write_text(f"""<!doctype html><html lang="en">
<meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>StackTakt Optimizer for DuckDB</title>
<style>body{{margin:10vh auto;padding:1em;max-width:48em;font:18px/1.55 system-ui;color:#142b35}}pre{{padding:1em;background:#edf8f6;overflow:auto}}code{{overflow-wrap:anywhere}}a{{color:#066963}}</style>
<h1>StackTakt Optimizer for DuckDB</h1>
<p>Reuse small DuckLake aggregates across queries on one DuckDB instance. Free under MIT.</p>
<p>Version {VERSION} for DuckDB {ENGINE}. Verify the fingerprint against the
<a href="https://github.com/stacktakt/stacktakt-optimizer">source and quick start</a> before installing.</p>
<pre>CREATE EXTENSION REPOSITORY extensions.stacktakt.com;</pre>
<p><code>sha256:{fingerprint}</code></p>
<pre>INSTALL {NAME} FROM extensions.stacktakt.com;
LOAD {NAME} FROM extensions.stacktakt.com;</pre>
<p>Optimization starts disabled. Follow the guide to opt in for specific tables.</p>
<a href="/SHA256SUMS">Checksums</a> · <a href="/LICENSE">License</a> · <a href="/{ENGINE}/linux_amd64/NOTICES.txt">Third-party notices</a></html>""")
    for target in targets:
        filename = NAME + ".duckdb_extension"
        binary = sign(key, build / target / filename, target)
        for base in [repository, repository / NAME / ("v" + VERSION)]:
            dest = base / ENGINE / target
            dest.mkdir(parents=True)
            (dest / (filename + ".gz")).write_bytes(binary)
        notices = build / target / "NOTICES.txt"
        (repository / ENGINE / target / "NOTICES.txt").write_bytes(notices.read_bytes())
    manifest = "".join(
        hashlib.sha256(p.read_bytes()).hexdigest()
        + "  "
        + str(p.relative_to(repository))
        + "\n"
        for p in sorted(repository.rglob("*"))
        if p.is_file()
    )
    (repository / "SHA256SUMS").write_text(manifest)
    return fingerprint


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--key", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    opt = p.parse_args()
    stage(opt.key, opt.out, [k for k in SHA if k != "headers"], Path("build"))
