"""Strict free, isolated Matchstat TT Cup 2022 missing-day collector."""
import argparse
import csv
import datetime as dt
import gzip
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError,URLError
from urllib.request import Request,build_opener
import sportsapi365_history as h
import sportsapi365_shared_quota as q

FIRST,LAST = dt.date(2022,1,1),dt.date(2022,12,31)
BETDONE=Path("research/tdb-betdone-historical/v1/tt-cup.csv.gz")
APPROVAL="OWNER_APPROVED_MATCHSTAT_TT_BULK"
PROOF_FILE=q.SHARED/"account-proof.json"


def scope(env):
    expected={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
              "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1",
              "DATA_REPO":"BackstageTalks/TTBT","SPORT_SPLIT_ENABLED":"on",
              "TTBT_MATCHSTAT_BULK_ENABLED":"on","OWNER_APPROVAL":APPROVAL}
    q.require(all(env.get(k)==v for k,v in expected.items()),"bulk_private_guard")
    sha=env.get("GITHUB_SHA","")
    q.require(bool(re.fullmatch("[a-f0-9]{40}",sha)) and env.get("APPROVED_MAIN_SHA")==sha,
              "bulk_exact_approval_missing")
    alias,key=env.get("MATCHSTAT_ALIAS"),env.get("MATCHSTAT_SCOPE_KEY","").strip()
    q.require(alias in h.KEYS and bool(key) and not any(env.get(k) for k in h.KEYS)
              and bool(env.get("SPORT_DATA_TOKEN")),"bulk_single_alias_required")
    proof_hash=env.get("MATCHSTAT_PROOF_SHA256","")
    q.require(bool(re.fullmatch("[a-f0-9]{64}",proof_hash)),"bulk_proof_digest_missing")
    return alias,key,proof_hash


def proof(root,expected_hash,alias,key,at):
    path=root/PROOF_FILE
    q.require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()/h.PREFIX),"bulk_proof_path_invalid")
    raw=path.read_bytes()
    q.require(hashlib.sha256(raw).hexdigest()==expected_hash,"bulk_proof_digest_mismatch")
    def unique(pairs):
        out={}
        for k,v in pairs:
            q.require(k not in out,"bulk_proof_duplicate_key")
            out[k]=v
        return out
    return q.account_proof(json.loads(raw,object_pairs_hook=unique),alias,key,at)


def plan(root,start,end):
    q.require(FIRST<=start<=end<=LAST,"unverified_bulk_scope")
    seen=set()
    with gzip.open(root/BETDONE,"rt",encoding="utf-8") as f:
        rows=csv.DictReader(f)
        q.require("scheduled_utc" in (rows.fieldnames or []),"betdone_schema_unavailable")
        for r in rows:
            seen.add(q.ts(r["scheduled_utc"]).date())
    def observed(day):
        key=day.isoformat()+".json.gz"
        dirs=("research/allsports-history/v1/days/1369",
              "research/recodex-history/v1/days/1369",
              "research/recodex-history/v1/keypilot/days/1369")
        return day in seen or any((root/p/key).exists() for p in dirs)
    return [day for day in h.days(start,end,h.now().date()) if not observed(day)]


class BulkArchive(h.GitArchive):
    def __init__(self,root,env):
        scope(env)
        self.root=Path(root).resolve()
        self.env={k:v for k,v in env.items() if k not in {*h.KEYS,"MATCHSTAT_SCOPE_KEY"}}
        self.wrapper=Path(h.__file__).resolve().parent/"scripts/private-git.sh"
    def write(self,path,obj):
        # Only new shared receipts and the pre-existing source archive format for TT Cup.
        parts=path.relative_to(h.PREFIX).parts
        allowed=(path.is_relative_to(q.SHARED/"claims") or path.is_relative_to(q.SHARED/"results")
                 or (len(parts)==4 and parts[:2]==("pages","ttcup") and parts[2].startswith("2022-"))
                 or (len(parts)==5 and parts[0]=="reservations" and parts[2]=="ttcup" and parts[3].startswith("2022-")))
        q.require(allowed and ".." not in path.parts,"bulk_archive_scope")
        return super().write(path,obj)


