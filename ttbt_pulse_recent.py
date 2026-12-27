"""Bounded incremental TT-only Pulse results research. Never publishes picks or writes TDB."""
import datetime as dt
import gzip
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

UTC = dt.timezone.utc
BOOKS = ("fortuna-sk", "nike-sk", "tipsport")
MAX_CALLS = 500
MONTH_RESEARCH_CAP = 60_000  # existing TT archive policy, not provider remaining
GAP = 1.5
MAX_BODY = 64 * 1024 * 1024
RESEARCH = Path("research/pulse-recent")
# Book result contracts: https://pulsescore.net/fortuna-sk-api,
# https://pulsescore.net/nike-sk-api, https://pulsescore.net/tipsport-api.
# The historical archive's completed cursors are not reset.

class Stop(Exception):
    pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def now_utc():
    return dt.datetime.now(UTC)

def whole(value, lo=0, hi=2**53):
    if type(value) is int:
        n = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value):
        n = int(value)
    else:
        raise Stop("invalid_integer")
    if not lo <= n <= hi:
        raise Stop("invalid_integer")
    return n

def date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise Stop("invalid_date")
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise Stop("invalid_date") from None

def timestamp(value):
    if not isinstance(value, str):
        raise Stop("invalid_kickoff")
    try:
        t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if t.utcoffset() is None:
            raise ValueError
        return t.astimezone(UTC)
    except ValueError:
        raise Stop("invalid_kickoff") from None

def run_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d{0,19}", value):
        raise Stop("invalid_run_id")
    return value

def range_args(book, start, end, cap, now):
    if book not in BOOKS:
        raise Stop("book_not_approved")
    start, end = date(start), date(end)
    if not now.date() - dt.timedelta(days=7) <= start <= end <= now.date():
        raise Stop("date_window_outside_recent_week")
    cap = whole(cap, 1, MAX_CALLS)
    return start, end, cap

