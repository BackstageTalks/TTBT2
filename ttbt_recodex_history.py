"""Isolated REcodeX historical day lists; source facts only, never TDB input."""
import argparse
import csv
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import time
from pathlib import Path
from urllib.request import Request, build_opener
from sportsapi365_probe import NoRedirect
from ttbt_allsports import compact

UTC = dt.timezone.utc
HOST = "tabletennisapi.p.rapidapi.com"
ROOT = Path("research/recodex-history/v1")
ALLSPORTS = Path("research/allsports-history/v1/days/1369")
BETDONE = Path("research/tdb-betdone-historical/v1")
CATEGORY = 1369
LIMIT = 50
MAX_BYTES = 20_000_000
FIRST, LAST = dt.date(2023, 1, 1), dt.date(2023, 2, 6)
ALL_ALIASES = ("RAPIDAPI_KEY", "RAPIDAPI_KEY_B", "RAPIDAPI_KEY_BT",
           "RAPIDAPI_KEY_D", "RAPIDAPI_KEY_HBTBT", "RAPIDAPI_KEY_K",
           "RAPIDAPI_KEY_L", "RAPIDAPI_KEY_M", "RAPIDAPI_KEY_TTTBT")
LIVE_ALIASES = ALL_ALIASES[:3]
ALIASES = ALL_ALIASES[3:]
LEAGUES = {"Czech Liga Pro": "Czech Liga Pro", "TT Cup": "TT Cup"}


def instant(s):
    v = dt.datetime.fromisoformat(s)
    if v.tzinfo is None:
        raise ValueError("naive time")
    return v.astimezone(UTC)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, sort_keys=True, indent=1), encoding="utf-8")


def plan(state, first, last):
    if not FIRST <= first <= last <= LAST:
        raise ValueError("outside historical scope")
    return unobserved_dates(state, first, last)


def unobserved_dates(state, first, last):
    """Callers pin their own date range. No existing source day is replayed."""
    seen = set()
    for name in ("czech-liga-pro", "tt-cup"):
        with gzip.open(state/BETDONE/(name+".csv.gz"), "rt", encoding="utf-8") as f:
            rows = csv.DictReader(f)
            if "scheduled_utc" not in (rows.fieldnames or []):
                raise ValueError("BetDone schema unavailable")
            for row in rows:
                when = instant(row["scheduled_utc"])
                seen.add(when.date())
    # Existing day files, including empty/partial responses, are never replayed implicitly.
    return [day.isoformat() for i in range((last-first).days+1)
            if (day := first+dt.timedelta(days=i)) not in seen
            and not (state/ALLSPORTS/(day.isoformat()+".json.gz")).exists()
            and not (state/ROOT/"days"/"1369"/(day.isoformat()+".json.gz")).exists()
            and not (state/ROOT/"keypilot"/"days"/"1369"/(day.isoformat()+".json.gz")).exists()
            and not (state/"research/sportsapi365-history/v1/pages/czech"/day.isoformat()).exists()
            and not (state/"research/sportsapi365-history/v1/pages/ttcup"/day.isoformat()).exists()
            and not (state/"elite/apish/days"/(day.isoformat()+".json.gz")).exists()]


def integer_id(x):
    return type(x) is int and x > 0


def validated(event, day):
    """Require native ID, ordered distinct players, exact UTC day, legal best-of-five."""
    t = event["tournament"]
    cat = t.get("category") or {}
    if cat.get("name") != "Czech Republic" or t.get("name") not in LEAGUES:
        return None
    if cat.get("id") != CATEGORY or type(cat.get("id")) is not int:
        raise ValueError("unverified native category")
    if (event.get("status") or {}).get("type") != "finished":
        return None
    if type(event.get("startTimestamp")) is not int:
        raise ValueError("invalid native start")
    row = compact(event)
    if instant(row[1]).date().isoformat() != day:
        return None
    if not integer_id(row[0]) or not all(integer_id(x) for x in row[8]) or row[8][0] == row[8][1]:
        raise ValueError("invalid native identity")
    if not all(isinstance(x, str) and x.strip() for x in row[2:4]):
        raise ValueError("missing participant name")
    a, b = row[6]
    if not all(type(x) is int and 0 <= x <= 3 for x in (a,b)) or max(a,b) != 3 or min(a,b) > 2:
        raise ValueError("invalid final")
    if len(row[7]) != a+b or len(row[7]) < 3 or len(row[7]) > 5:
        raise ValueError("incomplete point vector")
    for num in range(a+b+1, 8):
        if any((event.get(side) or {}).get(f"period{num}") is not None for side in ("homeScore","awayScore")):
            raise ValueError("extra score periods")
    h = w = 0
    for i, (x,y) in enumerate(row[7]):
        if not (min(x,y) >= 0 and max(x,y) >= 11 and abs(x-y) >= 2
                and (max(x,y) == 11 or abs(x-y) == 2)):
            raise ValueError("invalid game score")
        h += x>y
        w += y>x
        if max(h,w)==3 and i != len(row[7])-1:
            raise ValueError("extra games after final")
    if [h,w] != [a,b]:
        raise ValueError("set score mismatch")
    row[4] = LEAGUES[t["name"]]
    return row


