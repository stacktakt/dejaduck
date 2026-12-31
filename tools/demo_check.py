"""The install test and HTTPS verifier exercise the same demo.sql contract."""


def verify_demo(output):
    values = [line for line in output.splitlines() if line.isdecimal()]
    # The first sum is repeated before switching the filter and appending a row.
    if values != ["9", "9", "3", "14", "4"]:
        raise ValueError(f"Unexpected demo values: {values!r}")
    if "unsigned_mode\nfalse\n" not in output:
        raise ValueError("Signed extensions must be enforced")
    if "DUCKLAKE_CURRENT_SNAPSHOT" not in output or "DUCKLAKE_SCAN" in output:
        raise ValueError("Expected snapshot validation and grouped reuse")
