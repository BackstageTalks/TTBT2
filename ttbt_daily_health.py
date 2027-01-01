"""Daily workflow boundary. Never retry refresh, claim or price collection here."""
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from ttbt_schedule_receipt import enabled,usable,REUSE,CURRENT

from scripts.daily_alert import alert
from ttbt_elite_live import refresh
from ttbt_settle_checked import failure_code


def official(root, temp, now, output, read=refresh):
    (temp / "refresh-started").write_text(now.isoformat())
    cache=enabled(os.environ)
    boundary=usable(root,now,REUSE) if cache else False
    if boundary:
        # Downstream pricing guard uses the verified original source observation
        # boundary; never invent a new observation time for cached cards.
        (temp / "refresh-started").write_text(boundary.isoformat())
        (temp / "cache-used").touch()
        print("health=PARTIAL_CACHED_SCHEDULE",file=output,flush=True)
        return
    try:
        result = read(root, temp, now)
    except Exception as exc:
        if cache and isinstance(exc,HTTPError) and exc.code==429:
            boundary=usable(root,datetime.now(timezone.utc),CURRENT)
            if boundary:
                (temp / "refresh-started").write_text(boundary.isoformat())
                (temp / "cache-used").touch()
                print("health=PARTIAL_CACHED_SCHEDULE",file=output,flush=True)
                return
            print("health=FAILED_HTTP_429_NO_VALID_RECEIPT",file=output,flush=True)
        else:
            print("health=FAILED_" + failure_code(exc), file=output, flush=True)
        raise
    if result not in ("COMPLETE", "PARTIAL_SOURCE", "PARTIAL_CONFLICT"):
        raise ValueError("missing official health")
    print("health=" + result, file=output, flush=True)


def notify(health, failed, send=alert):
    if health.startswith("FAILED_") and health[7:] in {
        "HTTP_403", "HTTP_429", "HTTP_429_NO_VALID_RECEIPT", "TIMEOUT", "IO", "NO_FRESH_SCHEDULE",
        "MARGINS_CONFLICT", "LISTING_CONFLICT", "POINTS_CONFLICT",
        "FINAL_CONFLICT", "VALIDATION", "QUARANTINE_INVALID",
    }:
        send("daily.yml", health)
    elif failed:
        send("daily.yml", "DAILY_FAILED")
    elif health in ("PARTIAL_SOURCE", "PARTIAL_CONFLICT", "PARTIAL_CACHED_SCHEDULE"):
        send("daily.yml", health, "warning")


if __name__ == "__main__":
    if os.environ.get("DAILY_NOTIFY") == "yes":
        notify(os.environ.get("HEALTH", ""), os.environ["JOB_STATUS"] == "failure")
    else:
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            official(Path("state/elite"), Path("official-html"), datetime.now(timezone.utc), out)