def normalize(events, day):
    by_id, conflicted, held, excluded = {}, set(), 0, 0
    for e in events:
        try:
            row = validated(e, day)
            if row is None:
                excluded += 1
                continue
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            held += 1
            if isinstance(e,dict) and integer_id(e.get("id")):
                conflicted.add(e["id"])
            continue
        uid = row[0]
        if uid in by_id and row != by_id[uid]:
            conflicted.add(uid)
        else:
            by_id[uid] = row
    return [r for uid,r in sorted(by_id.items()) if uid not in conflicted], {
        "raw":len(events), "excluded":excluded, "held":held, "conflict_ids":len(conflicted)}


def allocation_guard(state, env, selected):
    """Private independently verified all-nine account allocation, not key-value guessing."""
    path=state/ROOT/"allocation.json"
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=env.get("ALLOCATION_SHA256"):
        raise ValueError("allocation proof not approved")
    obj=json.loads(raw)
    if (obj.get("schema")!="recodex-role-allocation-v1" or obj.get("provider")!=HOST
        or obj.get("approved_main_sha")!=env.get("GITHUB_SHA")
        or obj.get("consumer_exclusion_verified") is not True):
        raise ValueError("unverified account allocation")
    accounts=obj.get("accounts")
    if not isinstance(accounts,list) or len(accounts)!=9 or {p.get("alias") for p in accounts}!=set(ALL_ALIASES):
        raise ValueError("allocation must bind nine exact aliases")
    digests=set(); principals=set()
    by_alias={}
    for p in accounts:
        alias=p["alias"]; expected="live" if alias in LIVE_ALIASES else "history"
        fp=p.get("credential_sha256"); principal=p.get("principal")
        if (p.get("role")!=expected or p.get("free_no_overage") is not True
            or p.get("independent_account_verified") is not True or p.get("all_billable_caps_verified") is not True
            or p.get("free_hard_limit_verified") is not True or p.get("limit")!=LIMIT
            or not isinstance(fp,str) or not re.fullmatch("[a-f0-9]{64}",fp)
            or not isinstance(principal,str) or not principal or fp in digests or principal in principals):
            raise ValueError("unverified or shared account allocation")
        digests.add(fp);principals.add(principal);by_alias[alias]=p
    for alias,key in selected.items():
        if alias not in ALIASES or not key or hashlib.sha256(key.encode()).hexdigest()!=by_alias[alias]["credential_sha256"]:
            raise ValueError("live alias or mismatched historical credential")
    # Temporary mutual exclusion with #50 until both consume common durable account/gateway ledger.
    if env.get("TTBT_SOURCE_RUNNER_ENABLED")=="on":
        raise ValueError("live runner is enabled")
    for path in (state/"research/tt-result-orchestration/v1/claims").glob("*.json"):
        claim=read(path)
        if claim.get("source")=="recodex":
            raise ValueError("live REcodeX history not reconciled")
    return by_alias

