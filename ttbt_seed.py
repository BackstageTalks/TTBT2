"""Normalize historical Fortuna receipts into an empty private state checkout."""
import sys
from pathlib import Path
from ttbt_ledger import timestamp, normalize, merge, write_once, load

if __name__ == "__main__":
    root, source = map(Path, sys.argv[1:])
    paths = [p for p in source.rglob("*.json") if p.name != "summary.json"]
    rows, _, audit = normalize(paths, "czech", timestamp())
    if not rows or audit["counts"]["quarantined_conflicting_ids"]:
        raise ValueError("invalid seed")
    history = merge({}, rows)
    write_once(root/"history.json", history)
    assert load(root/"history.json") == history
    print(len(history))
