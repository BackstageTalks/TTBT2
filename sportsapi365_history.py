"""Manual, source-only SportsAPI365 archive. No model, publishing, odds or canonical writes."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from sportsapi365_details_guard import detail_claim_present

UTC = dt.timezone.utc
HOST = "table-tennis-api-live-scores-stats-odds-predictions.p.rapidapi.com"
BASE = f"https://{HOST}/msdata/v1/table_tennis/unique-tournament/"
KEYS = ("RAPIDAPI_KEY", "RAPIDAPI_KEY_B", "RAPIDAPI_KEY_BT", "RAPIDAPI_KEY_D",
        "RAPIDAPI_KEY_HBTBT", "RAPIDAPI_KEY_K", "RAPIDAPI_KEY_L",
        "RAPIDAPI_KEY_M", "RAPIDAPI_KEY_TTTBT")
# Only published provider tournament IDs; Setka is deliberately excluded until
# verified by the provider's competition catalog/profile (Russian Liga Pro != Setka).
LEAGUES = {"elite": (57948020, "TT Elite Series", "PL"),
           "czech": (87328107, "Czech Liga Pro", "CZ"),
           "ttcup": (35549173, "TT Cup", "CZ")}
CAP = 50
LIMIT = 100
MAX_BYTES = 8_000_000
MAX_PAGES_PER_DAY = 100
PREFIX = Path("research/sportsapi365-history/v1")
SCHEMA = "sportsapi365-history-v1"


class Stop(Exception):
    """Fixed, counts-only stop reason; never include response, URL or credentials."""


def now():
    return dt.datetime.now(UTC)


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def positive(v):
    return type(v) is int and v > 0


def parse_day(s):
    d = dt.date.fromisoformat(s)
    if d.isoformat() != s:
        raise ValueError("noncanonical date")
    return d


def days(start, end, today):
    if start > end or end >= today or (end-start).days >= 366:
        raise Stop("invalid_historical_window")
    return [start + dt.timedelta(days=i) for i in range((end-start).days+1)]


def url(league, day, page):
    if league not in LEAGUES or not 1 <= page <= MAX_PAGES_PER_DAY:
        raise Stop("invalid_page")
    return BASE + str(LEAGUES[league][0]) + "/events?" + urlencode({
        "status": "finished", "fromDate": day.isoformat(), "toDate": day.isoformat(),
        "limit": LIMIT, "page": page})


def quota_headers(headers):
    """Unknown/malformed/changed quota headers never grant another request."""
    def single(name):
        values=(headers.get_all(name,[]) if hasattr(headers,"get_all")
                else [v for k,v in headers.items() if isinstance(k,str) and k.lower()==name])
        return values[0] if len(values)==1 else None
    limit = single("x-ratelimit-requests-limit")
    remaining = single("x-ratelimit-requests-remaining")
    if (not isinstance(limit,str) or not re.fullmatch(r"[0-9]{1,2}",limit)
            or not 1<=int(limit)<=CAP or not isinstance(remaining, str)
            or not re.fullmatch(r"[0-9]{1,2}", remaining)):
        return None
    n = int(remaining)
    return n if 0 <= n < int(limit) else None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def fetch(league, day, page, key):
    # No retries, redirects, cookies, raw exceptions or query credentials.
    request = Request(url(league, day, page), headers={"X-RapidAPI-Key": key,
                      "X-RapidAPI-Host": HOST, "Accept": "application/json"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            if response.status != 200:
                raise Stop("non_200")
            body = response.read(MAX_BYTES + 1)
            remaining = quota_headers(response.headers)
    except HTTPError as exc:
        # Even 401/403/429 consume the durable reservation. Stop all keys.
        raise Stop("http_" + str(exc.code) if exc.code in (401,403,429) else "http_error") from None
    except (URLError, TimeoutError, OSError):
        raise Stop("transport_error") from None
    if len(body) > MAX_BYTES:
        raise Stop("response_too_large")
    try:
        obj = json.loads(body)
    except (ValueError, UnicodeError):
        raise Stop("invalid_json") from None
    return obj, hashlib.sha256(body).hexdigest(), remaining


def player(team):
    if not isinstance(team, dict) or not positive(team.get("id")):
        return None
    full = team.get("fullName")
    name = full if isinstance(full, str) and full.strip() else team.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 250:
        return None
    return [team["id"], name.strip(), isinstance(full, str) and bool(full.strip())]


def normalize(event, league, day, observed):
    if not isinstance(event, dict) or not positive(event.get("id")):
        return None, "invalid_event_id"
    tid, name, country = LEAGUES[league]
    t = event.get("tournament")
    u = t.get("uniqueTournament") if isinstance(t, dict) else None
    c = u.get("category") if isinstance(u, dict) else None
    if (not isinstance(u, dict) or u.get("id") != tid or u.get("name") != name
            or not isinstance(c, dict) or c.get("alpha2") != country):
        return None, "wrong_tournament"
    if t.get("name") != name or (event.get("tournamentId", tid) != tid):
        return None, "wrong_tournament"
    status = event.get("status")
    if (not isinstance(status, dict) or status.get("type") != "finished"
            or event.get("statusType") != "finished"):
        return None, "not_finished"
    h, a = player(event.get("homeTeam")), player(event.get("awayTeam"))
    if h is None or a is None or h[0] == a[0]:
        return None, "invalid_players"
    ts = event.get("startTimestamp")
    if not positive(ts):
        return None, "invalid_start"
    try:
        start = dt.datetime.fromtimestamp(ts, UTC)
    except (ValueError, OSError, OverflowError):
        return None, "invalid_start"
    if start.date() != day or start >= observed:
        return None, "outside_day"
    hs, aw = event.get("homeScore"), event.get("awayScore")
    if not isinstance(hs,dict) or not isinstance(aw,dict):
        return None, "missing_scores"
    totals = [hs.get("current"), aw.get("current")]
    if any(type(x) is not int for x in totals) or sorted(totals) not in ([0,3],[1,3],[2,3]):
        return None, "invalid_set_tally"
    # Redundant documented tallies may be absent/null, but a contradictory or
    # non-integer value cannot be reconciled by guessing which field is right.
    for block, expected in zip((hs,aw),totals):
        for field in ("display","normaltime"):
            v=block.get(field)
            if v is not None and (type(v) is not int or v!=expected):
                return None, "inconsistent_redundant_tally"
    score=event.get("score")
    if score is not None:
        if not isinstance(score,dict):
            return None, "inconsistent_redundant_tally"
        for field,expected in zip(("home","away"),totals):
            v=score.get(field)
            if v is not None and (type(v) is not int or v!=expected):
                return None, "inconsistent_redundant_tally"
    n = sum(totals)
    fmt=event.get("format")
    if isinstance(fmt,dict) and fmt.get("periodsScored") is not None:
        if type(fmt["periodsScored"]) is not int or fmt["periodsScored"]!=n:
            return None, "inconsistent_redundant_tally"
    points, won = [], [0,0]
    # Check every advertised period, including impossible extra periods.
    allowed = {f"period{i}" for i in range(1,n+1)}
    if any(k.startswith("period") and k not in allowed for s in (hs,aw) for k in s):
        return None, "extra_period"
    for i in range(1,n+1):
        p = [hs.get(f"period{i}"), aw.get(f"period{i}")]
        if (any(type(x) is not int for x in p) or min(p)<0 or 3 in won
                or not (max(p)==11 and min(p)<=9 or max(p)>11 and max(p)-min(p)==2)):
            return None, "invalid_or_missing_points"
        points.append(p)
        won[int(p[1]>p[0])] += 1
    if won != totals:
        return None, "inconsistent_set_tally"
    winner = 1 if totals[0] == 3 else 2
    if ("winnerCode" in event and event["winnerCode"] is not None and
            (type(event["winnerCode"]) is not int or event["winnerCode"] != winner)):
        return None, "inconsistent_winner"
    if "matchWinner" in event and event["matchWinner"] is not None and event["matchWinner"] != ("home" if winner==1 else "away"):
        return None, "inconsistent_winner"
    updated = event.get("sourceUpdatedAt")
    if updated is not None:
        try:
            v = dt.datetime.fromisoformat(updated.replace("Z","+00:00"))
            if v.utcoffset() is None or v > observed:
                raise ValueError()
            updated = v.astimezone(UTC).isoformat()
        except (AttributeError,TypeError,ValueError,OverflowError):
            return None, "invalid_source_update"
    return {"source":"sportsapi365-rapid", "match_id":event["id"], "tournament_id":tid,
            "league":league, "scheduled_utc":start.isoformat(), "home_id":h[0], "away_id":a[0],
            "home_name":h[1], "away_name":a[1], "home_full_name":h[2], "away_full_name":a[2],
            "status":"finished", "sets":totals, "points":points, "source_updated_utc":updated,
            "canonical_ready":False}, None


def signature(row):
    return tuple([row[x] for x in ("tournament_id","scheduled_utc","home_id","away_id")]
                 + [tuple(row["sets"]), tuple(tuple(x) for x in row["points"])])


def page_arithmetic(total,page,length,more,total_pages=None,total_pages_present=False):
    if (type(total) is not int or total<0 or not positive(page) or
            type(length) is not int or not 0<=length<=LIMIT or type(more) is not bool):
        raise Stop("pagination_count_inconsistent")
    expected_pages=(total+LIMIT-1)//LIMIT
    expected_length=max(0,min(LIMIT,total-(page-1)*LIMIT))
    if (length!=expected_length or more!=(page<expected_pages) or page>max(1,expected_pages)
            or (total_pages_present and (type(total_pages) is not int
                or total_pages not in ({expected_pages} if total else {0,1})))):
        raise Stop("pagination_count_inconsistent")


def parse_page(obj, league, day, page, observed, indexed, quarantined):
    if (not isinstance(obj,dict) or obj.get("error") or "items" in obj
            or type(obj.get("page")) is not int or obj["page"]!=page
            or type(obj.get("limit")) is not int or obj["limit"]!=LIMIT
            or type(obj.get("total")) is not int or obj["total"]<0
            or type(obj.get("hasMore")) is not bool or not isinstance(obj.get("events"),list)
            or len(obj["events"])>LIMIT or (obj["hasMore"] and not obj["events"])):
        raise Stop("unexpected_response_envelope")
    page_arithmetic(obj["total"],page,len(obj["events"]),obj["hasMore"],obj.get("totalPages"),"totalPages" in obj)
    counts = Counter({"cards_seen":0})
    seen, conflicts, out = {}, set(), {}
    for event in obj["events"]:
        counts["cards_seen"] += 1
        row, reason = normalize(event, league, day, observed)
        if reason:
            counts[reason] += 1
            counts["rejected_source_cards"] += 1
            continue
        mid = row["match_id"]
        sig = signature(row)
        if mid in quarantined or mid in conflicts:
            counts["previously_quarantined"] += 1
            continue
        previous = seen.get(mid, indexed.get(mid))
        if previous is not None:
            if previous != sig:
                conflicts.add(mid)
                out.pop(mid,None)
                counts["conflicting_native_id"] += 1
            else:
                counts["duplicate_native_id"] += 1
            continue
        seen[mid] = sig
        out[mid] = row
    rows = [out[k] for k in sorted(out)]
    counts["unique_source_rows"] = len(rows)
    counts["set_point_values"] = sum(len(x["points"])*2 for x in rows)
    counts["rows_with_both_full_names"] = sum(x["home_full_name"] and x["away_full_name"] for x in rows)
    counts["rows_with_source_update"] = sum(x["source_updated_utc"] is not None for x in rows)
    # An entire wrong-league/malformed page is not evidence that the window is complete.
    if obj["events"] and all(counts[x]==0 for x in ("unique_source_rows","duplicate_native_id","conflicting_native_id","previously_quarantined")):
        raise Stop("no_valid_source_rows")
    return rows, sorted(conflicts), dict(counts), obj["hasMore"]


def key_accounts(env, confirmed):
    if not isinstance(confirmed,dict) or set(confirmed)-set(KEYS):
        raise Stop("invalid_dashboard_balances")
    result, values = {}, set()
    for alias in KEYS:
        value = env.get(alias, "").strip()
        if not value:
            if alias in confirmed and confirmed[alias] != 0:
                raise Stop("confirmed_key_not_configured")
            continue
        if value in values:
            raise Stop("duplicate_configured_key")
        values.add(value)
        if confirmed and alias not in confirmed:
            continue
        # Empty map means owner attested a hard-stop plan. First request is
        # bounded by one durable reservation; subsequent calls require its header.
        n = confirmed.get(alias,CAP)
        if type(n) is not int or not 0 <= n <= CAP:
            raise Stop("invalid_dashboard_balances")
        # A stable irreversible credential identity in the PRIVATE reservation
        # catches alias changes. Never include secret/fingerprint in output.
        fp = hashlib.sha256(("ttbt-365-history-v1\0"+value).encode()).hexdigest()
        result[alias] = (value,fp,n)
    if not result:
        raise Stop("no_confirmed_keys")
    return result


def page_path(league, day, page):
    return PREFIX/"pages"/league/day.isoformat()/f"page-{page:03}.json"


def receipt_path(today, league, day, page):
    return PREFIX/"reservations"/today.isoformat()/league/day.isoformat()/f"page-{page:03}.json"


def file_obj(root, path):
    return json.loads((root/path).read_bytes())


def private_guard(env):
    expected = {"GITHUB_REPOSITORY":"BackstageTalks/TTBT2", "GITHUB_REF":"refs/heads/main",
        "GITHUB_EVENT_NAME":"workflow_dispatch", "GITHUB_RUN_ATTEMPT":"1",
        "SPORT_SPLIT_ENABLED":"on", "TTBT_SPORTSAPI365_HISTORY_ENABLED":"on",
        "DATA_REPO":"BackstageTalks/TTBT", "CONFIRM_FREE":"true"}
    if any(env.get(k)!=v for k,v in expected.items()) or not env.get("SPORT_DATA_TOKEN"):
        raise Stop("private_guard")


class GitArchive:
    """Pre-call ledger and immutable page result each persisted via exact CAS push."""
    def __init__(self, root, env):
        self.root = root.resolve()
        private_guard(env)
        self.env = {k:v for k,v in env.items() if k not in KEYS}
        self.wrapper = Path(__file__).resolve().parent/"scripts/private-git.sh"
    def git(self,*args,remote=False):
        cmd = ["bash",str(self.wrapper),*args] if remote else ["git",*args]
        try:
            p = subprocess.run(cmd,cwd=self.root,env=self.env,check=True,
                               stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=120)
            return p.stdout.decode().strip()
        except (subprocess.SubprocessError,OSError):
            raise Stop("private_git_failed") from None
    def write(self,path,obj):
        if not path.is_relative_to(PREFIX) or (self.root/path).exists():
            raise Stop("archive_path_exists_or_invalid")
        if self.git("status","--porcelain"):
            raise Stop("private_state_dirty")
        base = self.git("rev-parse","HEAD")
        self.git("fetch","--depth=1","origin","refs/heads/ttbt-state",remote=True)
        if self.git("rev-parse","FETCH_HEAD")!=base:
            raise Stop("private_state_advanced")
        dest = self.root/path
        dest.parent.mkdir(parents=True,exist_ok=True)
        if not dest.resolve().is_relative_to(self.root/PREFIX):
            raise Stop("archive_path_invalid")
        with dest.open("xb") as f:
            f.write(canonical(obj)+b"\n")
        self.git("add","--",str(path))
        if self.git("diff","--cached","--name-only")!=str(path):
            raise Stop("private_stage_scope")
        self.git("commit","-m","Archive bounded SportsAPI365 source evidence")
        head = self.git("rev-parse","HEAD")
        self.git("push","origin","HEAD:ttbt-state",remote=True)
        self.git("fetch","--depth=1","origin","refs/heads/ttbt-state",remote=True)
        if self.git("rev-parse","FETCH_HEAD")!=head:
            raise Stop("private_readback_failed")
        # Validate remote commit's exact content rather than trusting a local write.
        if self.git("show",f"FETCH_HEAD:{path}") != canonical(obj).decode():
            raise Stop("private_readback_failed")


class Inventory:
    def __init__(self, root, today):
        self.root, self.today = root, today
        if detail_claim_present(root,today):
            raise Stop("detail_pilot_reserved_today")
        self.pages, self.index, self.quarantine, self.attempts = {}, {}, set(), []
        for f in sorted((root/PREFIX/"pages").glob("*/*/page-*.json")):
            p = f.relative_to(root)
            obj = file_obj(root,p)
            challenge = Path(obj["receipt_path"])
            if not challenge.is_relative_to(PREFIX/"reservations") or ".." in challenge.parts:
                raise Stop("archive_integrity")
            if (obj.get("schema")!=SCHEMA or obj.get("canonical_ready") is not False
                    or obj.get("rows_sha256")!=digest(obj["rows"])
                    or obj.get("receipt_sha256")!=digest(file_obj(root,challenge))):
                raise Stop("archive_integrity")
            league, day, page = obj["league"],parse_day(obj["day"]),obj["page"]
            if (p!=page_path(league,day,page) or league not in LEAGUES or not positive(page)
                    or type(obj["has_more"]) is not bool or not isinstance(obj["rows"],list)
                    or (obj["remaining"] is not None and (type(obj["remaining"]) is not int or not 0<=obj["remaining"]<CAP))):
                raise Stop("archive_integrity")
            page_arithmetic(obj["reported_total"],page,obj["counts"]["cards_seen"],obj["has_more"],
                            obj.get("reported_total_pages"),"reported_total_pages" in obj)
            receipt=file_obj(root,challenge)
            receipt_day=parse_day(receipt["utc_day"])
            if (challenge!=receipt_path(receipt_day,league,day,page) or receipt.get("league")!=league
                    or receipt.get("day")!=day.isoformat() or receipt.get("page")!=page
                    or receipt.get("schema")!=SCHEMA):
                raise Stop("archive_integrity")
            if (league,day,page) in self.pages:
                raise Stop("archive_integrity")
            self.pages[league,day,page]=obj
            self.quarantine.update(obj["quarantined_ids"])
            for row in obj["rows"]:
                mid=row["match_id"]; sig=signature(row)
                if mid in self.index and self.index[mid]!=sig:
                    self.quarantine.add(mid)
                self.index[mid]=sig
        groups={(l,d) for l,d,n in self.pages}
        for league,day in groups:
            numbers=sorted(n for l,d,n in self.pages if l==league and d==day)
            if numbers!=list(range(1,len(numbers)+1)):
                raise Stop("archive_page_gap")
            for n in numbers[1:]:
                previous=self.pages[league,day,n-1]
                following=self.pages[league,day,n]
                if not previous["has_more"] or previous.get("pagination_issue"):
                    raise Stop("archive_after_terminal_page")
                if previous["reported_total"]!=following["reported_total"] and not following.get("pagination_issue"):
                    raise Stop("archive_unmarked_pagination_drift")
        for f in sorted((root/PREFIX/"reservations"/today.isoformat()).glob("*/*/page-*.json")):
            p=f.relative_to(root)
            r=file_obj(root,p)
            league,day,page=r["league"],parse_day(r["day"]),r["page"]
            if (r.get("schema")!=SCHEMA or r.get("utc_day")!=today.isoformat()
                    or p!=receipt_path(today,league,day,page) or r.get("alias") not in KEYS
                    or not positive(r.get("ordinal"))
                    or not re.fullmatch("[0-9a-f]{64}",r.get("credential_identity",""))):
                raise Stop("reservation_integrity")
            result=self.pages.get((league,day,page))
            if result is None or result["receipt_path"]!=str(p):
                # Any unresolved same-day claim (including timeout/refusal/crash)
                # forbids further calls on ALL credentials until a new UTC day.
                raise Stop("unresolved_same_day_reservation")
            if result["remaining"] is None:
                raise Stop("unknown_quota_header")
            if result.get("pagination_issue"):
                raise Stop("same_day_pagination_integrity_unproven")
            self.attempts.append((r,result))
        self.attempts.sort(key=lambda x:x[0]["ordinal"])
        if [r["ordinal"] for r,p in self.attempts]!=list(range(1,len(self.attempts)+1)):
            raise Stop("reservation_sequence_integrity")
    def available(self, alias, fp, confirmed, used_this_run, first_call_only=False):
        old=[(r,p) for r,p in self.attempts if r["alias"]==alias or r["credential_identity"]==fp]
        if first_call_only and old:
            return 0
        headers=[p["remaining"]-(len(old)-i-1) for i,(r,p) in enumerate(old)]
        return min(CAP-len(old),confirmed-used_this_run,*headers) if headers else min(CAP,confirmed-used_this_run)
    def next_page(self, league, day):
        for page in range(1,MAX_PAGES_PER_DAY+1):
            old=self.pages.get((league,day,page))
            if old is None:
                if any(l==league and d==day and n>page for l,d,n in self.pages):
                    raise Stop("archive_page_gap")
                return page
            if old.get("pagination_issue"):
                raise Stop("pagination_integrity_unproven")
            if not old["has_more"]:
                if any(l==league and d==day and n>page for l,d,n in self.pages):
                    raise Stop("archive_after_terminal_page")
                return None
        raise Stop("page_safety_cap")


def collect(root, writer, league, start, end, max_calls, accounts, fetcher=fetch, clock=now, first_call_only=True):
    today=clock().date()
    if type(max_calls) is not int or not 1<=max_calls<=CAP*len(KEYS):
        raise Stop("invalid_call_cap")
    work=days(start,end,today)
    total=Counter()
    spent=Counter()
    inv=Inventory(root,today)
    for day in work:
        while True:
            page=inv.next_page(league,day)
            if page is None:
                total["pagination_completed_days"]+=1
                break
            if sum(spent.values())>=max_calls:
                return dict(total), "run_cap"
            chosen=next(((alias,v) for alias,v in accounts.items()
                  if inv.available(alias,v[1],v[2],spent[alias],first_call_only)>0),None)
            if chosen is None:
                return dict(total), "confirmed_budget_exhausted"
            alias,(key,fp,balance)=chosen
            before=clock()
            if before.date()!=today or before.hour==23 and before.minute>=58:
                return dict(total), "utc_boundary"
            claim=receipt_path(today,league,day,page)
            r={"schema":SCHEMA,"utc_day":today.isoformat(),"league":league,"day":day.isoformat(),
               "page":page,"alias":alias,"credential_identity":fp,"confirmed_remaining":balance,
               "reserved_utc":before.isoformat(),"ordinal":len(inv.attempts)+1}
            # This must complete remote readback before the network contact.
            writer.write(claim,r)
            after_reserve=clock()
            if (after_reserve.date()!=today or after_reserve-before>dt.timedelta(minutes=2)
                    or after_reserve.hour==23 and after_reserve.minute>=58):
                raise Stop("reservation_too_old")
            spent[alias]+=1; total["attempted"]+=1
            obj,raw_sha,remaining=fetcher(league,day,page,key)
            if type(remaining) is not int or not 0<=remaining<CAP:
                remaining=None
            observed=clock()
            rows,conflicts,counts,more=parse_page(obj,league,day,page,observed,inv.index,inv.quarantine)
            prior=inv.pages.get((league,day,page-1))
            pagination_issue = "pagination_total_changed" if prior and prior["reported_total"]!=obj["total"] else None
            # A fixed single UTC day is the smallest supported interval; stop
            # rather than silently continue if re-pagination shows overlap.
            if any(counts.get(k,0) for k in ("duplicate_native_id","conflicting_native_id","previously_quarantined")):
                pagination_issue = "pagination_overlap"
            result={"schema":SCHEMA,"canonical_ready":False,"league":league,"day":day.isoformat(),
                    "page":page,"observed_utc":observed.isoformat(),"receipt_path":str(claim),
                    "receipt_sha256":digest(r),"raw_body_sha256":raw_sha,"rows_sha256":digest(rows),
                    "remaining":remaining,"has_more":more,"reported_total":obj["total"],
                    "pagination_issue":pagination_issue,"counts":counts,
                    "quarantined_ids":conflicts,"rows":rows}
            if "totalPages" in obj:
                result["reported_total_pages"]=obj["totalPages"]
            writer.write(page_path(league,day,page),result)
            inv.pages[league,day,page]=result
            inv.attempts.append((r,result))
            inv.quarantine.update(conflicts)
            inv.index.update((x["match_id"],signature(x)) for x in rows)
            total.update(counts)
            if remaining is None:
                raise Stop("unknown_quota_header")
            if pagination_issue:
                raise Stop(pagination_issue)
    return dict(total),"window_complete"


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--league",required=True,choices=LEAGUES)
    parser.add_argument("--date-from",required=True,type=parse_day)
    parser.add_argument("--date-to",required=True,type=parse_day)
    parser.add_argument("--max-calls",type=int,default=1)
    parser.add_argument("--perform",action="store_true")
    parser.add_argument("--allow-followups",action="store_true",help="permit further requests only within proven quota headers")
    args=parser.parse_args()
    try:
        work=days(args.date_from,args.date_to,now().date())
        if not 1<=args.max_calls<=450:
            raise Stop("invalid_call_cap")
        if not args.perform:
            print(json.dumps({"state":"dry_run","days":len(work),"max_calls":args.max_calls}))
            return
        private_guard(os.environ)
        confirmed=json.loads(os.environ.get("CONFIRMED_REMAINING","{}"))
        if confirmed and os.environ.get("CONFIRMED_UTC_DAY")!=now().date().isoformat():
            raise Stop("stale_dashboard_confirmation")
        accounts=key_accounts(os.environ,confirmed)
        root=Path("state").resolve()
        writer=GitArchive(root,os.environ)
        counts,reason=collect(root,writer,args.league,args.date_from,args.date_to,args.max_calls,accounts,first_call_only=not args.allow_followups)
        print(json.dumps({"state":reason,"counts":counts},sort_keys=True))
    except (Stop,ValueError,KeyError,TypeError,OSError):
        # No raw response, credentials, exception text or paths in Actions.
        parser.exit(1,"Archive stopped safely; inspect private reservation/page evidence.\n")


if __name__=="__main__":
    main()
