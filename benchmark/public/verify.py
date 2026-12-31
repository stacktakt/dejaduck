"""Compare names, types, ordered results and multisets against stock."""
import collections
import json
import sys
from pathlib import Path


def verify(path):
    meta = json.loads(path.with_suffix(".json").read_text())
    ids = set(map(int, meta["inputs"]))
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    modes = {"stock", "shared"}
    if meta["previous"]:
        modes.add("previous")
    runs = {(r["rep"], r["mode"], r["phase"], r["query"]): r for r in rows}
    assert len(rows) == len(runs)
    summary = {}
    for rep in range(1 + max(r["rep"] for r in rows)):
        for phase in ("first", "repeat"):
            for mode in sorted(modes):
                total = collections.Counter()
                hits, changed_order, mismatch = [], [], []
                for i in sorted(ids):
                    row = runs[rep, mode, phase, i]
                    ref = runs[rep, "stock", phase, i]
                    assert "error" not in row and "error" not in ref, (i, row)
                    if row["bag"] != ref["bag"]:
                        mismatch.append(i)
                    elif row["ordered"] != ref["ordered"]:
                        changed_order.append(i)
                    total.update(row["events"])
                    if any(e.endswith("hit") for e in row["events"]):
                        hits.append(i)
                summary[f"{rep}-{phase}-{mode}"] = dict(
                    count=len(ids), events=dict(total), hits=hits,
                    order_only=changed_order, different=mismatch,
                )
    print(json.dumps({meta["suite"]: summary}))
    return not any(r["different"] or r["order_only"] for r in summary.values())


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) < 2:
        raise SystemExit("Run with assertions enabled and supply the JSONL files")
    if not all([verify(Path(p)) for p in sys.argv[1:]]):
        raise SystemExit("Review differences before making parity claims")
