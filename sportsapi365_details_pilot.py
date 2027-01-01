"""Shared Matchstat detail feasibility collector (private source evidence, no canonical writes)."""
import argparse
import datetime as dt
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
import sportsapi365_bulk as b
import sportsapi365_details_stats as stats

APPROVAL="OWNER_APPROVED_MATCHSTAT_TT_SHARED_DETAILS"
MANIFEST=h.PREFIX/"detail-pilot/v1/candidate-manifest.json"
CAP=30
MAX_BYTES=2_000_000

def scope(env):
    expected={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
              "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1",
              "DATA_REPO":"BackstageTalks/TTBT","SPORT_SPLIT_ENABLED":"on",
              "TTBT_MATCHSTAT_DETAILS_SHARED_ENABLED":"on","OWNER_APPROVAL":APPROVAL}
    q.require(all(env.get(k)==v for k,v in expected.items()),"detail_private_guard")
    # Old #27 independent resolver/collector is never activated jointly.
    q.require(env.get("TTBT_SPORTSAPI365_DETAILS_ENABLED")!="on","legacy_detail_enabled")
    sha=env.get("GITHUB_SHA","")
    q.require(bool(re.fullmatch("[a-f0-9]{40}",sha)) and env.get("APPROVED_MAIN_SHA")==sha,"detail_exact_approval_missing")
    alias,key=env.get("MATCHSTAT_ALIAS"),env.get("MATCHSTAT_SCOPE_KEY","").strip()
    q.require(alias in h.KEYS and bool(key) and not any(env.get(k) for k in h.KEYS)
              and bool(env.get("SPORT_DATA_TOKEN")),"detail_single_alias_required")
    proof_hash=env.get("MATCHSTAT_PROOF_SHA256","")
    manifest_hash=env.get("MATCHSTAT_MANIFEST_SHA256","")
    q.require(bool(re.fullmatch("[a-f0-9]{64}",proof_hash)) and bool(re.fullmatch("[a-f0-9]{64}",manifest_hash)),"detail_proof_digest_missing")
    return alias,key,proof_hash,manifest_hash

def verified_source_pool(root,candidates,today):
    """Match the approved candidate to one exact native source row held in private archive.
    Canonical identity is manifest's independently reviewed assertion; no canonical write.
    """
    stats.validate_pool(candidates)
    inv=h.Inventory(root,today)
    index={}
    for (league,day,page),artifact in inv.pages.items():
        if league!="elite": continue
        for row in artifact["rows"]:
            mid=row["match_id"]
            if mid in inv.quarantine: continue
            index.setdefault(mid,[]).append((day,page,row,artifact))
    out=[]
    for c in candidates:
        mid=c["provider_id"]
        hits=index.get(mid,[])
        q.require(len(hits)==1,"detail_source_row_not_unique")
        day,page,row,artifact=hits[0]
        q.require(day.isoformat()==c["day"] and day<today and row["tournament_id"]==57948020
                  and row["status"]=="finished" and row["points"]==c["points"]
                  and row.get("canonical_ready") is False
                  and row.get("home_id")!=row.get("away_id")
                  and all(type(row.get(k))is int and row[k]>0 for k in ("home_id","away_id"))
                  and c.get("source_row_sha256")==h.digest(row)
                  and c.get("source_page_sha256")==h.digest(artifact),"detail_source_binding_mismatch")
        out.append(c)
    return out

def load_private_candidates(root,approved_hash,today):
    path=root/MANIFEST
    q.require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()/h.PREFIX),"detail_manifest_missing")
    raw=path.read_bytes()
    q.require(len(raw)<=4_000_000 and hashlib.sha256(raw).hexdigest()==approved_hash,"detail_manifest_unapproved")
    try:
        obj=json.loads(raw,object_pairs_hook=stats.no_duplicate_keys)
        pool=obj["candidates"]
        q.require(obj.get("schema")=="matchstat-details-candidate-v2" and obj.get("canonical_write") is False
                  and obj.get("candidate_sha256")==stats.sha(pool)
                  and obj.get("independent_canonical_pairing_verified") is True,"detail_manifest_integrity")
        stats.validate_pool(pool)
        external=obj["external_detail_provider_ids"]
        q.require(isinstance(external,list),"detail_manifest_integrity")
        excluded={stats.validate_id(mid) for mid in external}
        q.require(len(excluded)==len(external),"detail_manifest_integrity")
        return verified_source_pool(root,[c for c in pool if str(c["provider_id"]) not in excluded],today)
    except (ValueError,TypeError,KeyError,stats.Stop):
        raise h.Stop("detail_manifest_integrity") from None

class DetailsArchive(h.GitArchive):
    def __init__(self,root,env):
        scope(env)
        self.root=Path(root).resolve()
        self.env={k:v for k,v in env.items() if k not in {*h.KEYS,"MATCHSTAT_SCOPE_KEY"}}
        self.wrapper=Path(h.__file__).resolve().parent/"scripts/private-git.sh"
    def write(self,path,obj):
        q.require(path.is_relative_to(q.SHARED/"claims") or path.is_relative_to(q.SHARED/"results")
                  or path.is_relative_to(q.DETAIL_EVIDENCE),"detail_artifact_scope")
        q.require(".." not in path.parts,"detail_artifact_scope")
        return super().write(path,obj)

