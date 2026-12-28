"""Manual evaluation of the two Scoraline products. Counts only: no match, player or price is kept.

The free plan forbids storing its data and tuning models on it, and joining accounts to pass its limit.
The run therefore uses one chosen key, at most four requests, and stops at the first refusal.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
from collections import Counter
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ttbt import UTC, write_json

TT = "scoraline-table-tennis-liga-pro-api.p.rapidapi.com"
ODDS = "scoraline-bookmaker-odds-line-movement-api.p.rapidapi.com"
ELITE = 41966
MAX_BYTES = 10_000_000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def events_path(day, status):
    return (f"/v1/tournament/{ELITE}/events?status={status}&date_from={day}"
            f"&date_to={day+dt.timedelta(days=1)}&limit=1000")


def count_events(payload, day, status):
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ValueError("unexpected response envelope")
    counts, seen = Counter(cards=len(payload["events"])), set()
    for e in payload["events"]:
        try:
            start = dt.datetime.fromisoformat(e["scheduled_start"].replace("Z", "+00:00")).astimezone(UTC)
            sides = {p["side"]: p for p in e["participants"]}
            ident, home, away = e["id"], sides["home"], sides["away"]
        except (AttributeError, KeyError, TypeError, ValueError):
            counts["malformed"] += 1
            continue
        if e.get("status") != status or start.date() != day:
            counts["other_day_or_status"] += 1
            continue
        if ident in seen:
            counts["duplicates"] += 1
            continue
        seen.add(ident)
        counts["matches"] += 1
        counts["both_player_ids"] += all(type(p.get("participant_id")) is int for p in (home, away))
        scores = home.get("score"), away.get("score")
        if all(type(x) is int for x in scores) and sorted(scores) in ([0, 3], [1, 3], [2, 3]):
            counts["valid_set_scores"] += 1
        counts["with_set_points"] += bool(e.get("period_scores") or (e.get("extra") or {}).get("period_scores"))
    counts["has_more"] = int(bool(payload.get("has_more")))
    return dict(counts), sorted(seen)


def books(payload):
    """Bookmaker codes and their countries only."""
    found = set()

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("bookmaker"), str):
                found.add((node["bookmaker"][:40], str(node.get("jurisdiction"))[:40]))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(payload)
    return sorted(map(list, found))


def run(get, day, tomorrow):
    """get(host, path) returns parsed JSON or raises; every step is kept in the report."""
    report = {"day": day.isoformat(), "requests_attempted": 0, "steps": {}}

    def step(name, host, path, use):
        report["requests_attempted"] += 1
        try:
            result, extra = use(get(host, path))
            report["steps"][name] = result
            return extra
        except HTTPError as error:
            text = error.read(400).decode("utf8", "replace") if error.fp else ""
            report["steps"][name] = {"http_status": error.code, "message": text}
        except (URLError, TimeoutError, OSError, ValueError) as error:
            report["steps"][name] = {"error": type(error).__name__}
        return None
    done = step("results", TT, events_path(day, "finished"), lambda p: count_events(p, day, "finished"))
    if done is not None:
        step("tomorrow", TT, events_path(tomorrow, "scheduled"), lambda p: count_events(p, tomorrow, "scheduled"))
    sports = step("odds_sports", ODDS, "/v1/sports", lambda p: ({"table_tennis": '"table_tennis"' in json.dumps(p)}, True))
    if sports and done:
        step("odds_one_match", ODDS, f"/v1/event/{done[-1]}/odds-prematch", lambda p: ({"bookmakers": books(p)}, True))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    o = parser.parse_args()
    key = os.environ.get("SCORALINE_KEY", "").strip()
    if not key or o.output.exists():
        parser.exit(2, "scoraline probe: the key is missing or the output exists; no request sent\n")
    opener, left = build_opener(NoRedirect()), {}

    def get(host, path):
        req = Request("https://"+host+path, headers={"X-RapidAPI-Key": key, "X-RapidAPI-Host": host,
                                                     "Accept": "application/json"})
        with opener.open(req, timeout=60) as response:
            raw = response.read(MAX_BYTES+1)
            left[host.split("-api.")[0]] = response.headers.get("x-ratelimit-requests-remaining")
        if len(raw) > MAX_BYTES:
            raise ValueError("response exceeded maximum")
        return json.loads(raw)
    today = dt.datetime.now(UTC).date()
    report = run(get, today-dt.timedelta(days=1), today+dt.timedelta(days=1))
    report["remaining"] = left
    write_json(o.output, json.loads(json.dumps(report).replace(key, "[masked]")))


if __name__ == "__main__":
    main()
