"""Isolated SAP V2 identity/detail proof; never updates live TDB, models or offers."""
import csv
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

BASE = "https://api.sportsapipro.com/v2/table-tennis"
DATES = ("2026-07-01", "2026-08-15", "2026-09-30")
LEAGUES = ("Czech Liga Pro", "Setka Cup", "TT Cup")
COUNTS = ((158, 362, 84), (186, 371, 132), (184, 373, 129))
ARCHIVE = Path("research/tdb-apish-other-three/v1/matches.csv.gz")
ARCHIVE_SHA = "82a86c4b64652bfb60fe52bdd6a3826c5acdcfef131d5809b7b6ef6e102e7dde"
RAW_SHA = ("3a689b7f843fec2ac457cbfad2145aad60c5d6ed",
           "d00ea45a8cd84657af7bf03cd7d2dde46551ac8d",
           "b82ed220ca32ae406a9c5b4f46152281a6e790a0")
PREFIX = Path("research/sap-tt/v1")
RECEIPT = PREFIX / "identity-pilot-2026q3/reservation.json"
RESULT = PREFIX / "identity-pilot-2026q3/source-proof.json"
CAP, DAILY_LIMIT, MAX_PAGES, MAX_DETAIL_MATCHES = 19, 100, 6, 6
APPROVAL = "SAP TT V2 19 ATTEMPTS"
STATUS = "/status"
SAP_BRANCH = "sap-tt-research"


def statistics_route(path):
    return re.fullmatch(r"/api/match/[1-9][0-9]*/statistics", path) is not None


class Stop(Exception):
    """Fixed diagnostic codes only; don't log provider payloads."""


def need(value, reason="validation_failed"):
    if not value:
        raise Stop(reason)


def number(x):
    return type(x) is int and x >= 0


def positive(x):
    return number(x) and x > 0


def obj(x):
    return x if isinstance(x, dict) else {}


def sha(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def utc(x):
    d = datetime.fromisoformat(x.replace("Z", "+00:00"))
    need(d.tzinfo is not None)
    return d.astimezone(timezone.utc)


def utc_reset(value, now):
    d = utc(value)
    need(d == datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), timezone.utc),
         "reset_mismatch")
    need((d-now).total_seconds() > 900, "reset_too_close")
    return d


def normalize_name(value):
    need(isinstance(value, str))
    name = " ".join(unicodedata.normalize("NFC", value).casefold().split())
    # No initials, no accent removal/fuzzy substitutions or reordering.
    parts = name.split()
    need(len(parts) >= 2 and all(sum(ch.isalpha() for ch in p) >= 2 for p in parts),
         "name_not_full")
    return name


def valid_scores(score, points):
    return (len(score) == 2 and all(number(x) for x in score)
            and max(score) in (3, 4) and min(score) < max(score)
            and len(points) == sum(score)
            and all(len(p) == 2 and all(number(x) for x in p)
                    and max(p) >= 11 and abs(p[0]-p[1]) >= 2
                    and (max(p) == 11 or abs(p[0]-p[1]) == 2) for p in points)
            and [sum(p[0] > p[1] for p in points), sum(p[1] > p[0] for p in points)] == list(score))


def signature(league, stamp, names, score, points):
    need(league in LEAGUES and valid_scores(score, points))
    names = tuple(normalize_name(n) for n in names)
    need(names[0] != names[1])
    swapped = names[0] > names[1]
    if swapped:
        names, score, points = names[::-1], score[::-1], [p[::-1] for p in points]
    return (league, stamp, names, tuple(score), tuple(tuple(p) for p in points)), swapped


