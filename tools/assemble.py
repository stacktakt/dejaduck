"""Reassemble a signed DejaDuck repository from reviewed builds and public signatures."""
import base64
import gzip
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from build import ENGINE, NAME, VERSION, footer


def sha(data):
    return hashlib.sha256(data).digest()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def assemble(build, site, manifest, fingerprint):
    check(manifest["engine"] == ENGINE and manifest["version"] == VERSION, "Wrong release")
    public = manifest["public_key"].encode()
    key = subprocess.run(
        ["openssl", "pkey", "-pubin", "-outform", "DER"],
        input=public, capture_output=True, check=True,
    ).stdout
    check(sha(key).hex() == manifest["fingerprint"] == fingerprint, "Wrong signing key")
    targets = sorted(item["target"] for item in manifest["inputs"])
    check(targets == ["linux_amd64", "linux_arm64", "osx_arm64"], "Wrong platforms")
    site.mkdir(parents=True, exist_ok=False)
    metadata = site / ".well-known"
    metadata.mkdir()
    (metadata / "duckdb-extension-repo.json").write_text(
        json.dumps({"signature_keys": [public.decode()]}, indent=2) + "\n"
    )
    (site / "dejaduck.pub").write_bytes(public)
    for path in ["LICENSE", "DUCKDB_LICENSE", "demo.sql"]:
        (site / path).write_bytes(Path(path).read_bytes())
    (site / "provenance.json").write_text(json.dumps(manifest, indent=2) + "\n")
    for item in manifest["inputs"]:
        platform = item["target"]
        name = NAME + ".duckdb_extension"
        original = (build / platform / name).read_bytes()
        notices = (build / platform / "NOTICES.txt").read_bytes()
        check(sha(original).hex() == item["unsigned"], "Unexpected binary")
        check(original.endswith(footer(platform)), "Unexpected metadata or signature")
        check(sha(notices).hex() == item["notices"], "Unexpected license notices")
        unsigned = original[:-256]
        size = 1 << 20
        digest = sha(b"".join(sha(unsigned[i:i+size]) for i in range(0, len(unsigned), size)))
        check(digest.hex() == item["digest"], "Wrong extension digest")
        signature = base64.b64decode(item["signature"], validate=True)
        check(len(signature) == 256, "Invalid signature length")
        with tempfile.TemporaryDirectory() as tmp:
            sig = Path(tmp, "signature")
            sig.write_bytes(signature)
            subprocess.run(
                ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", site / "dejaduck.pub",
                 "-sigfile", sig, "-pkeyopt", "digest:sha256"],
                input=digest, check=True,
            )
        signed = unsigned + signature
        check(sha(signed).hex() == item["signed"], "Unexpected signed binary")
        compressed = gzip.compress(signed, compresslevel=6, mtime=0)
        for base in [site, site / NAME / ("v" + VERSION)]:
            dest = base / ENGINE / platform
            dest.mkdir(parents=True)
            (dest / (name + ".gz")).write_bytes(compressed)
        (site / ENGINE / platform / "NOTICES.txt").write_bytes(notices)
    checksums = "".join(
        f"{sha(path.read_bytes()).hex()}  {path.relative_to(site)}\n"
        for path in sorted(site.rglob("*")) if path.is_file()
    )
    (site / "SHA256SUMS").write_text(checksums)


if __name__ == "__main__":
    assemble(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(Path(sys.argv[3]).read_text()), sys.argv[4])
