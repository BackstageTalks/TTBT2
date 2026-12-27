"""Bounded specialist TT result capture. Source-native facts, never canonical TDB writes."""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

LEAGUES = {
    "Czech Liga Pro": ("czech", "czech-liga-pro"),
    "Setka Cup": ("setka", "setka-cup"),
    "TT Cup": ("ttcup", "tt-cup"),
    "TT Elite Series": ("elite", "tt-elite-series"),
}
PROVIDERS = {
    "TTD": ("https://api.tt-lossbeater.com/v1/", 38, 100, 1.3),
    "DSA": ("https://api.datasportapi.com/v1/table-tennis/", 25, 50, 6.2),
    "TTA": ("https://api.tabletennisapi.com/v1/", 25, 50, 3.2),
}
ROOT = "research/specialist-sources"
MAX_BODY = 8_000_000


class Stopped(Exception):
    """Fixed diagnostic only; no provider error body or URL is logged."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def require(condition, reason):
    if not condition:
        raise Stopped(reason)


def is_int(value):
    return type(value) is int and value >= 0


def text(value):
    return (isinstance(value, str) and 0 < len(value) <= 200
            and bool(value.strip()) and all(ord(c) >= 32 for c in value))


def norm(value):
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold()) if c.isalnum())


def utc(value):
    require(text(value), "invalid_timestamp")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(dt.tzinfo is not None, "invalid_timestamp")
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise Stopped("invalid_timestamp") from None


def parse_day(value):
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "invalid_day")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Stopped("invalid_day") from None


def utc_now():
    return datetime.now(timezone.utc)


def expected_day(source, now):
    # At noon UTC every venue has ended yesterday; TTD's trading day ends at 06 UTC.
    require(now.hour >= 12, "yesterday_window_not_closed")
    trading = (now - timedelta(hours=6)).date() if source == "TTD" else now.date()
    return (trading - timedelta(days=1)).isoformat()


def legal_sets(scores, final):
    if not isinstance(scores, list) or not scores:
        return False
    wins = [0, 0]
    for pair in scores:
        if (not isinstance(pair, list) or len(pair) != 2 or not all(is_int(v) for v in pair)
                or max(pair) < 11 or abs(pair[0]-pair[1]) < 2
                or (max(pair) != 11 and abs(pair[0]-pair[1]) != 2)
                or max(wins) >= 3):
            return False
        wins[int(pair[1] > pair[0])] += 1
    return wins == final


def normalized(source, row, day, expected_league=None):
    """Return one valid factual observation, or a fixed rejection category.

    No fuzzy identity links, prices, computed provider analysis, or implied point order.
    """
    if not isinstance(row, dict):
        return None, "invalid_row"
    league = row.get("league_name") if source == "TTD" else row.get("league")
    if not isinstance(league, str) or league not in LEAGUES or expected_league is not None and league != expected_league:
        return None, "outside_scope"
    if row.get("status") != "finished":
        return None, "non_final"
    try:
        if source == "TTD":
            require(row.get("trading_day") == day, "wrong_day")
            require(row.get("league") == LEAGUES[league][0], "league_mismatch")
            require(not row.get("duplicate_of"), "duplicate_source_row")
            require(row.get("decided_by") not in {"walkover", "retirement", "disqualification"}, "nonstandard_decision")
            names = [row["home_name"], row["away_name"]]
            ids = [row["home_id"], row["away_id"]]
            start = utc(row["kickoff"])
            require((start - timedelta(hours=6)).date().isoformat() == day, "wrong_day")
            final = [row["sets_home"], row["sets_away"]]
            games = row.get("sets")
            game_fields = ("home", "away")
            winner_values = ("home", "away")
        else:
            require(row.get("date") == day, "wrong_day")
            require(row.get("start_time_precision") == "exact", "inexact_schedule")
            require(row.get("discipline") == "MS", "nonsingles")
            sides = row["sides"]
            require(isinstance(sides, list) and len(sides) == 2, "invalid_sides")
            require({s["side"] for s in sides} == {"a", "b"}, "invalid_sides")
            sides = sorted(sides, key=lambda x: x["side"])
            require(all(isinstance(s["players"], list) and len(s["players"]) == 1 for s in sides), "invalid_sides")
            names = [s["name"] for s in sides]
            ids = [s["players"][0]["id"] for s in sides]
            start = utc(row["start_time"])
            score = row["score"]
            final = [score["a"], score["b"]]
            games = row.get("games")
            game_fields = ("a", "b")
            winner_values = ("a", "b")
        mid = row["id"]
        require(all(text(x) for x in [mid, *names, *ids]), "invalid_identity")
        require(ids[0] != ids[1] and all(norm(n) for n in names)
                and norm(names[0]) != norm(names[1]), "invalid_identity")
        require(all(is_int(v) for v in final) and max(final) == 3 and min(final) < 3, "invalid_final")
        require(row.get("best_of") in (None, 5), "unsupported_format")
        winner = row.get("winner")
        require(winner == winner_values[int(final[1] > final[0])], "winner_mismatch")
        # A bad set array does not discredit an otherwise official match score.
        quality = "final_only"
        points = None
        if games is not None:
            try:
                points = [[g[k] for k in game_fields] for g in games]
            except (TypeError, KeyError, IndexError):
                points = []

            if legal_sets(points, final):
                quality = "complete_sets"
            else:
                points = None
                quality = "invalid_sets_quarantined"
        return {
            "id": mid, "source": source, "league": league, "provider_day": day,
            "scheduled_utc": start.isoformat(), "home_id": ids[0], "away_id": ids[1],
            "home_name": names[0], "away_name": names[1], "final_sets": final,
            "set_points": points, "quality": quality,
        }, None
    except Stopped as exc:
        return None, str(exc)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return None, "invalid_schema"


def integer_header(headers, key):
    value = headers.get(key)
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value), "unverified_quota_header")
    return int(value)


class Client:
    def __init__(self, source, key, cap, day, opener=None, pause=time.sleep, now=utc_now):
        require(source in PROVIDERS, "invalid_provider")
        require(isinstance(key, str) and bool(key.strip()), "missing_key")
        require(not key.startswith("lbd_test_"), "sandbox_not_live")
        self.source = source
        self.key = key.strip()
        require(not self.key.startswith("lbd_test_"), "sandbox_not_live")
        self.cap = cap
        self.day = day
        self.count = 0
        self.pause, self.now = pause, now
        self.base, _, self.limit, self.interval = PROVIDERS[source]
        self.opener = opener or build_opener(ProxyHandler({}), NoRedirect())
        self.remaining = None

    def get(self, endpoint, query=None, account=False):
        paths = {"TTD": {"matches", "account/requests"}, "DSA": {"results"}, "TTA": {"matches", "usage"}}
        require(endpoint in paths[self.source], "invalid_endpoint")
        require(self.now().date().isoformat() == self.day, "reservation_day_changed")
        require(self.count < self.cap, "local_cap")
        require(self.remaining is None or self.remaining > 5, "provider_reserve")
        if self.count:
            self.pause(self.interval)
        require(self.now().date().isoformat() == self.day, "reservation_day_changed")
        self.count += 1
        headers = {"Accept": "application/json", "User-Agent": "BlinQ-TTBT/1.0"}
        headers["Authorization" if self.source == "TTA" else "X-API-Key"] = (
            "Bearer " + self.key if self.source == "TTA" else self.key)
        url = self.base + endpoint + ("?" + urlencode(query) if query else "")
        try:
            with self.opener.open(Request(url, headers=headers), timeout=25) as resp:
                raw = resp.read(MAX_BODY + 1)
                response_headers = resp.headers
        except HTTPError as exc:
            code = exc.code
            raise Stopped(f"http_{code}" if 300 <= code <= 599 else "http_error") from None
        except (URLError, TimeoutError, OSError):
            raise Stopped("transport_error") from None
        require(0 < len(raw) <= MAX_BODY, "body_size")
        require(self.key.encode() not in raw, "credential_echo")
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            raise Stopped("invalid_json") from None
        require(isinstance(payload, dict) and "data" in payload and not payload.get("error"), "invalid_envelope")
        if self.source == "DSA":
            limit = integer_header(response_headers, "X-Quota-Day")
            used = integer_header(response_headers, "X-Quota-Used")
            require(limit == 50 and used <= limit, "unverified_free_plan")
            remaining = limit - used
            if self.remaining is not None:
                require(remaining < self.remaining, "nonmonotonic_quota")
            self.remaining = remaining
        elif self.source == "TTA" and not account:
            remaining = integer_header(response_headers, "X-Quota-Remaining")
            require(remaining <= 50 and (self.remaining is None or remaining < self.remaining), "unverified_quota_header")
            self.remaining = remaining
        return payload, sha256(raw).hexdigest()

    def preflight(self):
        # DSA has no account endpoint documented. Verify free quota headers on the
        # first result page, after the operator's confirmed included headroom.
        if self.source == "DSA":
            return
        if self.source == "TTD":
            result, _ = self.get("account/requests", {"limit": 50}, account=True)
            meta = result.get("meta")
            require(isinstance(meta, dict) and meta.get("sandbox") is False
                    and meta.get("limit") == 50, "unverified_live_quota")
            data = result.get("data")
            require(isinstance(data, dict), "unverified_live_quota")
            rows = data.get("requests")
            require(isinstance(rows, list) and len(rows) <= 50, "unverified_live_quota")
            stamps = [utc(row.get("at")) for row in rows if isinstance(row, dict)]
            require(len(stamps) == len(rows) and stamps == sorted(stamps, reverse=True)
                    and all(stamp <= self.now() for stamp in stamps), "unverified_live_quota")
            used = sum(stamp.date().isoformat() == self.day for stamp in stamps)
            require(not (len(rows) == 50 and used == 50), "quota_history_truncated")
            # All listed requests count conservatively, including refused calls.
            self.remaining = 100 - used - self.count
            require(self.remaining >= self.cap - self.count + 10, "insufficient_free_quota")
        else:
            result, _ = self.get("usage", account=True)
            data = result.get("data")
            require(isinstance(data, dict) and isinstance(data.get("limits"), dict), "unverified_free_plan")
            plan, used, limit = data.get("plan"), data.get("calls_today"), data["limits"].get("per_day")
            require(isinstance(plan, str) and plan.casefold() in {"free", "free key"}
                    and limit == 50 and is_int(used) and used <= limit, "unverified_free_plan")
            self.remaining = limit - used
            require(self.remaining >= self.cap - self.count + 5, "insufficient_free_quota")


def pages(client, work_day, save):
    """Fetch result pages and archive only in-scope normalized facts and evidence hashes."""
    source = client.source
    filters = [(None, None)] if source == "DSA" else [
        (league, keys[0 if source == "TTD" else 1]) for league, keys in LEAGUES.items()]
    global_seen = set()
    for league, key in filters:
        total_expected = None
        seen = set()
        page = 1
        size = 500 if source == "TTD" else 50
        while True:
            if source == "TTD":
                endpoint = "matches"
                query = {"day": work_day, "league": key, "status": "finished", "page": page, "per_page": size}
            elif source == "DSA":
                endpoint = "results"
                query = {"date": work_day, "discipline": "MS", "page": page, "per_page": size}
            else:
                endpoint = "matches"
                query = {"date": work_day, "league": key, "status": "finished", "discipline": "MS",
                         "page": page, "per_page": size}
            result, digest = client.get(endpoint, query)
            data, meta = result.get("data"), result.get("meta")
            if source == "TTD":
                require(isinstance(data, dict), "invalid_page")
                require(data.get("days") == [work_day], "wrong_response_day")
                require(result.get("sandbox") is not True, "sandbox_not_live")
                data = data.get("matches")
            require(isinstance(data, list) and isinstance(meta, dict), "invalid_page")
            total = meta.get("total")
            require(is_int(total) and meta.get("page") == page
                    and meta.get("perPage" if source == "TTD" else "per_page") == size
                    and len(data) <= size, "invalid_page_metadata")
            if source == "DSA":
                require(meta.get("date") == work_day and meta.get("sport") == "table-tennis", "wrong_response_day")
            if total_expected is None:
                total_expected = total
            require(total_expected == total, "pagination_total_changed")
            expected_length = min(size, max(0, total - (page - 1) * size))
            require(len(data) == expected_length, "pagination_length_mismatch")
            rows, rejected = [], {}
            for row in data:
                mid = row.get("id") if isinstance(row, dict) else None
                require(text(mid) and mid not in global_seen, "duplicate_or_invalid_page_identity")
                seen.add(mid)
                global_seen.add(mid)
                fact, reason = normalized(source, row, work_day, league)
                if fact is None:
                    rejected[reason] = rejected.get(reason, 0) + 1
                else:
                    rows.append(fact)
            remaining = total - len(seen)
            # DSA publishes next_page; TTA/TTD also use total-based pagination.
            if source == "DSA":
                require("next_page" in meta and meta["next_page"] == (page + 1 if remaining else None),
                        "pagination_next_mismatch")
            require(remaining >= 0, "pagination_total_mismatch")
            if "total_pages" in meta:
                require(meta["total_pages"] == max(1, (total + size - 1) // size)
                        or total == 0 and meta["total_pages"] == 0, "pagination_total_mismatch")
            save(league, page, {
                "page": page, "expected_total": total, "provider_rows": len(data),
                "scope_rows": len(rows), "rejected": rejected, "body_sha256": digest,
                "received_utc": client.now().isoformat(), "source": source,
                "provider_day": work_day, "league_filter": league, "rows": rows,
                "page_complete": remaining == 0,
            })
            if not remaining:
                break
            page += 1


def guarded_context():
    source = os.environ.get("SOURCE")
    require(source in PROVIDERS, "invalid_provider")
    require(os.environ.get("GITHUB_REPOSITORY") == "BackstageTalks/TTBT2"
            and os.environ.get("GITHUB_REF") == "refs/heads/main"
            and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
            and os.environ.get("TTBT_SPECIALIST_RESEARCH_ENABLED") == "on"
            and os.environ.get("SPORT_SPLIT_ENABLED") == "on"
            and os.environ.get("DATA_REPO") == "BackstageTalks/TTBT", "workflow_gate")
    run = os.environ.get("GITHUB_RUN_ID", "")
    require(re.fullmatch(r"[0-9]{1,20}", run), "invalid_run")
    return source, run


def claim_dir(source, day):
    require(source in PROVIDERS, "invalid_provider")
    parse_day(day)
    return Path(ROOT) / source / day


def safe_path(root, relative):
    require(not root.is_symlink() and root.is_dir(), "invalid_private_state")
    path = root
    for part in relative.parts:
        require(part not in ("", ".", ".."), "invalid_private_path")
        path = path / part
        require(not path.is_symlink(), "private_symlink")
    return path


def write_once(path, obj):
    with path.open("x", encoding="utf-8") as file:
        json.dump(obj, file, ensure_ascii=False, sort_keys=True, allow_nan=False)
        file.write("\n")


def reserve(root=Path("state"), now=None):
    source, run = guarded_context()
    now = now or utc_now()
    require(os.environ.get("CONFIRM_FREE") == "true", "free_quota_not_confirmed")
    cap_str, remaining_str = os.environ.get("MAX_CALLS", ""), os.environ.get("CONFIRMED_REMAINING", "")
    require(re.fullmatch(r"[0-9]{1,3}", cap_str) and re.fullmatch(r"[0-9]{1,3}", remaining_str), "invalid_budget")
    cap, remaining = int(cap_str), int(remaining_str)
    _, max_cap, limit, _ = PROVIDERS[source]
    require(1 <= cap <= max_cap and cap + 10 <= remaining <= limit, "invalid_budget")
    day = now.date().isoformat()
    work_day = expected_day(source, now)
    rel = claim_dir(source, day)
    absolute = safe_path(root, rel)
    absolute.mkdir(parents=True, exist_ok=False)
    write_once(absolute / "reservation.json", {
        "source": source, "run_id": run, "utc_day": day, "work_day": work_day,
        "max_calls": cap, "confirmed_remaining": remaining,
        "reserved_utc": now.isoformat(),
    })
    return rel.as_posix()


def collect(root=Path("state"), now=None, make_client=Client):
    source, run = guarded_context()
    now = now or utc_now()
    day = now.date().isoformat()
    rel = claim_dir(source, day)
    require(os.environ.get("CLAIM_DIR") == rel.as_posix(), "claim_path_mismatch")
    absolute = safe_path(root, rel)
    reservation = safe_path(root, rel / "reservation.json")
    with reservation.open(encoding="utf-8") as file:
        claim = json.load(file)
    require(claim.get("source") == source and claim.get("run_id") == run
            and claim.get("utc_day") == day and claim.get("work_day") == expected_day(source, now), "reservation_mismatch")
    _, max_cap, limit, _ = PROVIDERS[source]
    cap, confirmed = claim.get("max_calls"), claim.get("confirmed_remaining")
    require(is_int(cap) and is_int(confirmed) and 1 <= cap <= max_cap
            and cap + 10 <= confirmed <= limit, "reservation_budget")
    require(sorted(p.name for p in absolute.iterdir()) == ["reservation.json"], "already_collected")
    client = None
    files, observations, rejected = [], 0, 0
    status = "complete"
    try:
        client = make_client(source, os.environ.get(source, ""), cap, day)
        client.preflight()
        def save(league, page, item):
            nonlocal observations, rejected
            key = "all" if league is None else LEAGUES[league][0]
            filename = f"page-{key}-{page:03d}.json"
            # One immutable page at a time; no response body or unscoped players.
            write_once(safe_path(root, rel / filename), item)
            files.append({"file": filename, "sha256": sha256((absolute / filename).read_bytes()).hexdigest()})
            observations += item["scope_rows"]
            rejected += sum(item["rejected"].values())
        pages(client, claim["work_day"], save)
        require(observations > 0, "zero_usable_results")
    except Stopped as exc:
        status = str(exc)
    except Exception:
        status = "internal_failure"
    finally:
        write_once(safe_path(root, rel / "manifest.json"), {
            "source": source, "utc_day": day, "work_day": claim["work_day"], "status": status,
            "calls_attempted": 0 if client is None else client.count, "reserved_calls": cap,
            "pages": files, "observations": observations, "rejected": rejected,
        })
    verify(root, rel)
    # No public data, even aggregates. Workflow quiet script reports exit status only.
    require(status == "complete", status)


def verify(root, rel):
    """Read back all immutable files before pushing; no canonical changes."""
    absolute = safe_path(root, rel)
    with safe_path(root, rel / "reservation.json").open(encoding="utf-8") as file:
        claim = json.load(file)
    with safe_path(root, rel / "manifest.json").open(encoding="utf-8") as file:
        manifest = json.load(file)
    require(manifest.get("source") == claim.get("source") and manifest.get("utc_day") == claim.get("utc_day")
            and manifest.get("work_day") == claim.get("work_day")
            and manifest.get("reserved_calls") == claim.get("max_calls"), "archive_identity")
    pageset = manifest.get("pages")
    require(isinstance(pageset, list) and len(pageset) <= claim["max_calls"], "archive_manifest")
    require(is_int(manifest.get("calls_attempted")) and len(pageset) <= manifest["calls_attempted"]
            <= claim["max_calls"], "archive_counts")
    names = set()
    ids = set()
    count = rejected = 0
    for entry in pageset:
        name, digest = entry["file"], entry["sha256"]
        require(re.fullmatch(r"page-(?:all|czech|setka|ttcup|elite)-[0-9]{3}\.json", name)
                and name not in names and re.fullmatch(r"[a-f0-9]{64}", digest), "archive_manifest")
        names.add(name)
        raw = safe_path(root, rel / name).read_bytes()
        require(sha256(raw).hexdigest() == digest, "archive_hash")
        page = json.loads(raw)
        require(page.get("source") == claim["source"] and page.get("provider_day") == claim["work_day"]
                and isinstance(page.get("rows"), list) and page.get("scope_rows") == len(page["rows"])
                and isinstance(page.get("rejected"), dict)
                and all(is_int(c) for c in page["rejected"].values())
                and page.get("provider_rows") == page["scope_rows"] + sum(page["rejected"].values()),
                "archive_counts")
        for row in page["rows"]:
            require(row.get("source") == claim["source"] and row.get("league") in LEAGUES
                    and row.get("provider_day") == claim["work_day"] and row.get("id") not in ids,
                    "archive_identity")
            ids.add(row["id"])
        count += page["scope_rows"]
        rejected += sum(page["rejected"].values())
    require(count == manifest["observations"] and rejected == manifest["rejected"]
            and {p.name for p in absolute.iterdir()} == names | {"reservation.json", "manifest.json"},
            "archive_counts")
    return True


def verify_command():
    source, run = guarded_context()
    claim = os.environ.get("CLAIM_DIR", "")
    match = re.fullmatch(r"research/specialist-sources/(TTD|DSA|TTA)/(\d{4}-\d{2}-\d{2})", claim)
    require(match is not None and match[1] == source, "claim_path_mismatch")
    rel = claim_dir(source, match[2])
    root = Path("state")
    with safe_path(root, rel / "reservation.json").open(encoding="utf-8") as file:
        require(json.load(file).get("run_id") == run, "reservation_mismatch")
    verify(root, rel)


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2 and sys.argv[1] in {"reserve", "collect", "verify"}, "invalid_command")
        if sys.argv[1] == "reserve":
            print(reserve())
        elif sys.argv[1] == "collect":
            collect()
        else:
            verify_command()
    except Exception:
        raise SystemExit(1) from None
