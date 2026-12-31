import gzip
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from build import ENGINE, NAME, native
from demo_check import verify_demo
from sign import stage


def install(platform, command, load="LOAD ducklake;"):
    if load == "LOAD ducklake;":
        load = f"LOAD '{Path.home()}/.duckdb/extensions/v2.0.1/{platform}/ducklake.duckdb_extension';"
    with tempfile.TemporaryDirectory() as d:
        temp = Path(d)
        key = temp / "ephemeral.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], check=True)
        key.chmod(0o600)
        repository = temp / "repo"
        stage(key, repository, [platform], Path("build"))
        script = f"""
{load}
SET allow_extension_repositories='allowed';
CREATE EXTENSION REPOSITORY localtest WITH PREFIX '{repository}';
INSTALL {NAME} FROM localtest;
LOAD {NAME} FROM localtest;
SELECT current_setting('allow_unsigned_extensions') AS unsigned_mode;
""" + Path("demo.sql").read_text()
        result = subprocess.run(
            command + ["-no-init", "-no-agent", "-bail", "-csv"],
            input=script,
            cwd=temp,
            env=dict(os.environ, HOME=str(temp), PYTHONPATH=os.pathsep.join(sys.path)),
            text=True,
            check=False,
            capture_output=True,
            timeout=180,
        )
        print(result.stdout)
        print(result.stderr)
        result.check_returncode()
        verify_demo(result.stdout)
        # A dropped exact repeat must fail validation, even if the plan matches.
        truncated = result.stdout.replace("\ntotal\n9\n", "\n", 1)
        try:
            verify_demo(truncated)
        except ValueError as exc:
            assert "Unexpected demo values" in str(exc)
        else:
            raise AssertionError("Accepted a demo with a missing result")
        assert result.stderr.count("DUCKLAKE_OPTIMIZER hit") == 1
        assert result.stderr.count("DUCKLAKE_OPTIMIZER exact_hit") == 1
        assert result.stderr.count("DUCKLAKE_OPTIMIZER exact_fill") == 3

        # A damaged signature must fail before the extension can run.
        artifact = repository / ENGINE / platform / (NAME + ".duckdb_extension.gz")
        original = artifact.read_bytes()
        damaged = bytearray(gzip.decompress(original))
        damaged[-1] ^= 1
        artifact.write_bytes(gzip.compress(damaged))
        probe = f"SET allow_extension_repositories='allowed'; FORCE INSTALL {NAME} FROM localtest;"
        rejected = subprocess.run(
            command + ["-no-init", "-no-agent", "-bail", "-csv"],
            input=probe,
            cwd=temp,
            env=dict(os.environ, HOME=str(temp), PYTHONPATH=os.pathsep.join(sys.path)),
            text=True,
            check=False,
            capture_output=True,
            timeout=180,
        )
        assert rejected.returncode != 0 and "signature" in rejected.stderr.lower(), (
            rejected
        )
        # The rejected update must not replace the installed copy. A fresh
        # process must still resolve the verified module using the pinned key.
        for restore in (False, True):
            if restore:
                artifact.write_bytes(original)
            recovery = "SET allow_extension_repositories='allowed';"
            if restore:
                recovery += f" FORCE INSTALL {NAME} FROM localtest;"
            recovery += f" LOAD {NAME} FROM localtest; SELECT current_setting('ducklake_optimizer_scope') AS scope;"
            verified = subprocess.run(
                command + ["-no-init", "-no-agent", "-bail", "-csv"],
                input=recovery,
                cwd=temp,
                env=dict(
                    os.environ, HOME=str(temp), PYTHONPATH=os.pathsep.join(sys.path)
                ),
                text=True,
                check=False,
                capture_output=True,
                timeout=180,
            )
            assert verified.returncode == 0 and "scope\noff" in verified.stdout, (
                verified
            )
        print("PASS signed install, rejection, retained copy and restore", platform)


if __name__ == "__main__":
    install(native(), ["duckdb"])
