"""Offline one-slot replacement proposal. No scheduler or network access."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import json
from pathlib import Path
import sys

from ttbt_budget import LIMIT, RUN, spent

TZ = ZoneInfo("Europe/Bratislava")


def proposal(schedule, target, used, now):
    """Schedule is the complete remaining Fortuna month in local time, including daily and recovery allowances."""
    if type(used) is not int or not 0 <= used <= LIMIT or now.tzinfo is None:
        raise ValueError("Invalid budget or clock")
    now = now.astimezone(TZ)
    if schedule.get("complete") is not True or schedule.get("month") != now.strftime("%Y-%m"):
        raise ValueError("Need verified remaining calendar for current month")
    slots = {}
    for item in schedule["slots"]:
        t = datetime.fromisoformat(item["at"])
        if t.tzinfo is None or t.astimezone(TZ).isoformat() != t.isoformat():
            raise ValueError("Use Bratislava offset")
        if t <= now or (t.year, t.month) != (now.year, now.month) or t in slots or t.second or t.microsecond:
            raise ValueError("Invalid or duplicate remaining minute")
        if item["book"] not in ("leagues", "fortuna", "daily", "recovery"):
            raise ValueError("Unexpected Fortuna slot type")
        slots[t] = item["book"]
    when = datetime.fromisoformat(target)
    if when not in slots or slots[when] != "leagues" or when.astimezone(TZ).isoformat() != when.isoformat():
        raise ValueError("Replace an existing local leagues slot only")
    if when.minute != 45 or when.hour < 18:
        raise ValueError("Avoid full-run recovery hours")
    if any(slots.get(when + timedelta(hours=h)) != "leagues" for h in (-2, -1, 1, 2)):
        raise ValueError("Preserve adjacent reads and same-parity league on both sides")
    maximum = used + RUN * len(slots)
    if maximum > LIMIT:
        raise ValueError("Unfunded retries or priority slots")
    return {"at": target, "workflow": "hourly.yml", "before": {"ref": "main", "inputs": {"book": "leagues"}},
            "after": {"ref": "main", "inputs": {"book": "fortuna"}},
            "additional_slots": 0, "maximum_month_calls": maximum, "reserve": LIMIT - maximum}


if __name__ == "__main__":
    calendar, claims, target = sys.argv[1:]
    now = datetime.now(TZ)
    plan = json.loads(Path(calendar).read_text())
    print(json.dumps(proposal(plan, target, spent(Path(claims), now.strftime("%Y-%m"), "fortuna"), now)))