def transport(mid,key):
    request=Request(f"https://{h.HOST}/msdata/v1/table_tennis/event/{stats.validate_id(mid)}/statistics",
                    headers={"X-RapidAPI-Key":key,"X-RapidAPI-Host":h.HOST,"Accept":"application/json"})
    try:
        with build_opener(h.NoRedirect()).open(request,timeout=20) as res:
            status,headers,raw=res.status,res.headers,res.read(MAX_BYTES+1)
    except HTTPError as exc:
        raise h.Stop("http_"+str(exc.code) if exc.code in (401,403,429) else "http_error") from None
    except (URLError,TimeoutError,OSError):
        raise h.Stop("transport_error") from None
    q.require(status==200 and len(raw)<=MAX_BYTES,"detail_transport_or_size")
    try:
        body=json.loads(raw,object_pairs_hook=stats.no_duplicate_keys)
    except (ValueError,UnicodeError,stats.Stop):
        raise h.Stop("detail_json_invalid") from None
    return body,hashlib.sha256(raw).hexdigest(),headers

def detail_evidence(c,claim,body,raw):
    """Only arithmetically validated set-level serve/return facts. No raw body/names."""
    counts={}; values=[]
    try:
        counts=stats.audit_statistics(body,c["points"])
        by_period={p["period"]:p for p in body["statistics"]}
        for period,points in zip(stats.PERIODS,c["points"]):
            sw0,sw1,st0,st1,rw0,rw1,rt0,rt1=stats.parse_period(by_period[period]["groups"],points)
            values.append(dict(period=period,service_won=[sw0,sw1],service_total=[st0,st1],
                               return_won=[rw0,rw1],return_total=[rt0,rt1]))
    except stats.Stop as exc:
        reason=str(exc)
        counts={"rejected_"+reason:1} if re.fullmatch("[a-z0-9_]{1,60}",reason) else {"rejected_statistics":1}
        values=[]
    return dict(schema="matchstat-shared-detail-v1",provider_id=c["provider_id"],
                tournament_id=57948020,day=c["day"],candidate_sha256=stats.sha(c),
                source_row_sha256=c["source_row_sha256"],source_page_sha256=c["source_page_sha256"],
                receipt_sha256=h.digest(claim),raw_body_sha256=raw,counts=counts,
                set_counts=values,canonical_ready=False)

def collect(root,writer,candidates,alias,key,p,run,max_calls,clock=h.now,fetch=transport):
    q.require(alias in h.KEYS and key and type(max_calls)is int and 1<=max_calls<=CAP
              and p.get("alias")==alias and p.get("identity")==q.fp(key),"detail_invalid_cap_or_binding")
    stats.validate_pool(candidates)
    ledger=q.Ledger(root,writer,p,run,clock)
    remaining_pilot=CAP-len(ledger.detail_claimed)
    if remaining_pilot<=0:
        return dict(state="pilot_cap_complete",attempted=0,counts={},canonical_write=False,runtime_activation=False)
    selection=stats.select([c for c in candidates if c["provider_id"] not in ledger.detail_claimed],
                           max(0,min(max_calls,remaining_pilot,ledger.remaining,ledger.gateway)))
    counts=Counter()
    attempted=0
    for c in selection:
        if ledger.remaining<=0 or ledger.gateway<=0:break
        q.require(h.parse_day(c["day"])<clock().date(),"detail_not_historical")
        leaf,claim=ledger.reserve_detail(c["provider_id"],stats.sha(c))
        body,raw,headers=fetch(c["provider_id"],key)
        attempted+=1
        evidence=detail_evidence(c,claim,body,raw)
        # Exact same account/gateway receipt as history. Evidence artifact committed
        # and read back before shared result releases the reservation.
        ledger.observe_detail(leaf,claim,headers,raw,evidence)
        counts.update(evidence["counts"])
    return dict(state="selection_complete" if attempted==len(selection) else "verified_budget_exhausted",
                attempted=attempted,counts=dict(counts),canonical_write=False,runtime_activation=False)

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-calls",type=int,default=CAP)
    parser.add_argument("--perform",action="store_true")
    args=parser.parse_args(argv)
    try:
        q.require(1<=args.max_calls<=CAP,"detail_invalid_cap")
        if not args.perform:
            print(json.dumps({"state":"dry_run","provider_calls":0,"max_calls":args.max_calls}));return 0
        alias,key,proof_sha,manifest_sha=scope(os.environ)
        root=Path("state").resolve()
        q.verify_legacy_history(root)
        p=b.proof(root,proof_sha,alias,key,h.now())
        candidates=load_private_candidates(root,manifest_sha,h.now().date())
        result=collect(root,DetailsArchive(root,os.environ),candidates,alias,key,p,os.environ["GITHUB_RUN_ID"],args.max_calls)
        print(json.dumps(result,sort_keys=True));return 0
    except (h.Stop,stats.Stop,ValueError,TypeError,KeyError,OSError):
        print(json.dumps({"state":"stopped_safely","canonical_write":False}))
        return 2

if __name__=="__main__":
    raise SystemExit(main())
