"""One-time historical research archive; no publication, forecasting or retries."""
import datetime as dt
import gzip
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from ttbt_apish import compact, usable
from ttbt_pulse_daily import NoRedirect

DAYS = ("2026-12-26", "2026-12-25", "2026-12-24")
ACCOUNT = "https://api.api.sh/v1/account"
MATCHES = "https://api.api.sh/sofascore/v1/matches?"
RECEIPT = Path("elite/apish/research/2026-12-24--26.json")
LIMIT = 1000


class Stop(Exception):
    pass


def need(ok):
    if not ok:
        raise Stop("research safety check failed")


def integer(v):
    return type(v) is int and v >= 0


def response(opener, key, url):
    # No redirect, no retry. There is deliberately no dynamic endpoint or range.
    with opener.open(Request(url, headers={"x-api-key": key, "Accept": "application/json"}), timeout=120) as r:
        need(r.status == 200)
        data = r.read(32_000_001)
        need(len(data) <= 32_000_000)
        body = json.loads(data)
        need(isinstance(body, dict) and body.get("success", True) is True)
        return body, r.headers


def balance(opener, key, required, now):
    body, headers = response(opener, key, ACCOUNT)
    need(body.get("success") is True and "plan" in body and body["plan"] is None)
    a, c, s = body["account"], body["credits"], body["spend"]
    need(a["status"] == "active" and a["unlimited"] is False)
    need(all(integer(c[k]) for k in ("free", "total", "plan", "payg")))
    need(required <= c["free"] == c["total"] <= LIMIT and c["plan"] == c["payg"] == 0)
    # The REST account example documents nullable limits, not auto-top-up or a key
    # cap. An owner must verify auto-top-up disabled in Billing before enabling
    # the workflow. Require an explicit free-tier account-wide monthly hard cap.
    # https://api.sh/docs and https://api.sh/openapi.json
    need(s["period"] == "UTC" and all(integer(s[k]) for k in ("today", "this_month")))
    need(s["today"] <= s["this_month"])
    monthly, daily = s["monthly_limit"], s["daily_limit"]
    need(integer(monthly) and s["this_month"] + required <= monthly <= LIMIT)
    need(daily is None or (integer(daily) and s["today"] + required <= daily <= LIMIT))
    reset = dt.datetime.fromisoformat(c["free_resets_at"].replace("Z", "+00:00"))
    month_end = (now.replace(day=28) + dt.timedelta(days=4)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    need(reset == month_end and now < reset and now.date() > dt.date.fromisoformat(DAYS[0]))
    # The account endpoint is documented as free; stop if contradictory headers are present.
    need(headers.get("x-credits-used", "0") == "0")
    return c["free"]


def archive(day):
    need(day in DAYS)
    return Path("elite/apish/days") / (day + ".json.gz")


def write(path, obj, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if exclusive:
        with path.open("x", encoding="utf-8") as f:
            json.dump(obj, f, sort_keys=True)
    else:
        tmp = path.with_suffix(".tmp")
        with tmp.open("x", encoding="utf-8") as f:
            json.dump(obj, f, sort_keys=True)
        tmp.replace(path)


def reserve(root, opener, key, now):
    path = root / RECEIPT
    need(not path.exists())
    proof = json.loads((root / "elite/apish/state.json").read_text())["proof"]
    need(proof["passed"] is True)
    todo = [d for d in DAYS if not (root / archive(d)).exists()]
    need(bool(todo))
    free = balance(opener, key, len(todo), now)
    # Reserve the complete maximum in a receipt which must be pushed and read back
    # before any charged request. A failed/interrupted run is not repeatable.
    write(path, {"days": todo, "max_credits": len(todo), "free_before": free,
                 "reserved_at": now.isoformat(), "completed": [], "status": "reserved"}, exclusive=True)


def fetch(opener, key, day, expected):
    query = urlencode({"sport": "table-tennis", "date": day, "top": 20, "utc_offset": 0, "raw": 1})
    body, headers = response(opener, key, MATCHES + query)
    need(type(body.get("credits_used")) is int and body["credits_used"] == 1)
    need(headers.get("x-credits-used") == "1")
    left = headers.get("x-credits-remaining")
    need(isinstance(left, str) and re.fullmatch(r"[0-9]+", left) is not None and int(left) == expected - 1)
    need(body.get("date") == day and body.get("utc_offset") == 0)
    events = body["events"]
    need(isinstance(events, list) and bool(events) and type(body.get("count")) is int and body["count"] == len(events))
    rows, seen = [], set()
    for e in events:
        need(e["sport"] == "table-tennis" and type(e["id"]) is int and e["id"] > 0 and e["id"] not in seen)
        seen.add(e["id"])
        row = compact(e)
        start = dt.datetime.fromisoformat(row[1])
        need(start.tzinfo is not None and start.astimezone(dt.timezone.utc).date().isoformat() == day)
        need(all(isinstance(row[i], str) and row[i] for i in (2, 3, 5)))
        rows.append(row)
    need(usable(rows))
    return rows


def collect(root, opener, key, now):
    path = root / RECEIPT
    receipt = json.loads(path.read_text())
    todo = receipt["days"]
    need(receipt["status"] == "reserved" and receipt["completed"] == []
         and todo == [d for d in DAYS if d in todo] and 1 <= len(todo) <= 3
         and receipt["max_credits"] == len(todo) and integer(receipt["free_before"]))
    need(all(not (root / archive(d)).exists() for d in todo))
    receipt["status"] = "stopped"
    try:
        for index, day in enumerate(todo):
            # Recheck the free-only account and exact unused balance immediately before each charge.
            expected = receipt["free_before"] - index
            need(balance(opener, key, len(todo)-index, now()) == expected)
            rows = fetch(opener, key, day, expected)
            dest = root / archive(day)
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = gzip.compress(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0)
            tmp = dest.with_suffix(".tmp")
            with tmp.open("xb") as f:
                f.write(data)
            # Atomic and non-overwriting even if a destination unexpectedly appeared.
            os.link(tmp, dest)
            tmp.unlink()
            receipt["completed"].append({"day": day, "matches": len(rows)})
        receipt["status"] = "complete"
    finally:
        write(path, receipt)


def main():
    need(os.environ.get("GITHUB_REPOSITORY") == "BackstageTalks/TTBT2"
         and os.environ.get("GITHUB_REF") == "refs/heads/main"
         and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
         and os.environ.get("TTBT_ASH_RESEARCH_ENABLED") == "on"
         and os.environ.get("DATA_REPO") == "BackstageTalks/TTBT")
    key = os.environ.get("ASH_L")
    need(bool(key))
    root = Path("state")
    opener = build_opener(NoRedirect())
    now = lambda: dt.datetime.now(dt.timezone.utc)
    if sys.argv[1:] == ["reserve"]:
        reserve(root, opener, key, now())
    elif sys.argv[1:] == ["collect"]:
        collect(root, opener, key, now)
    else:
        raise Stop("unknown mode")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(1) from None
