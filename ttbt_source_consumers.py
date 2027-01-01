"""Shared pre-reservation for existing TT result consumers; default OFF.
This is the migration bridge, not a second poller or a settlement identity proof.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

UTC=dt.timezone.utc
ROOT=Path("research/tt-result-orchestration/v1")
LEDGER=ROOT/"consumer-ledger.json"
PROOF=ROOT/"consumer-proof.json"
CAPS={"mov":(5000,4500,"MOV"),"apish":(1000,900,"ASH_L"),"ttd":(100,90,"TTD")}
FLAG="TTBT_SOURCE_RESERVATIONS_ENABLED"
def utc(v):
    x=dt.datetime.fromisoformat(v)
    if x.utcoffset()!=dt.timedelta(0):
        raise ValueError("UTC required")
    return x
def now():
    return dt.datetime.now(UTC)
def load(p):
    return json.loads(p.read_bytes())
def digest(o):
    return hashlib.sha256(json.dumps(o,sort_keys=True,separators=(",",":")).encode()).hexdigest()
def fingerprint(s):
    return hashlib.sha256(s.strip().encode()).hexdigest()
def enabled(env=os.environ):
    return env.get(FLAG)=="on"
def day(v):
    return dt.date.fromisoformat(v).isoformat()

def proof_record(proof,source,key,at):
    if proof.get("schema")!="tt-source-consumer-proof-v1":
        raise ValueError("unverified account proof")
    p=proof["accounts"][source]
    limit,cap,alias=CAPS[source]
    if (p.get("alias")!=alias or not re.fullmatch("[0-9a-f]{64}",p.get("fingerprint",""))
        or (key is not None and (not key.strip() or p["fingerprint"]!=fingerprint(key)))
        or not re.fullmatch("[0-9a-f]{64}",p.get("account_sha256",""))
        or p.get("free_no_overage") is not True or p.get("all_billable_caps_verified") is not True
        or p.get("legacy_usage_reconciled") is not True or p.get("no_other_consumers") is not True
        or p.get("limit")!=limit or type(p.get("remaining")) is not int or not 0<=p["remaining"]<=limit):
        raise ValueError("account binding unavailable")
    observed,reset=utc(p["observed"]),utc(p["reset"])
    if not observed<=at<reset or at+dt.timedelta(minutes=3)>=reset:
        raise ValueError("account window unavailable")
    window=dt.timedelta(days=1,minutes=2) if source=="ttd" else dt.timedelta(days=32)
    if reset-observed>window:
        raise ValueError("account window invalid")
    return p,observed,reset

def legacy_used(state,source,at):
    if source=="mov":
        path=state/"leagues/moviodds.json"
        if path.exists():
            x=load(path)
            return x["calls"] if x.get("month")==at.strftime("%Y-%m") else 0
    if source=="apish":
        path=state/"elite/apish/state.json"
        if path.exists():
            return load(path)["used"].get(at.strftime("%Y-%m"),0)
    if source=="ttd":
        path=state/"elite/api-results.json"
        if path.exists():
            x=load(path).get("_usage",{})
            return x["calls"] if x.get("day")==at.date().isoformat() else 0
    return 0

def reserve(old,proof,source,key,dates,at,run,used):
    p,observed,reset=proof_record(proof,source,key,at)
    limit,cap,alias=CAPS[source]
    if (not dates or len(dates)!=len(set(dates)) or any(day(d)!=d for d in dates)
        or type(used) is not int or used<0 or not re.fullmatch("[0-9]+",run)):
        raise ValueError("invalid scope")
    if old.get("schema",1)!=1 or not isinstance(old.get("accounts",{}),dict):
        raise ValueError("invalid consumer ledger")
    accounts=dict(old.get("accounts",{}))
    prev=accounts.get(source)
    debit=max(used,limit-p["remaining"])
    seen={}
    recent={}
    if prev:
        if (prev["fingerprint"],prev["account_sha256"],prev["alias"])!=(p["fingerprint"],p["account_sha256"],alias):
            raise ValueError("changed account binding")
        past=utc(prev["reset"])
        if past==reset:
            debit=max(debit,prev["reserved"])
            seen=dict(prev.get("runs",{}))
            recent=dict(prev.get("last_reserved",{}))
            if any(d in recent and at-utc(recent[d])<dt.timedelta(minutes=30) for d in dates):
                raise ValueError("source day cooldown")
            if run in seen:
                raise ValueError("run already reserved")
        elif past>at or observed<past or at-observed>dt.timedelta(minutes=3):
            raise ValueError("provider reset unconfirmed")
    elif at-observed>dt.timedelta(minutes=3):
        raise ValueError("fresh initial proof required")
    if debit+len(dates)>cap:
        raise ValueError("shared quota exhausted")
    # Claimed dates are entire physical call allowance; every unused or failed slot stays spent.
    record=dict(schema=1,source=source,run=run,dates=dates,reset=reset.isoformat(),fingerprint=p["fingerprint"],
                account_sha256=p["account_sha256"],reserved_at=at.isoformat(),before=debit,after=debit+len(dates))
    seen[run]=digest(record)
    recent.update({d:at.isoformat() for d in dates})
    accounts[source]=dict(alias=alias,fingerprint=p["fingerprint"],account_sha256=p["account_sha256"],
                          reset=reset.isoformat(),reserved=record["after"],runs=seen,last_reserved=recent)
    return dict(schema=1,accounts=accounts),record

def permit(state,source,key,date,env=os.environ,clock=now):
    if not enabled(env):
        return
    run=env.get("GITHUB_RUN_ID","")
    lease=state/ROOT/"consumer-claims"/(source+"-"+run+".json")
    if not lease.is_file():
        raise ValueError("no durable source reservation")
    r=load(lease)
    current=load(state/LEDGER)["accounts"][source]
    if (env.get("GITHUB_RUN_ATTEMPT")!="1" or env.get("TT_SOURCE_VERIFIED_"+source.upper())!=run or r.get("source")!=source or r.get("run")!=run
        or r.get("fingerprint")!=fingerprint(key) or current["runs"].get(run)!=digest(r)
        or clock()>=utc(r["reset"]) or date not in r["dates"]):
        raise ValueError("source lease invalid")
    # Single-use marker outside state checkout. Exclusive create survives repeated invocation
    # within this job; GitHub reruns are prohibited. No physical request before this succeeds.
    marker=state.parent/(".tt-source-"+source+"-"+run+"-"+date)
    with marker.open("x",encoding="utf-8") as f:
        f.write("reserved\n")

def planned(state,source,at):
    if source=="mov":
        from ttbt_moviodds import open_picks,dates
        p=state/"leagues/ledger.json"
        waiting=open_picks(load(p),at) if p.exists() else []
        return sorted({d for p in waiting for d in dates(p,at)},reverse=True)[:2]
    if source=="apish":
        from ttbt_leagues import refresh_dates
        return [d.isoformat() for d in refresh_dates(state,at)]
    if source=="ttd":
        from ttbt_settle_display import pending,independent_pending,NAME
        from ttbt_api_results import load as api_load
        elite=state/"elite"
        batches=load(elite/NAME/"daily150.json")
        winners=elite/NAME/"winners.json"
        if winners.exists():
            batches=[*batches,dict(picks=load(winners))]
        cards=load(elite/"official.json")
        targets=pending(batches,cards,at)
        targets.update(independent_pending(elite,cards,at))
        existing=api_load(elite)
        return [d.isoformat() for d in sorted({(utc(cards[u][1])-dt.timedelta(hours=6)).date()
                for u in targets if u not in existing},reverse=True)[:2]]
    raise ValueError("unknown source")

def prepare(state,source,env=os.environ,clock=now):
    if not enabled(env):
        return 0
    if (env.get("GITHUB_REPOSITORY")!="BackstageTalks/TTBT2" or env.get("GITHUB_REF")!="refs/heads/main"
        or env.get("GITHUB_RUN_ATTEMPT")!="1" or env.get("GITHUB_EVENT_NAME")!="workflow_dispatch"
        or env.get("DATA_REPO")!="BackstageTalks/TTBT" or env.get("TTBT_SOURCE_CONSUMERS_VERIFIED")!="on"
        or env.get("TTBT_MOVIODDS_HISTORY_ENABLED")=="on" or env.get("TTBT_SOURCE_RUNNER_ENABLED")=="on"
        or env.get("TTBT_ASH_RESEARCH_ENABLED")=="on" or env.get("TTBT_TTD_FIXTURES_ENABLED")=="on"):
        raise ValueError("migration/exclusivity gate")
    at=clock()
    dates=planned(state,source,at)
    if not dates:
        return 0
    old=load(state/LEDGER) if (state/LEDGER).exists() else {}
    p=load(state/PROOF)
    sha=env.get("GITHUB_SHA","")
    if not re.fullmatch("[0-9a-f]{40}",sha) or p.get("approved_main_sha")!=sha or env.get("TTBT_SOURCE_CONSUMERS_APPROVED_SHA")!=sha:
        raise ValueError("exact commit not approved")
    updated,record=reserve(old,p,source,None,dates,at,env["GITHUB_RUN_ID"],legacy_used(state,source,at))
    path=state/ROOT/"consumer-claims"/(source+"-"+record["run"]+".json")
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x",encoding="utf-8") as f:
        json.dump(record,f,sort_keys=True)
    (state/LEDGER).write_text(json.dumps(updated,sort_keys=True),encoding="utf-8")
    return 0

def main():
    a=argparse.ArgumentParser()
    a.add_argument("source",choices=tuple(CAPS))
    args=a.parse_args()
    return prepare(Path("state"),args.source)
if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("TT shared source reservation refused")
