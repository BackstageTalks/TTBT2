"""Opt-in coverage probe, not a publisher or live odds importer."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
from collections import Counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ttbt import UTC, write_json

MAX_PAGES = 4
MAX_BYTES = 2_000_000
LEAGUES = {"elite": "TT Elite Series", "setka": "Setka Cup"}
RAPID_HOST = "table-tennis-api-live-scores-stats-odds-predictions.p.rapidapi.com"
PLATFORMS = {
    "direct": ("https://api.sportsapi365.com/v1/table-tennis/events", "X-Gravitee-Api-Key",
               "SPORTSAPI365_DIRECT_KEY", {}),
    "rapid": (f"https://{RAPID_HOST}/msdata/v1/table_tennis/events", "X-RapidAPI-Key",
              "SPORTSAPI365_RAPIDAPI_KEY", {"X-RapidAPI-Host": RAPID_HOST}),
}

# The provider's support allowed the owner to use these accounts together (29 December 2026).
RAPID_KEYS = {"main": "SPORTSAPI365_RAPIDAPI_KEY", "HBTBT": "RAPIDAPI_KEY_HBTBT", "TTTBT": "RAPIDAPI_KEY_TTTBT"}
NEXT_KEY = {401, 403, 429}
CARD_FIELDS = ("id", "startTimestamp", "sourceUpdatedAt", "status")


def accounts(platform, env):
    """Configured (label, key) pairs in order, without blanks and repeated keys."""
    names = RAPID_KEYS if platform == "rapid" else {"main": PLATFORMS[platform][2]}
    found = {}
    for label, name in names.items():
        key = (env.get(name) or "").strip()
        if key and key not in found.values():
            found[label] = key
    return list(found.items())


def fetch(opener, url, keys, header, extra, report):
    """One page. A refused or exhausted key is dropped for the whole run; nothing is repeated on the same key."""
    while True:
        label, secret = keys[0]
        report["requests_attempted"] += 1
        report["requests_by_key"][label] = report["requests_by_key"].get(label, 0)+1
        req = Request(url, headers={header: secret, "Accept": "application/json", **extra})
        try:
            with opener.open(req, timeout=15) as response:
                raw = response.read(MAX_BYTES+1)
                left = response.headers.get("x-ratelimit-requests-remaining") or ""
        except HTTPError as error:
            if error.code not in NEXT_KEY or len(keys) == 1:
                raise
            report["refused_keys"][label] = error.code
            keys.pop(0)
            continue
        if left.isdecimal():
            report["remaining_by_key"][label] = int(left)
            if left == "0" and len(keys) > 1:
                keys.pop(0)
        return raw


def cards(payload, tournament_id, league):
    """The fields needed to compare finished matches with the official results. Private report only."""
    out = []
    for item in payload["items"]:
        if item.get("tournamentId") != tournament_id or item.get("competitionName") != league:
            continue
        out.append({**{k: item.get(k) for k in CARD_FIELDS},
                    **{side: {k: (item.get(side) or {}).get(k) for k in ("id", "name")} for side in ("homeTeam", "awayTeam")},
                    **{side: item.get(side) for side in ("homeScore", "awayScore")}})
    return out


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def build_plan(tournament_id, start, end, status, max_pages, platform):
    if (type(tournament_id) is not int or tournament_id <= 0 or end < start
            or (end-start).days >= 7 or not 1 <= max_pages <= MAX_PAGES
            or status not in {"finished", "notstarted"}):
        raise ValueError("use a positive tournament ID, a 1–7 day window, and 1–4 pages")
    base, _, _, _ = PLATFORMS[platform]
    return [base+"?"+urlencode({"page": page, "limit": 100, "fromDate": start.isoformat(),
                              "toDate": end.isoformat(), "tournamentId": tournament_id,
                              "status": status, **({"include": "odds"} if status == "notstarted" else {})})
            for page in range(1, max_pages+1)]


def read_page(payload, tournament_id, league, status, page, wanted_window):
    if (not isinstance(payload, dict) or payload.get("error")
            or type(payload.get("hasMore")) is not bool
            or payload.get("page") != page or not isinstance(payload.get("items"), list)):
        raise ValueError("unexpected response envelope")
    counts = Counter()
    seen = set()
    for item in payload["items"]:
        if not isinstance(item, dict):
            raise ValueError("malformed event card")
        if item.get("tournamentId") != tournament_id or item.get("competitionName") != league:
            counts["league_or_tournament_rejected"] += 1
            continue
        if item.get("status") != status:
            counts["status_rejected"] += 1
            continue
        event_id, ts = item.get("id"), item.get("startTimestamp")
        if type(event_id) is not int or event_id <= 0 or type(ts) is not int:
            counts["invalid_identity_or_time"] += 1
            continue
        if event_id in seen:
            counts["duplicate_events"] += 1
            continue
        seen.add(event_id)
        try:
            event_day = dt.datetime.fromtimestamp(ts, UTC).date()
        except (OverflowError, OSError, ValueError):
            counts["invalid_identity_or_time"] += 1
            continue
        if not wanted_window[0] <= event_day <= wanted_window[1]:
            counts["outside_requested_window"] += 1
            continue
        counts["matched_event_cards"] += 1
        if item.get("odds"):
            counts["odds_summary_present_not_validated"] += 1
        if status == "finished":
            a = (item.get("homeScore") or {}).get("current")
            b = (item.get("awayScore") or {}).get("current")
            if type(a) is int and type(b) is int and sorted((a,b)) in ([0,3],[1,3],[2,3]):
                counts["valid_best_of_five_set_scores"] += 1
    return counts, payload["hasMore"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=PLATFORMS, required=True)
    parser.add_argument("--league", choices=LEAGUES, required=True)
    parser.add_argument("--tournament-id", type=int, required=True, help="provider's verified tournament ID")
    parser.add_argument("--date-from", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--date-to", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--status", choices=("finished","notstarted"), required=True)
    parser.add_argument("--max-pages", type=int, default=1)
    parser.add_argument("--run", action="store_true", help="explicitly permit this run to spend up to max-pages requests")
    parser.add_argument("--output", type=Path)
    o = parser.parse_args()
    try:
        urls = build_plan(o.tournament_id,o.date_from,o.date_to,o.status,o.max_pages,o.platform)
        report = {"platform": o.platform, "league": LEAGUES[o.league], "status": o.status,
                  "request_cap": len(urls), "requests_attempted": 0,
                  "requests_by_key": {}, "remaining_by_key": {}, "refused_keys": {}}
        if o.run:
            _, header, env, extra = PLATFORMS[o.platform]
            keys = accounts(o.platform, os.environ)
            if not keys:
                raise ValueError(f"{env} is missing; no request sent")
            if o.output is None or o.output.exists():
                raise ValueError("--run needs a new --output path; no request sent")
            opener = build_opener(NoRedirect())
            counts = Counter()
            more = None
            try:
                for page, url in enumerate(urls, 1):
                    raw = fetch(opener, url, keys, header, extra, report)
                    if len(raw) > MAX_BYTES:
                        raise ValueError("response exceeded maximum")
                    payload = json.loads(raw)
                    observed, more = read_page(payload, o.tournament_id, LEAGUES[o.league],
                                               o.status, page, (o.date_from,o.date_to))
                    counts.update(observed)
                    if o.status == "finished":
                        report["observed_utc"] = dt.datetime.now(UTC).isoformat()
                        report.setdefault("cards", []).extend(cards(payload, o.tournament_id, LEAGUES[o.league]))
                    if not more:
                        break
                report["reported_more_pages"] = more
                report["counts"] = dict(counts)
                report["state"] = "page_cap_reached" if more else "complete"
            except HTTPError as error:
                # Do not log request headers, headers from the provider, response bodies, or retry.
                report["state"] = "http_error"
                report["http_status"] = error.code
            except (URLError, TimeoutError, ValueError, AttributeError):
                report["state"] = "transport_or_schema_error"
            write_json(o.output, report)
            if report["state"].endswith("error"):
                parser.exit(1, "Probe stopped without retries; see the counts-only report.\n")
        else:
            report["state"] = "dry_run"
            report["planned_urls"] = urls
            print(json.dumps(report,indent=2))
    except (OSError,ValueError) as error:
        parser.exit(2, f"sportsapi365 probe: {error}\n")


if __name__ == "__main__":
    main()