def read_original(root):
    data = (root / ARCHIVE).read_bytes()
    need(hashlib.sha256(data).hexdigest() == ARCHIVE_SHA, "archive_sha_mismatch")
    raw = {}
    for d, expected in zip(DATES, RAW_SHA):
        b = (root / "elite/apish/days" / (d + ".json.gz")).read_bytes()
        need(hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest() == expected, "raw_sha_mismatch")
        rows = json.loads(gzip.decompress(b))
        need(isinstance(rows, list) and all(isinstance(r, list) and len(r) == 8 for r in rows))
        need(len({r[0] for r in rows}) == len(rows))
        raw[d] = {r[0]:r for r in rows}
    out = {d:{} for d in DATES}
    with gzip.open(root / ARCHIVE, "rt", encoding="utf-8", newline="") as stream:
        for r in csv.DictReader(stream):
            d = r["scheduled_utc"][:10]
            if d not in out:
                continue
            need(r["source_identity_scope"] == "apish_native" and r["canonical_ready"] == "false"
                 and r["player_ids_present"] == "false" and not r["source_home_id"] and not r["source_away_id"])
            mid = int(r["source_match_id"])
            need(mid not in out[d] and r["source_git_blob"] == RAW_SHA[DATES.index(d)])
            original = raw[d][mid]
            score = [int(r["sets_home"]), int(r["sets_away"])]
            points = [[int(v) for v in x.split("-")] for x in r["set_scores"].split()]
            need(original[2:4] == [r["home_name"],r["away_name"]] and utc(original[1]) == utc(r["scheduled_utc"])
                 and original[4:8] == [r["source_league"],"finished",score,points])
            need(valid_scores(score, points))
            out[d][mid] = (r["league"], original)
    for d, counts in zip(DATES, COUNTS):
        need(Counter(r[0] for r in out[d].values()) == dict(zip(LEAGUES,counts)))
    return out


def league_of(event):
    t = obj(event.get("tournament"))
    u = obj(t.get("uniqueTournament"))
    names = [x.casefold().strip() for x in (u.get("name"), t.get("name")) if isinstance(x,str)]
    cats = " ".join(x.casefold() for x in (obj(t.get("category")).get("name"),
                        obj(u.get("category")).get("name")) if isinstance(x,str))
    named = {l for l in LEAGUES if l.casefold() in names}
    if "liga pro" in names and ("czech" in cats or "czechia" in cats):
        named.add("Czech Liga Pro")
    return next(iter(named)) if len(named) == 1 else None


def parse_event(event, day):
    league = league_of(event)
    need(league in LEAGUES and obj(event.get("status")).get("type") == "finished")
    event_id = event.get("id")
    timestamp = event.get("startTimestamp")
    tournament = obj(event.get("tournament"))
    tournament_id = obj(tournament.get("uniqueTournament")).get("id")
    need(positive(event_id) and positive(timestamp) and positive(tournament_id))
    stamp = datetime.fromtimestamp(timestamp, timezone.utc)
    need(stamp.date().isoformat() == day)
    teams = [obj(event.get(s+"Team")) for s in ("home","away")]
    ids = tuple(t.get("id") for t in teams)
    need(all(positive(i) for i in ids) and ids[0] != ids[1])
    scores = [obj(event.get(s+"Score")) for s in ("home","away")]
    current = [s.get("current") for s in scores]
    need(all(number(v) for v in current) and sum(current) <= 7)
    points = [[s.get(f"period{i}") for s in scores] for i in range(1, sum(current)+1)]
    need(sum(current) <= 7 and all(s.get(f"period{i}") is None for s in scores
                                 for i in range(sum(current)+1,8)))
    sig, swapped = signature(league, stamp, [t.get("name") for t in teams], current, points)
    return {"id":event_id, "tournament":tournament_id, "ids":ids, "signature":sig,
            "swapped":swapped, "league":league, "day":day,
            "points":points, "event_sha":sha(event)}