def transport(league,day,page,key):
    request=Request(h.url(league,day,page),headers={"X-RapidAPI-Key":key,
               "X-RapidAPI-Host":h.HOST,"Accept":"application/json"})
    try:
        with build_opener(h.NoRedirect()).open(request,timeout=20) as reply:
            if reply.status!=200: raise h.Stop("non_200")
            body=reply.read(h.MAX_BYTES+1)
            headers=reply.headers
    except HTTPError as exc:
        raise h.Stop("http_"+str(exc.code) if exc.code in (401,403,429) else "http_error") from None
    except (URLError,TimeoutError,OSError):
        raise h.Stop("transport_error") from None
    q.require(len(body)<=h.MAX_BYTES,"response_too_large")
    try:
        data=json.loads(body)
    except (ValueError,UnicodeError):
        raise h.Stop("invalid_json") from None
    return data,hashlib.sha256(body).hexdigest(),headers


def collect(root,writer,days,alias,key,p,run,max_calls,clock=h.now,fetch=transport):
    q.require(type(max_calls)is int and 1<=max_calls<=h.CAP and len(days)==len(set(days))
              and all(FIRST<=d<=LAST for d in days) and p.get("alias")==alias and p.get("identity")==q.fp(key),"invalid_bulk_plan")
    ledger=q.Ledger(root,writer,p,run,clock)
    total=Counter()
    def guarded(league,day,page,credential):
        q.require(league=="ttcup" and day in days and credential==key,"bulk_request_scope")
        leaf,claim=ledger.reserve(league,day,page)
        data,raw,hd=fetch(league,day,page,credential)
        left=ledger.observe(leaf,claim,hd,raw)
        # Existing collector must not issue one more request when shared gateway cap hits zero.
        return data,raw,min(left,ledger.gateway)
    for day in days:
        allowed=min(max_calls-total["attempted"],ledger.remaining,ledger.gateway)
        if allowed<=0: return dict(total),"verified_budget_exhausted"
        # One explicitly selected alias; reuse immutable page archive, legal scoring,
        # exact pagination arithmetic/hasMore and native duplicate quarantine.
        accounts={alias:(key,q.fp(key),allowed)}
        counts,state=h.collect(root,writer,"ttcup",day,day,allowed,accounts,fetcher=guarded,
                               clock=clock,first_call_only=False)
        total.update(counts)
        if state!="window_complete":
            return dict(total),state
    return dict(total),"window_complete"


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date-from",required=True,type=h.parse_day)
    parser.add_argument("--date-to",required=True,type=h.parse_day)
    parser.add_argument("--max-calls",type=int,default=1)
    parser.add_argument("--perform",action="store_true")
    args=parser.parse_args()
    try:
        q.require(FIRST<=args.date_from<=args.date_to<=LAST and 1<=args.max_calls<=h.CAP,"invalid_bulk_scope")
        if not args.perform:
            print(json.dumps({"state":"dry_run","days":len(h.days(args.date_from,args.date_to,h.now().date())),"max_calls":args.max_calls}))
            return
        alias,key,sha=scope(os.environ)
        root=Path("state").resolve()
        p=proof(root,sha,alias,key,h.now())
        q.verify_legacy_history(root)
        dates=plan(root,args.date_from,args.date_to)
        if not dates:
            print(json.dumps({"state":"no_unobserved_days"}))
            return
        writer=BulkArchive(root,os.environ)
        count,state=collect(root,writer,dates,alias,key,p,os.environ["GITHUB_RUN_ID"],args.max_calls)
        print(json.dumps({"state":state,"counts":count},sort_keys=True))
    except (h.Stop,ValueError,KeyError,TypeError,OSError):
        parser.exit(1,"Bulk stopped safely; inspect private reservation/evidence.\n")


if __name__=="__main__":
    main()
