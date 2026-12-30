"""One-way same-UTC-day exclusion for the two older manual Matchstat collectors."""
from pathlib import Path
import datetime as dt
import sys

DETAIL_PREFIX = Path("research/sportsapi365-history/v1/detail-pilot/v1")
CLAIMS = DETAIL_PREFIX / "reservations"

def detail_claim_present(root, utc_day):
    """Any reservation (including crash) bars old workflows for this UTC day.
    A suspicious symlink/path also bars access; never infer empty from bad path.
    """
    if not isinstance(utc_day,dt.date) or isinstance(utc_day,dt.datetime):
        raise ValueError("invalid quota day")
    root=Path(root)
    if not root.is_dir() or root.is_symlink():
        raise ValueError("invalid private state")
    path=root
    for part in (*CLAIMS.parts,utc_day.isoformat()):
        path=path/part
        if path.is_symlink():
            return True
    return path.exists()

def main():
    try:
        if len(sys.argv)!=2 or detail_claim_present(Path(sys.argv[1]),dt.datetime.now(dt.timezone.utc).date()):
            return 1
        return 0
    except (ValueError,OSError):
        return 1
if __name__=="__main__":
    raise SystemExit(main())