def join(originals, pages):
    """Reciprocal unique exact event proof. No global player crosswalk."""
    archived, candidates = defaultdict(list), defaultdict(list)
    counters = {l:Counter() for l in LEAGUES}
    parsed, all_ids = {}, Counter()
    for day, rows in pages.items():
        for event in rows:
            if isinstance(event,dict) and positive(event.get("id")):
                all_ids[event["id"]] += 1
            if league_of(obj(event)) not in LEAGUES:
                continue
            league = league_of(event)
            counters[league]["sap_rows"] += 1
            try:
                item = parse_event(event, day)
            except (Stop, ValueError, OverflowError, TypeError):
                counters[league]["sap_unusable"] += 1
                continue
            candidates[item["signature"]].append(item)
            parsed[item["id"]] = item
    for day, rows in originals.items():
        for mid,(league,row) in rows.items():
            counters[league]["archive_rows"] += 1
            try:
                sig,rev = signature(league,utc(row[1]),row[2:4],row[6],row[7])
            except (Stop, ValueError):
                counters[league]["held"] += 1
                continue
            archived[sig].append((mid,rev,row))
    proof = []
    for sig, refs in archived.items():
        league = sig[0]
        hits = candidates.get(sig,[])
        if not hits:
            counters[league]["missing"] += len(refs)
            continue
        if len(refs) != 1 or len(hits) != 1 or all_ids[hits[0]["id"]] != 1:
            counters[league]["held"] += len(refs)
            continue
        mid,rev,row = refs[0]
        hit = hits[0]
        # An equal numeric ID is not a shared namespace: if it appears with a
        # different tuple, quarantine this observation instead of guessing.
        if all_ids[mid] and (mid not in parsed or parsed[mid]["signature"] != sig or all_ids[mid] != 1):
            counters[league]["held"] += 1
            counters[league]["numeric_id_conflict"] += 1
            continue
        reversed_sides = rev != hit["swapped"]
        ids = hit["ids"][::-1] if reversed_sides else hit["ids"]
        counters[league]["exact"] += 1
        counters[league]["numeric_id_equal"] += int(mid == hit["id"])
        counters[league]["reversed"] += int(reversed_sides)
        item = {"source":"sportsapipro-v2", "source_scope":"sap_native", "canonical_ready":False,
                "archive_source":"apish", "archive_match_id":mid,
                "sap_event_id":hit["id"], "sap_tournament_id":hit["tournament"],
                "sap_home_id":ids[0], "sap_away_id":ids[1],
                "reversed":reversed_sides, "utc_day":hit["day"], "league":league,
                "archive_sha":sha(row),"event_sha":hit["event_sha"]}
        proof.append((item,hit))
    return proof, {l:dict(c) for l,c in counters.items()}


def detail_matches(payload, hit):
    event = payload.get("event", payload)
    try:
        detail = parse_event(event, hit["day"])
        return all(detail[k] == hit[k] for k in ("id","tournament","ids","signature","swapped"))
    except (Stop, ValueError, TypeError, OverflowError):
        return False


