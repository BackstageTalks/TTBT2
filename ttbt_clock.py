"""Recover a missed Fortuna leagues clock once, using current prices only."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

SK = ZoneInfo("Europe/Bratislava")
UTC = timezone.utc


def missing(now, records, claims):
    local = now.astimezone(SK)
    slot = local.replace(minute=45, second=0, microsecond=0)
    if local < slot:
        slot -= timedelta(hours=1)
    if not (8 <= slot.hour <= 22 and timedelta(minutes=20) <= local - slot < timedelta(minutes=28)):
        return None
    # Any dispatch (including queued and failed) could already have spent
    # quota. Never replay a known attempt or infer absence from a short page.
    if len(records) >= 100:
        return None
    # Require evidence that this clock was operating recently. A deliberately
    # disabled scheduler must not become a permanent second collection source.
    previous = False
    for run in records:
        started = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
        if slot - timedelta(hours=1) <= started < slot - timedelta(minutes=55):
            previous = True
        if slot <= started < slot + timedelta(minutes=15):
            return None
    if not previous:
        return None
    for minute in range(28):
        name = (slot + timedelta(minutes=minute)).strftime("%Y-%m-%d-h%H%M")
        path = claims / (name + ".calls")
        if path.exists() and json.loads(path.read_text()).get("book") == "fortuna":
            return None
    return slot.astimezone(UTC).isoformat()


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    if repo != "BackstageTalks/TTBT2" or os.environ["GITHUB_REF"] != "refs/heads/main":
        raise RuntimeError("Unexpected clock scope")
    now = datetime.now(UTC)
    if not os.getenv("RECOVERY_SLOT") and not 5 <= now.minute < 13:
        return
    claims = Path("state/claims")
    if not claims.is_dir():
        raise RuntimeError("Claims unavailable")
    since = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    endpoint = (f"repos/{repo}/actions/workflows/hourly.yml/runs?branch=main"
                f"&event=workflow_dispatch&created=%3E%3D{since}&per_page=100")
    result = json.loads(subprocess.check_output(["gh", "api", endpoint], timeout=20))
    records = result["workflow_runs"]
    if len(records) != result["total_count"]:
        raise RuntimeError("Incomplete clock history")
    slot = missing(now, records, claims)
    requested = os.getenv("RECOVERY_SLOT", "")
    if requested:
        # Recheck after acquiring the ordinary serial writer lock. The
        # recovery dispatch itself occurs after the 15-minute window.
        if slot != requested or os.environ["READ_BOOK"] != "leagues":
            raise RuntimeError("Expired or already covered clock")
    elif slot:
        subprocess.run(["gh", "workflow", "run", "hourly.yml", "-R", repo,
                        "--ref", "main", "-f", "book=leagues",
                        "-f", "recovery_slot=" + slot], check=True, timeout=20)


if __name__ == "__main__":
    main()