def proof(p, alias, key, now):
    # This file is owner-authorised private account evidence, never workflow input or generated by a probe.
    if alias not in ALIASES or p.get("alias") != alias or p.get("provider") != HOST:
        raise ValueError("alias/provider not attested")
    if not isinstance(key,str) or not key or p.get("credential_sha256") != hashlib.sha256(key.encode()).hexdigest():
        raise ValueError("credential binding unavailable")
    principal = p.get("principal")
    if not isinstance(principal,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",principal):
        raise ValueError("principal unavailable")
    if p.get("plan") != "Basic" or p.get("free_hard_limit_verified") is not True or p.get("free_no_overage") is not True or p.get("all_billable_caps_verified") is not True or p.get("limit") != LIMIT:
        raise ValueError("free hard limit unverified")
    n = p.get("remaining")
    if type(n) is not int or not 0 <= n <= LIMIT:
        raise ValueError("remaining unverified")
    checked, expiry = instant(p["checked_at"]), instant(p["expires_at"])
    if not checked <= now < expiry or now-checked>dt.timedelta(minutes=3) or not dt.timedelta(minutes=1)<expiry-now or not dt.timedelta(0)<expiry-checked<=dt.timedelta(days=1,minutes=2):
        raise ValueError("proof window invalid")
    return principal, checked, expiry, n


def gateway_proof(p, now):
    cap,left=p.get("gateway_limit"),p.get("gateway_remaining")
    reset=instant(p["gateway_reset"])
    if (type(cap)is not int or type(left)is not int or not 0<left<=cap
            or not now+dt.timedelta(seconds=60)<reset):
        raise ValueError("free gateway proof unavailable")
    return cap,left,reset

def gateway_headers(headers,now,cap,reset,max_remaining):
    out=[]
    for suffix in ("limit","remaining","reset"):
        values=[]
        for prefix in ("x-ratelimit-rapid-free-plans-hard-limit-","x-rate-limit-rapid-free-plans-hard-limit-"):
            name=prefix+suffix
            found=headers.get_all(name,[]) if hasattr(headers,"get_all") else [
                v for k,v in headers.items() if k.casefold()==name]
            if found:
                if len(found)!=1 or not isinstance(found[0],str) or not found[0].isdecimal():
                    raise ValueError("ambiguous gateway header")
                values.append(int(found[0]))
        if not values or len(set(values))!=1:
            raise ValueError("gateway header missing or conflicting")
        out.append(values[0])
    actual,left,seconds=out
    if actual!=cap or not 0<=left<=max_remaining or seconds<=0 or abs((now+dt.timedelta(seconds=seconds)-reset).total_seconds())>120 or now>=reset:
        raise ValueError("gateway window changed")
    return left

def reserve_record(old, p, alias, key, now, dates, run):
    principal, checked, expiry, n = proof(p, alias, key, now)
    cap,gleft,greset=gateway_proof(p,now)
    old_gateway=old.get("gateway") if isinstance(old,dict) else None
    if old_gateway:
        previous_reset=instant(old_gateway["reset"])
        if abs((previous_reset-greset).total_seconds())<=120:
            if old_gateway["limit"]!=cap: raise ValueError("gateway cap changed")
            gleft=min(gleft,old_gateway["remaining"])
        elif now<previous_reset or checked<previous_reset:
            raise ValueError("gateway reset unverified")
    # Pin a single credential and application globally per alias; no aliases sharing an application.
    if not isinstance(old,dict) or old.get("schema",1)!=1 or not isinstance(old.get("accounts",{}),dict):
        raise ValueError("invalid ledger")
    accounts = dict(old.get("accounts",{}))
    if accounts and not old_gateway:
        raise ValueError("legacy gateway ledger unreconciled")
    for other,v in accounts.items():
        if other != alias and (v["principal"]==principal or v["credential_sha256"]==p["credential_sha256"]):
            raise ValueError("duplicate account or alias")
    prev = accounts.get(alias)
    if any(v.get("pending") for v in accounts.values()):
        raise ValueError("unresolved prior reservation")
    if prev:
        if prev["principal"] != principal or prev["credential_sha256"] != p["credential_sha256"]:
            raise ValueError("changed credential binding")
        past = instant(prev["expires_at"])
        if now < past:
            if prev["pending"] or expiry != past:
                raise ValueError("pending or unconfirmed provider window")
            n = min(n, prev["remaining"])
        else:
            if checked < past or now-checked > dt.timedelta(minutes=10) or expiry <= past:
                raise ValueError("fresh reset proof required")
    elif now-checked > dt.timedelta(minutes=10):
        raise ValueError("fresh initial proof required")
    if not dates or len(dates)>min(n,gleft) or len(dates)>LIMIT or not run:
        raise ValueError("not enough verified remaining")
    rec = dict(principal=principal, credential_sha256=p["credential_sha256"],
               expires_at=expiry.isoformat(), remaining=n-len(dates),
               starting_remaining=n, starting_gateway_remaining=gleft, pending=True, run=run, dates=dates)
    accounts[alias] = rec
    return {"schema":1,"accounts":accounts,"gateway":{"limit":cap,"remaining":gleft-len(dates),"reset":greset.isoformat()}}


def quotas(headers, now, expiry, max_remaining):
    # No ambiguous fallback headers: exact RapidAPI request-specific counter only.
    limit = headers.get("x-ratelimit-requests-limit")
    remaining = headers.get("x-ratelimit-requests-remaining")
    reset = headers.get("x-ratelimit-requests-reset")
    if not all(isinstance(x,str) and x.isdecimal() for x in (limit,remaining,reset)):
        raise ValueError("provider quota unavailable")
    cap,left,seconds = map(int,(limit,remaining,reset))
    if cap != LIMIT or not 0<=left<=max_remaining or not 0<seconds<=86400:
        raise ValueError("provider quota mismatch")
    if abs((now+dt.timedelta(seconds=seconds)-expiry).total_seconds()) > 120 or now>=expiry:
        raise ValueError("provider window changed")
    return left


def fetch(opener,key,day,expiry,remaining,clock,cap,greset,gremaining):
    y,m,d=day.split("-")
    url=f"https://{HOST}/api/table-tennis/category/1369/events/{int(d)}/{int(m)}/{y}"
    req=Request(url,headers={"x-rapidapi-key":key,"x-rapidapi-host":HOST,"Accept":"application/json"})
    with opener.open(req,timeout=60) as reply:
        at=clock()
        left=quotas(reply.headers,at,expiry,remaining-1)
        gleft=gateway_headers(reply.headers,at,cap,greset,gremaining-1)
        if reply.status==204:
            return [],left,gleft
        if reply.status!=200:
            raise ValueError("unexpected status")
        raw=reply.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            raise ValueError("oversized")
        events=json.loads(raw).get("events")
        if not isinstance(events,list):
            raise ValueError("unexpected payload")
        return events,left,gleft


def collect(state, alias, key, p, ledger, run, opener=None, clock=lambda:dt.datetime.now(UTC), pause=time.sleep):
    root=state/ROOT
    principal,_,expiry,_=proof(p,alias,key,clock())
    rec=ledger["accounts"][alias]
    if not rec["pending"] or rec["run"]!=run or rec["principal"]!=principal or rec["credential_sha256"]!=p["credential_sha256"] or rec["expires_at"]!=expiry.isoformat():
        raise ValueError("reservation absent")
    dates=rec["dates"]
    if len(set(dates))!=len(dates) or not 1<=len(dates)<=rec["starting_remaining"]<=LIMIT:
        raise ValueError("invalid reservation")
    current=plan(state,FIRST,LAST)
    if any(day not in current for day in dates):
        raise ValueError("overlapping archive; reserved calls remain held")
    known_ids=set()
    for path in (root/"days"/"1369").glob("*.json.gz"):
        with gzip.open(path,"rt",encoding="utf-8") as f:
            saved=json.load(f)
        if saved.get("provider")!=HOST or saved.get("canonical_ready") is not False:
            raise ValueError("unexpected archive")
        known_ids.update(r[0] for r in saved["rows"])
    report={"schema":1,"status":"incomplete","calls":0,"stored":0,"rows":0,"days":[]}
    remaining=rec["starting_remaining"]
    cap,_,greset=gateway_proof(p,clock())
    gremaining=rec["starting_gateway_remaining"]
    if ledger["gateway"]["limit"]!=cap or ledger["gateway"]["reset"]!=greset.isoformat():
        raise ValueError("gateway reservation missing")
    opener=opener or build_opener(NoRedirect())
    try:
        for i,day in enumerate(dates):
            if remaining<=0 or gremaining<=0 or clock()>=min(expiry,greset):
                raise ValueError("quota exhausted or window expired")
            report["calls"]+=1
            events,left,gleft=fetch(opener,key,day,expiry,remaining,clock,cap,greset,gremaining)
            remaining=left;gremaining=gleft
            rows, counts=normalize(events,day)
            counts["previous_day_id_held"]=sum(r[0] in known_ids for r in rows)
            rows=[r for r in rows if r[0] not in known_ids]
            known_ids.update(r[0] for r in rows)
            path=root/"days"/"1369"/(day+".json.gz")
            # Refuse replacing any existing bytes; each successful observation is immutable for this source.
            path.parent.mkdir(parents=True,exist_ok=True)
            data={"schema":1,"provider":HOST,"category":CATEGORY,"utc_day":day,
                  "canonical_ready":False,"rows":rows,"counts":counts}
            with path.open("xb") as f:
                f.write(gzip.compress(json.dumps(data,ensure_ascii=False,sort_keys=True).encode(),mtime=0))
            report["days"].append(dict(day=day, rows=len(rows), **counts))
            report["stored"]+=1
            report["rows"]+=len(rows)
            if i+1<len(dates):
                pause(1.1)
        report["status"]="complete"
        rec["remaining"]=min(rec["remaining"],remaining)
        rec["pending"]=False
        ledger["gateway"]["remaining"]=min(ledger["gateway"]["remaining"],gremaining)
        write(root/"usage.json",ledger)
    except Exception as exc:
        # Keep the entire batch reservation spent/held. No retry/fallback on ambiguous or 401/403/429.
        report["error"]=type(exc).__name__
        report["http_status"]=getattr(exc,"code",None)
        write(root/"report.json",report)
        return 1
    write(root/"report.json",report)
    return 0


def pilot_bulk_guard(state,p,alias):
    """Pilot evidence never grants bulk entitlement; pending pilot blocks shared lane."""
    root=state/ROOT/"keypilot"
    marker=root/"reservation.json"
    if not marker.exists():
        return
    rec=read(marker)
    report=read(root/"report.json")
    if (rec.get("status")!="observed" or report.get("status")!="complete"
        or report.get("bulk_eligible") is not False):
        raise ValueError("key pilot reservation held")
    matches=[e for e in rec["entries"] if e["alias"]==alias]
    observations=[e for e in report["aliases"] if e["alias"]==alias]
    if len(matches)!=1 or len(observations)!=1:
        raise ValueError("pilot account not observed")
    if matches[0]["credential_sha256"]!=p["credential_sha256"] or observations[0]["status"]!="observed":
        raise ValueError("pilot and entitlement binding differ")
    q=observations[0]["quota"]
    checked, expiry=instant(p["checked_at"]),instant(p["expires_at"])
    past_checked, past_expiry=instant(q["observed_at"]),instant(q["expires_at"])
    if q["limit"]!=LIMIT or checked<past_checked:
        raise ValueError("independent post-pilot account proof required")
    if checked<past_expiry:
        if abs((expiry-past_expiry).total_seconds())>120 or p["remaining"]>q["remaining"]:
            raise ValueError("pilot quota evidence contradicted")
    elif expiry<=past_expiry:
        raise ValueError("reset unconfirmed")
    cap,gleft,greset=gateway_proof(p,checked)
    observed_gateway=rec.get("gateway")
    if not isinstance(observed_gateway,dict) or observed_gateway["limit"]!=cap:
        raise ValueError("pilot gateway proof missing")
    old_reset=instant(observed_gateway["reset"])
    if checked<old_reset:
        if abs((greset-old_reset).total_seconds())>120 or any(checked<instant(e["quota"]["observed_at"]) for e in report["aliases"]) or gleft>min(e["quota"]["gateway_remaining"] for e in report["aliases"]):
            raise ValueError("pilot gateway contradicted")
    elif greset<=old_reset:
        raise ValueError("gateway reset unconfirmed")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("step", choices=("reserve","collect"))
    parser.add_argument("--alias", required=True, choices=ALIASES)
    parser.add_argument("--max-calls", required=True, type=int)
    args=parser.parse_args()
    if not 1<=args.max_calls<=LIMIT:
        raise ValueError("max calls outside limit")
    state=Path("state")
    root=state/ROOT
    key=os.environ.get("RECODEX_KEY","")
    run=os.environ["GITHUB_RUN_ID"]
    allocation=allocation_guard(state,os.environ,{args.alias:key})
    p=read(root/"entitlement.json")
    if p.get("principal")!=allocation[args.alias]["principal"]:
        raise ValueError("account entitlement differs from allocation")
    pilot_bulk_guard(state,p,args.alias)
    ledger=read(root/"usage.json") if (root/"usage.json").exists() else {"schema":1,"accounts":{}}
    if args.step=="reserve":
        n=proof(p,args.alias,key,dt.datetime.now(UTC))[3]
        prev=ledger["accounts"].get(args.alias)
        if prev and dt.datetime.now(UTC)<instant(prev["expires_at"]):
            n=min(n,prev["remaining"])
        todo=plan(state,FIRST,LAST)[:min(args.max_calls,n)]
        if not todo:
            raise ValueError("no eligible dates or quota")
        write(root/"usage.json",reserve_record(ledger,p,args.alias,key,dt.datetime.now(UTC),todo,run))
        return 0
    return collect(state,args.alias,key,p,ledger,run)


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception:
        # No raw response, credentials, names, principal or exception message in public logs.
        raise SystemExit("REcodeX collection blocked by private evidence or reservation")