def statistics(payload, hit):
    """Only explicit ALL-period aggregate service/return WIN counts. No inferred percentages."""
    for field in ("eventId","matchId"):
        if field in payload and payload[field] != hit["id"]:
            return None
    wanted = {"service points won":"service_won", "receiver points won":"receiver_won"}
    found = {}
    periods = payload.get("statistics")
    if not isinstance(periods,list):
        return None
    for period in periods:
        if obj(period).get("period") != "ALL":
            continue
        for group in obj(period).get("groups", []):
            for stat in obj(group).get("statisticsItems", []):
                field = wanted.get(str(obj(stat).get("name","")).casefold())
                if field is None:
                    continue
                if field in found:
                    return None
                vals = tuple(stat.get(s+"Value",stat.get(s)) for s in ("home","away"))
                if not all(number(v) or (isinstance(v,str) and re.fullmatch(r"[0-9]+",v)) for v in vals):
                    return None
                found[field] = [int(v) for v in vals]
    if set(found) != set(wanted.values()):
        return None
    declared = [sum(x) for x in zip(*hit["points"])]
    if [sum(x) for x in zip(found["service_won"],found["receiver_won"])] != declared:
        return None
    return found


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def fetch(key,path):
    try:
        req = Request(BASE+path, headers={"x-api-key":key,"Accept":"application/json",
                                         "User-Agent":"BlinQ-Research-Pilot/1.0"})
        with build_opener(ProxyHandler({}),NoRedirect()).open(req, timeout=30) as resp:
            need(resp.status == 200,"http_error")
            headers = dict((k.lower(),v) for k,v in resp.headers.items())
            data = resp.read(25_000_001)
        need(len(data) <= 25_000_000,"oversize")
        payload = json.loads(data)
    except HTTPError as exc:
        if exc.code == 404 and statistics_route(path):
            return None, {k.lower(): v for k,v in exc.headers.items()}
        raise Stop("http_"+str(exc.code) if exc.code in (401,403,404,429) else "http_error") from None
    except (URLError,OSError,UnicodeError,ValueError):
        raise Stop("transport_or_json") from None
    need(isinstance(payload,dict) and payload.get("success") is not False,"bad_response")
    return payload,headers


class Budget:
    def __init__(self,key,request,now,report,cap=CAP):
        need(type(cap) is int and 1 <= cap <= CAP, "invalid_cap")
        self.cap = cap
        self.key,self.request,self.now,self.report = key,request,now,report
        self.left = self.reset = None
        self.data = 0

    def call(self,path):
        need(self.report["attempts"] < self.cap, "pilot_cap")
        need(self.now().date().isoformat() == self.report["reserved_day"],"utc_day_changed")
        if self.left is not None:
            need(self.left > 0 and self.now() < self.reset,"daily_cap")
        self.report["attempts"] += 1  # Includes all failures and status.
        payload,headers = self.request(self.key,path)
        need(payload is not None or statistics_route(path), "bad_response")
        if path == STATUS:
            need(payload.get("success") is True
                 and str(obj(payload.get("account")).get("plan")).strip().casefold()=="free","not_free_plan")
            u = obj(payload.get("usage"))
            cap,left,used=u.get("daily_limit"),u.get("remaining"),u.get("requests_today")
            need(cap == DAILY_LIMIT and number(left) and number(used) and left+used==cap
                 and left>=self.cap,"quota_insufficient")
            self.reset=utc_reset(u.get("reset_at"),self.now())
            self.left=left
            self.report["quota_before_reported"]=left
        else:
            need(self.left is not None,"status_required")
            h=headers.get("x-ratelimit-remaining")
            need(headers.get("x-ratelimit-limit")==str(DAILY_LIMIT) and isinstance(h,str)
                 and re.fullmatch(r"[0-9]{1,3}",h),"missing_quota_headers")
            left=int(h)
            need(self.left-left in ((1,2) if self.data==0 else (1,))
                 and utc(headers.get("x-ratelimit-reset",""))==self.reset,"quota_drift")
            self.left=left
            self.data+=1
            self.report["quota_last"]=left
        return payload


def page_events(payload,page):
    events=payload.get("events")
    need(isinstance(events,list) and not payload.get("partial") and not payload.get("tournamentsPending"),
         "partial_schedule")
    if "page" in payload:
        need(payload["page"] == page,"page_mismatch")
    for k in ("hasMore","has_more","truncated"):
        if k in payload:
            need(type(payload[k]) is bool, "page_metadata")
    explicit = payload.get("totalPages")
    if explicit is not None:
        need(positive(explicit) and explicit>=page,"page_mismatch")
    more=bool(payload.get("hasMore") or payload.get("has_more") or
              (explicit is not None and explicit>page))
    # Only use page=N for a documented explicit page continuation, never follow URLs.
    need(not payload.get("truncated") and not payload.get("nextCursor") and
         not payload.get("nextPage"),"unsupported_continuation")
    if explicit is not None and "hasMore" in payload:
        need(payload["hasMore"] == (explicit>page),"page_mismatch")
    return events,more,explicit is not None or "hasMore" in payload or "has_more" in payload