def encoded(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()

def write_once(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())

def reserve(state, rid, book, start, end, cap, confirmed, now):
    start, end, cap = range_args(book, start, end, cap, now)
    return reserve_work(state, rid, dict(mode="recent", book=book, from_date=start.isoformat(),
                                        to_date=end.isoformat()), cap, confirmed, now)

def reserve_legacy(state, rid, books, cap, confirmed, now):
    from ttbt_pulse_archive import BOOKS as LEGACY_BOOKS
    if not books or len(books) != len(set(books)) or set(books)-set(LEGACY_BOOKS):
        raise Stop("book_not_approved")
    return reserve_work(state, rid, dict(mode="legacy", books=books), whole(cap, 1, MAX_CALLS),
                        confirmed, now)

def reserve_work(state, rid, scope, cap, confirmed, now):
    """Charge the full worst-case batch before any key or network request exists."""
    rid = run_id(rid)
    if confirmed != "true":
        raise Stop("plan_confirmation_required")
    root = state / RESEARCH
    path = root / rid / "reservation.json"
    if path.parent.exists():
        raise Stop("already_reserved")
    month = now.strftime("%Y-%m")
    # The existing private archive is mandatory; a missing/invalid ledger is not zero.
    old = json.loads((state / "pulse-archive/state.json").read_text())
    if not isinstance(old.get("used"), dict):
        raise Stop("unknown_archive_ledger")
    # A missing month is valid only when there was a prior real archive ledger.
    if not old["used"]:
        raise Stop("unknown_archive_ledger")
    for label, amount in old["used"].items():
        if not isinstance(label, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", label):
            raise Stop("unknown_archive_ledger")
        whole(amount, 0, MONTH_RESEARCH_CAP)
    legacy = whole(old["used"].get(month, 0), 0, MONTH_RESEARCH_CAP)
    prior = 0
    if root.exists():
        for directory in sorted(root.iterdir()):
            if not directory.is_dir() or directory.is_symlink():
                raise Stop("unknown_research_ledger")
            other = json.loads((directory / "reservation.json").read_text())
            if (other.get("schema") != 1 or other.get("run_id") != run_id(directory.name)
                    or other.get("mode") not in ("recent", "legacy")):
                raise Stop("unknown_research_ledger")
            if other["mode"] == "recent" and other.get("book") not in BOOKS:
                raise Stop("unknown_research_ledger")
            if other["mode"] == "legacy":
                from ttbt_pulse_archive import BOOKS as LEGACY_BOOKS
                b = other.get("books")
                if not isinstance(b, list) or not b or len(b) != len(set(b)) or set(b)-set(LEGACY_BOOKS):
                    raise Stop("unknown_research_ledger")
            when = timestamp(other.get("reserved_at"))
            if other.get("month") != when.strftime("%Y-%m"):
                raise Stop("unknown_research_ledger")
            n = whole(other.get("max_calls"), 1, MAX_CALLS)
            if when.strftime("%Y-%m") == month:
                prior += n
    if legacy + prior + cap > MONTH_RESEARCH_CAP:
        raise Stop("research_monthly_cap")
    record = dict(schema=1, run_id=rid, max_calls=cap, reserved_at=now.isoformat(),
                  month=month, plan_confirmed=True, legacy_calls=legacy,
                  earlier_reserved_calls=prior, source="pulse_tt_research", **scope)
    write_once(path, encoded(record) + b"\n")
    return record

def valid_key(key):
    if not isinstance(key, str) or not key or key.strip() != key or any(c in key for c in "\r\n"):
        raise Stop("missing_tt_key")

def fetch(book, page, key):
    valid_key(key)
    if book not in BOOKS:
        raise Stop("book_not_approved")
    page = whole(page, 1, MAX_CALLS)
    url = f"https://api.pulsescore.net/api/{book}/results?sport=table-tennis&final=true&limit=30&page={page}"
    req = Request(url, headers={"X-Secret": key, "Accept": "application/json",
                               "Accept-Encoding": "gzip", "User-Agent": "TTBT/1.0"})
    try:
        with build_opener(NoRedirect).open(req, timeout=40) as reply:
            if reply.status != 200:
                raise Stop("unexpected_http_status")
            raw = reply.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise Stop("response_too_large")
            if raw[:2] == b"\x1f\x8b":
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as z:
                    raw = z.read(MAX_BODY + 1)
                if len(raw) > MAX_BODY:
                    raise Stop("response_too_large")
            hdr = {k.lower(): v for k, v in reply.headers.items()}
        return json.loads(raw), hdr
    except HTTPError as exc:
        # Never retry, redirect, swap key, or retain an HTTP error body.
        raise Stop("http_" + str(exc.code)) from None
    except Stop:
        raise
    except Exception:
        raise Stop("transport_or_json") from None

def validate_rate(headers):
    # These are request-rate headers, NOT account usage or remaining monthly credits.
    limit = whole(headers.get("x-ratelimit-limit"), 1, 100000)
    whole(headers.get("x-ratelimit-remaining"), 0, limit)
    reset = headers.get("x-ratelimit-reset")
    # Documented reset is numeric; do not make up a quota if the schema changes.
    whole(reset, 0, 10**15)

def validate_page(body, number):
    if not isinstance(body, dict) or type(body.get("hasNextPage")) is not bool:
        raise Stop("invalid_page")
    if whole(body.get("page"), 1, MAX_CALLS) != number:
        raise Stop("unexpected_page_number")
    rows = body.get("results")
    if not isinstance(rows, list) or len(rows) > 30 or (not rows and body["hasNextPage"]):
        raise Stop("invalid_page_rows")
    if "sport" in body and body["sport"] not in ("table-tennis", "table_tennis"):
        raise Stop("unexpected_sport")
    return rows, body["hasNextPage"]

class Held(Exception):
    """Recognizable source row with conflicting or administrative terminal evidence."""
    def __init__(self, reason, kickoff, ident, record):
        super().__init__(reason)
        self.reason, self.kickoff, self.ident, self.record = reason, kickoff, ident, record

def marker(value):
    import unicodedata
    if not isinstance(value, str):
        return ""
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(c)).strip()

ADMIN_MARKERS = ("void", "retir", "walkover", "w/o", "w.o.", "cancel", "abandon", "forfeit", "disqual",
                 "postpon", "skrec", "kontum", "zrus", "odloz", "storno", "withdraw", "suspend",
                 "no contest", "unresolved", "delisted", "unplayed", "interrupted")
NORMAL_TERMINAL = {"finished", "ended", "final", "completed", "ukonceno"}
NORMAL_REASONS = {"status", "board-ended"}
TARGET_LEAGUES = ("elite series", "tt elite", "liga pro", "tt cup", "setka cup", "ligapro", "ttcup", "setkacup", "ttelite")

def inactive_flag(value):
    return value is None or value is False

def target_best_of_five(league):
    normalized = re.sub(r"[^a-z0-9]+"," ",marker(league)).strip()
    return any(s in normalized for s in TARGET_LEAGUES)

def administrative(value):
    v = marker(value)
    return any(s in v for s in ADMIN_MARKERS)

def safe_native_marker(value):
    """Keep recognized native status/reason verbatim; redact arbitrary marker text."""
    if value is None:
        return None
    if not isinstance(value, str):
        return "unknown_type"
    v = marker(value)
    if v in NORMAL_TERMINAL | NORMAL_REASONS or re.fullmatch(r"[1-7]\. set", v):
        return value
    if v.startswith("skrec"):
        return "Skreč"
    if administrative(value):
        # Do not keep a free-text retirement reason (it may contain a name).
        if v in ("void", "retired", "retirement", "cancelled", "canceled", "walkover", "forfeit",
                 "postponed", "abandoned", "disqualified", "delisted", "unresolved", "suspended"):
            return value
        return "administrative"
    return "unknown_marker"

def safe_terminal(row, settlement, clock):
    # Minimal native terminal provenance: no market/odds, free text, URLs, or nested grades.
    native = {"settlement":{}, "matchClock":{}}
    target = native["settlement"]
    for k in ("final", "inPlay", "finalAtEstimated", "ended", "delisted", "finalScoreUnconfirmed", "endUnproven", "scoreStale"):
        if type(settlement.get(k)) is bool:
            target[k] = settlement[k]
    for k in ("state", "reason", "endedHow", "status"):
        if k in settlement:
            target[k] = safe_native_marker(settlement[k])
    source = settlement.get("source")
    if isinstance(source, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,48}", source):
        target["source"] = source
    for k in ("finalAt", "finishedAt", "decidedAt", "postponedAt", "rescheduledTo", "scrapedAt"):
        if k in settlement:
            try: target[k] = timestamp(settlement[k]).isoformat()
            except Stop: target[k] = "unknown_timestamp"
    if isinstance(clock, dict):
        if "periodId" in clock:
            v = clock["periodId"]
            native["matchClock"]["periodId"] = v if isinstance(v,str) and re.fullmatch(r"[A-Z_0-9]{1,24}",v) else "unknown_marker"
        if type(clock.get("running")) is bool:
            native["matchClock"]["running"] = clock["running"]
    for k in ("live","ended","delisted","finalScoreUnconfirmed","endUnproven","scoreStale"):
        if k in row:
            native[k] = row[k] if type(row[k]) is bool else "unknown_marker"
    for k in ("status", "statusName", "state", "reason", "endedHow"):
        if k in row:
            native[k] = safe_native_marker(row[k])
    more = row.get("moreInfo")
    if isinstance(more, dict):
        m = {}
        for k in ("status", "state", "reason", "endedHow"):
            if k in more:
                m[k] = safe_native_marker(more[k])
        if "statusName" in more:
            m["statusName"] = safe_native_marker(more["statusName"])
        for k in ("ended", "delisted", "finalScoreUnconfirmed", "endUnproven", "scoreStale"):
            if k in more:
                m[k] = more[k] if type(more[k]) is bool else "unknown_marker"
        if "resultFinal" in more:
            v = more["resultFinal"]
            m["resultFinal"] = v if isinstance(v, str) and re.fullmatch(r"\d{1,2}:\d{1,2}", v) else "unknown_marker"
        if m:
            native["moreInfo"] = m
    return native

def score_evidence(row):
    score = row.get("score")
    if not isinstance(score, dict):
        return {}
    out = {}
    for k in ("home", "away"):
        try: out[k] = whole(score.get(k), 0, 200)
        except Stop: pass
    return out

def point_evidence(period, labels=False):
    if not isinstance(period, dict):
        return {"invalid_sets": True}
    p = {}
    for k in ("home", "away"):
        values = period.get(k)
        if isinstance(values,list) and len(values) <= 15:
            try: p[k] = [whole(v, 0, 200) for v in values]
            except Stop: p[k+"_invalid"] = True
        elif k in period:
            p[k+"_invalid"] = True
    if labels:
        for k in ("labels", "text"):
            values = period.get(k)
            if isinstance(values,list) and len(values) <= 15 and all(isinstance(v,str) and len(v)<=32 for v in values):
                p[k] = values
    # Native optional serve flag is kept as source observation only, never inferred.
    if type(period.get("homeServe")) is bool:
        p["homeServe"] = period["homeServe"]
    return p

def period_evidence(row):
    period = row.get("periodScores")
    return point_evidence(period, labels=True) if period is not None else {}

def statistics_evidence(row):
    stats = row.get("statistics")
    if not isinstance(stats,dict) or stats.get("sets") is None:
        return {}
    return point_evidence(stats["sets"])

def has_point_evidence(p):
    return bool(p.get("home") or p.get("away") or p.get("home_invalid") or p.get("away_invalid") or p.get("invalid_sets"))

def valid_points(p, pair):
    h,a = p.get("home"),p.get("away")
    if p.get("home_invalid") or p.get("away_invalid") or p.get("invalid_sets"):
        return False
    if not isinstance(h,list) or not isinstance(a,list) or len(h) != len(a) or len(h) != pair["home"]+pair["away"]:
        return False
    for x,y in zip(h,a):
        if max(x,y)<11 or abs(x-y)<2 or (max(x,y)>11 and abs(x-y)!=2):
            return False
    tally = (sum(x>y for x,y in zip(h,a)),sum(y>x for x,y in zip(h,a)))
    # The match ends with the deciding set, never with an appended losing set.
    deciding_side = h[-1]>a[-1]
    return tally == (pair["home"],pair["away"]) and deciding_side == (pair["home"]>pair["away"])

def observed(row, captured):
    if not isinstance(row, dict) or row.get("sport") not in ("table-tennis", "table_tennis"):
        raise Stop("unexpected_sport")
    kickoff = timestamp(row.get("startTime"))
    if kickoff > captured:
        raise Stop("future_result")
    ident = row.get("eventId")
    if type(ident) not in (str, int) or not str(ident).strip() or len(str(ident)) > 200:
        raise Stop("missing_event_id")
    if any(not isinstance(row.get(k), str) or not row[k].strip() for k in ("home", "away", "league")):
        raise Stop("missing_identity")
    settlement = row.get("settlement")
    if not isinstance(settlement, dict) or settlement.get("final") is not True:
        raise Stop("not_explicitly_final")
    clock = row.get("matchClock")
    native = safe_terminal(row, settlement, clock)
    pair, periods, stats_sets = score_evidence(row), period_evidence(row), statistics_evidence(row)
    base = dict(eventId=str(ident), sport="table-tennis", startTime=kickoff.isoformat(),
                home=row["home"], away=row["away"], league=row["league"], **native)
    for k in ("country", "betradarId"):
        v = row.get(k)
        if type(v) in (str,int):
            base[k] = v

    def hold(reason):
        r = dict(base, heldReason=reason)
        if pair:
            r["score"] = pair
        if periods:
            r["periodScores"] = periods
        if stats_sets:
            r["statistics"] = {"sets": stats_sets}
        raise Held(reason, kickoff, str(ident), r)

    more = row.get("moreInfo") if isinstance(row.get("moreInfo"),dict) else {}
    for source in (settlement, row, more, clock if isinstance(clock,dict) else {}):
        if any(administrative(source.get(k)) for k in ("state","status","statusName","reason","endedHow","period","periodId")):
            hold("administrative_terminal_marker")
    if settlement.get("state") != "final":
        hold("native_state_not_final")
    if settlement.get("reason") not in (None, "status", "board-ended"):
        hold("unrecognized_terminal_reason")
    if settlement.get("endedHow") is not None or any(source.get("endedHow") is not None for source in (row,more)):
        hold("unrecognized_ended_how")
    if any(source.get(k) is not None and marker(source.get(k)) not in NORMAL_TERMINAL
           for source in (row,) for k in ("state","status","statusName")):
        hold("unrecognized_terminal_status")
    if row.get("reason") is not None and marker(row.get("reason")) not in NORMAL_REASONS:
        hold("unrecognized_terminal_reason")
    if any(settlement.get(k) is not None for k in ("postponedAt","rescheduledTo")):
        hold("administrative_schedule_marker")
    if not inactive_flag(row.get("live")) or settlement.get("inPlay") is not False:
        hold("live_terminal_conflict")
    if not isinstance(clock,dict) or clock.get("periodId") != "ENDED" or clock.get("running") is not False:
        hold("not_explicitly_ended")
    if any((source.get("ended") is not None and source["ended"] is not True) or any(
            not inactive_flag(source.get(k)) for k in ("delisted","finalScoreUnconfirmed","endUnproven","scoreStale"))
            for source in (row,settlement,more)):
        hold("unconfirmed_terminal_score")
    if settlement.get("status") is not None and marker(settlement["status"]) not in NORMAL_TERMINAL:
        hold("unrecognized_terminal_status")
    if more.get("state") is not None and marker(more.get("state")) not in NORMAL_TERMINAL:
        hold("unrecognized_terminal_status")
    if more.get("reason") is not None and marker(more.get("reason")) not in NORMAL_REASONS:
        hold("unrecognized_terminal_reason")
    for k in ("status","statusName"):
        v = more.get(k)
        if v is not None and marker(v) not in NORMAL_TERMINAL:
            if not re.fullmatch(r"[1-7]\. set",marker(v)) or more.get("resultFinal") is None:
                hold("unrecognized_terminal_status")
    if len(pair) != 2:
        hold("missing_score")
    h,a = pair["home"],pair["away"]
    if h==a or max(h,a) not in (3,4) or min(h,a)>=max(h,a):
        hold("invalid_final_set_score")
    if more.get("resultFinal") is not None and more["resultFinal"] != f"{h}:{a}":
        hold("conflicting_native_final_score")
    has_periods, has_stats = has_point_evidence(periods), has_point_evidence(stats_sets)
    if max(h,a)==4 and target_best_of_five(row["league"]):
        hold("target_best_of_five")
    # Two distinct native point channels: even individually legal arrays are not
    # interchangeable when they disagree. Preserve both in a held receipt.
    if has_periods and has_stats and any(periods.get(k) != stats_sets.get(k) for k in ("home","away")):
        hold("conflicting_period_sources")
    if has_periods and not valid_points(periods,pair):
        hold("inconsistent_period_scores")
    if has_stats and not valid_points(stats_sets,pair):
        hold("inconsistent_statistics_sets")
    if max(h,a)==4 and not (has_periods or has_stats):
        hold("best_of_seven_unproven")
    out = dict(base, score=pair)
    if has_periods:
        out["periodScores"] = periods
    if stats_sets:
        # Keep the second native source separate; never fabricate periodScores
        # from a stats-only row, even when it agrees with the explicit final tally.
        out["statistics"] = {"sets": stats_sets}
    return kickoff, str(ident), out

def claim(state, rid, mode, begun):
    rid = run_id(rid)
    directory = state / RESEARCH / rid
    if not (directory / "reservation.json").is_file() or (directory / "started.json").exists():
        raise Stop("missing_or_used_reservation")
    receipt = json.loads((directory / "reservation.json").read_text())
    if receipt.get("schema") != 1 or receipt.get("run_id") != rid or receipt.get("mode") != mode or receipt.get("plan_confirmed") is not True:
        raise Stop("invalid_reservation")
    reserved_at = timestamp(receipt.get("reserved_at"))
    if receipt.get("month") != begun.strftime("%Y-%m") or not dt.timedelta(0) <= begun - reserved_at <= dt.timedelta(minutes=3):
        raise Stop("stale_reservation")
    whole(receipt.get("max_calls"), 1, MAX_CALLS)
    write_once(directory / "started.json", encoded(dict(started_at=begun.isoformat())) + b"\n")
    return directory, receipt

def capture(state, rid, key, get=fetch, pause=time.sleep, tick=time.monotonic, clock=now_utc):
    valid_key(key)
    begun = clock()
    directory, receipt = claim(state, rid, "recent", begun)
    start, end, max_calls = range_args(receipt["book"], receipt["from_date"], receipt["to_date"],
                                       receipt["max_calls"], begun)
    calls = kept = no_score = duplicates = held_count = 0
    held_by_reason = {}
    seen = {}
    last_day = None
    last_call = None
    old_pages = 0
    status = "budget_exhausted"
    try:
        for page in range(1, max_calls + 1):
            if last_call is not None:
                pause(max(0, GAP - (tick() - last_call)))
            if clock().strftime("%Y-%m") != receipt["month"]:
                raise Stop("month_changed")
            # Full batch was charged and run identity persisted before this point.
            last_call = tick()
            calls += 1
            body, headers = get(receipt["book"], page, key)
            validate_rate(headers)
            rows, more = validate_page(body, page)
            captured = clock()
            matched, held_rows = [], []
            all_older = bool(rows)
            for row in rows:
                reason = None
                try:
                    kickoff, event_id, item = observed(row, captured)
                except Held as exc:
                    kickoff, event_id, item = exc.kickoff, exc.ident, exc.record
                    reason = exc.reason
                day = kickoff.date()
                # Provider newest-first is checked at date granularity, not assumed for completeness.
                if last_day is not None and day > last_day:
                    raise Stop("date_order_changed")
                last_day = day
                all_older &= day < start
                if not start <= day <= end:
                    continue
                previous = seen.get(event_id)
                if previous is not None:
                    if previous != item:
                        raise Stop("conflicting_repeat")
                    duplicates += 1
                    continue
                seen[event_id] = item
                if reason:
                    held_rows.append(item)
                else:
                    matched.append(item)
            if matched:
                payload = dict(schema=1, source="pulse_tt_results", book=receipt["book"], page=page,
                               observed_at=captured.isoformat(), rows=matched)
                write_once(directory / "pages" / f"{page:04d}.json.gz", gzip.compress(encoded(payload), mtime=0))
                kept += len(matched)
            if held_rows:
                payload = dict(schema=1, source="pulse_tt_results_held", book=receipt["book"], page=page,
                               observed_at=captured.isoformat(), rows=held_rows)
                write_once(directory / "held" / f"{page:04d}.json.gz", gzip.compress(encoded(payload), mtime=0))
                held_count += len(held_rows)
                for item in held_rows:
                    reason = item["heldReason"]
                    held_by_reason[reason] = held_by_reason.get(reason, 0) + 1
                    no_score += reason == "missing_score"
            old_pages = old_pages + 1 if all_older else 0
            if not more:
                status = "last_page_observed"
                break
            if old_pages >= 2:
                status = "older_overlap_observed"
                break
    except Stop as exc:
        status = str(exc)
    except Exception:
        status = "unknown_failure"
    report = dict(status=status, calls=calls, kept=kept, duplicates=duplicates, no_score=no_score, held=held_count,
                  held_by_reason=held_by_reason, complete_proof=False, finished_at=clock().isoformat())
    write_once(directory / "report.json", encoded(report) + b"\n")
    return report

def cli():
    try:
        if sys.argv[1:] == ["reserve"]:
            r = reserve(Path("state"), os.environ["GITHUB_RUN_ID"], os.environ["BOOK"],
                        os.environ["FROM_DATE"], os.environ["TO_DATE"], os.environ["MAX_CALLS"],
                        os.environ["CONFIRM_PRO"], now_utc())
            print("status=reserved count=" + str(r["max_calls"]))
            return 0
        if sys.argv[1:] == ["reserve-legacy"]:
            from ttbt_pulse_archive import BOOKS as LEGACY_BOOKS
            books = os.environ.get("BOOKS", "")
            selected = books.split(",") if books else list(LEGACY_BOOKS)
            r = reserve_legacy(Path("state"), os.environ["GITHUB_RUN_ID"], selected,
                               os.environ["MAX_CALLS"], os.environ["CONFIRM_PRO"], now_utc())
            print("status=reserved count=" + str(r["max_calls"]))
            return 0
        if sys.argv[1:] == ["collect"]:
            r = capture(Path("state"), os.environ["GITHUB_RUN_ID"], os.environ.get("PULSE_PRO", "").strip())
            print("status=" + r["status"] + " calls=" + str(r["calls"]) + " count=" + str(r["kept"]) + " held=" + str(r["held"]))
            return 0 if r["status"] in ("last_page_observed", "older_overlap_observed", "budget_exhausted") else 1
    except Stop as exc:
        print("status=" + str(exc))
    except Exception:
        print("status=unexpected_failure")
    return 1

if __name__ == "__main__":
    sys.exit(cli())