def execute(originals,key,report,request=fetch,now=lambda:datetime.now(timezone.utc)):
    budget=Budget(key,request,now,report)
    output=[]
    report["status"]="stopped"
    try:
        budget.call(STATUS)
        pages={}
        page_count=0
        for day in DATES:
            page=1
            rows=[]
            while True:
                need(page_count<MAX_PAGES,"schedule_page_cap")
                page_count+=1
                payload=budget.call(f"/api/schedule/{day}?timezoneName=UTC&page={page}")
                batch,more,explicit=page_events(payload,page)
                rows.extend(batch)
                if not more:
                    break
                page+=1
            pages[day]=rows
            report.setdefault("schedule_days",[]).append({"day":day,"pages":page,
                    "pagination_metadata_present":explicit,"source_rows":len(rows)})
        pairs,counts=join(originals,pages)
        report["identity_counts"]=counts
        output=[item for item,_ in pairs]
        # Two candidates per league, prioritize distinct days and player IDs.
        selected=[]
        for league in LEAGUES:
            choices=sorted((pair for pair in pairs if pair[0]["league"]==league),
                           key=lambda pair:(pair[0]["utc_day"],pair[0]["sap_event_id"]))
            if choices:
                first=choices[0]
                selected.append(first)
                rest=[p for p in choices[1:] if p[0]["utc_day"]!=first[0]["utc_day"]
                      and not set(p[1]["ids"]) & set(first[1]["ids"])]
                if rest:
                    selected.append(rest[0])
        need(len(selected)<=MAX_DETAIL_MATCHES,"detail_cap")
        report["detail_sample_planned"]=len(selected)
        for item,hit in selected:
            payload=budget.call(f"/api/match/{hit['id']}")
            if not detail_matches(payload,hit):
                report["detail_identity_held"]=report.get("detail_identity_held",0)+1
                continue
            stats=budget.call(f"/api/match/{hit['id']}/statistics")
            if stats is None:
                report["detail_stats_missing"]=report.get("detail_stats_missing",0)+1
                cohort=report.setdefault("detail_stats_missing_by_league",{})
                cohort[item["league"]]=cohort.get(item["league"],0)+1
                continue
            values=statistics(stats,hit)
            if values is None:
                report["detail_stats_held"]=report.get("detail_stats_held",0)+1
                continue
            item["service_return_wins"]= {k:(v[::-1] if item["reversed"] else v) for k,v in values.items()}
            item["statistics_sha"]=sha(stats)
            item["detail_sha"]=sha(payload)
            report["detail_verified"]=report.get("detail_verified",0)+1
        report["status"]="completed_research"
    except Stop as exc:
        report["reason"]=str(exc)
    except Exception:
        report["reason"]="unexpected_validation_error"
    return output


def daily_path(day):
    need(re.fullmatch(r"\d{4}-\d{2}-\d{2}",day) is not None)
    return PREFIX/"quota"/(day+".json")


def write(path,payload,exclusive=False):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x" if exclusive else "w",encoding="utf-8") as f:
        json.dump(payload,f,sort_keys=True,ensure_ascii=False)
        f.write("\n")


def source_ref(root):
    ref = subprocess.run(["git","-C",str(root),"rev-parse","HEAD"],check=True,capture_output=True,timeout=10).stdout.decode().strip()
    need(re.fullmatch(r"[0-9a-f]{40}",ref),"invalid_source_ref")
    return ref


def reserve(root,now,run_id,original_root):
    # Fixed one-time receipt and conservative full reservation; never reclaim on
    # crash, even before status. Future SAP TT collectors must share this ledger.
    day=now.date().isoformat()
    quota=root/daily_path(day)
    need(not any((root/p).exists() for p in (RECEIPT,RESULT,daily_path(day))),"already_reserved")
    need(not quota.parent.is_symlink() and not (root/PREFIX).is_symlink())
    read_original(original_root)
    original_commit=source_ref(original_root)
    claim={"reserved_day":day,"reserved_attempts":CAP,"daily_limit":DAILY_LIMIT,"run_id":run_id,
           "status":"reserved","attempts":0,"reserved_at":now.isoformat(),"original_commit":original_commit}
    write(root/RECEIPT,claim,True)
    write(quota,{"day":day,"reserved_attempts":CAP,"daily_limit":DAILY_LIMIT,
                 "run_id":run_id,"purpose":"identity-pilot-2026q3"},True)


def durable(root,day):
    def git(*args):
        return subprocess.run(["git","-C",str(root),*args],check=True,capture_output=True,timeout=10).stdout
    need(git("rev-parse","HEAD")==git("rev-parse","FETCH_HEAD"),"reservation_not_durable")
    for path in (RECEIPT,daily_path(day)):
        need(not (root/path).is_symlink() and git("show","HEAD:"+path.as_posix())==(root/path).read_bytes(),
             "reservation_not_durable")


def collect(root,key,run_id,now,original_root):
    need(isinstance(key,str) and bool(key) and key.strip()==key and not any(c in key for c in "\r\n"))
    claim=json.loads((root/RECEIPT).read_text())
    day=now.date().isoformat()
    need(claim["status"]=="reserved" and claim["attempts"]==0 and claim["reserved_attempts"]==CAP
         and claim["daily_limit"]==DAILY_LIMIT and claim["run_id"]==run_id and claim["reserved_day"]==day
         and not (root/RESULT).exists(),"reservation_mismatch")
    ledger=json.loads((root/daily_path(day)).read_text())
    need(ledger=={"day":day,"reserved_attempts":CAP,"daily_limit":DAILY_LIMIT,
         "run_id":run_id,"purpose":"identity-pilot-2026q3"},"reservation_mismatch")
    durable(root,day)
    need(claim["original_commit"]==source_ref(original_root),"original_ref_changed")
    originals=read_original(original_root)
    result=execute(originals,key,claim)
    write(root/RESULT,{"canonical_ready":False,"schema":"sap-tt-identity-pilot-v1",
                      "rows":result},True)
    write(root/RECEIPT,claim)
    return claim["status"]=="completed_research"


def allowed(env):
    return (env.get("GITHUB_REPOSITORY")=="BackstageTalks/TTBT2"
            and env.get("GITHUB_REF")=="refs/heads/main"
            and env.get("GITHUB_EVENT_NAME")=="workflow_dispatch"
            and env.get("GITHUB_RUN_ATTEMPT")=="1"
            and env.get("SPORT_SPLIT_ENABLED")=="on"
            and env.get("DATA_REPO")=="BackstageTalks/TTBT"
            and env.get("TTBT_SAP_IDENTITY_PILOT_ENABLED")=="on"
            and env.get("SAP_PILOT_APPROVAL")==APPROVAL
            and env.get("SAP_FREE_NO_TOPUP_CONFIRMED")=="true"
            and re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA","")) is not None
            and env.get("SAP_APPROVED_SHA")==env.get("GITHUB_SHA")
            and env.get("GITHUB_RUN_ID","").isdecimal())


def main():
    need(allowed(os.environ),"not_approved")
    now=datetime.now(timezone.utc)
    run_id=os.environ["GITHUB_RUN_ID"]
    if sys.argv[1:]==["reserve"]:
        reserve(Path("sap-state"),now,run_id,Path("state"))
    elif sys.argv[1:]==["collect"]:
        return 0 if collect(Path("sap-state"),os.environ.get("SAP_TTTBT"),run_id,now,Path("state")) else 1
    else:
        raise Stop("invalid_command")
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(1)
