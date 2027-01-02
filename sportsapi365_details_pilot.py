"""Manual source-only detail pilot. Production proof resolver is fail-closed."""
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
from urllib.request import Request, build_opener

import sportsapi365_history as history
import sportsapi365_details_stats as stats
from sportsapi365_details_guard import DETAIL_PREFIX, CLAIMS, detail_claim_present

UTC=dt.timezone.utc
HOST=history.HOST
ALIASES=history.KEYS
CAP,PER_ALIAS,TOTAL=30,history.CAP,history.CAP*len(ALIASES)
MAX_BYTES=2_000_000
MANIFEST=DETAIL_PREFIX/"candidate-manifest.json"
SCHEMA="sportsapi365-details-pilot-v1"
FREE_PREFIX="x-rate-limit-rapid-free-plans-hard-limit-"
KNOWN_HTTP=(401,403,429)

class Stop(Exception):
    """Fixed counts-only stop reasons."""

def require(ok,reason):
    if not ok: raise Stop(reason)

def utc_now():
    return dt.datetime.now(UTC)

def timestamp(value):
    require(isinstance(value,str),"invalid_proof_time")
    try: result=dt.datetime.fromisoformat(value.replace("Z","+00:00"))
    except ValueError: raise Stop("invalid_proof_time") from None
    require(result.utcoffset() is not None,"invalid_proof_time")
    return result.astimezone(UTC)

def num(v):
    return type(v) is int and v>=0

def fp(key):
    # Same private credential identity as historical reservations, not publicly logged.
    return hashlib.sha256(("ttbt-365-history-v1\0"+key).encode()).hexdigest()

def validate_scope(env):
    exact={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
           "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1",
           "DATA_REPO":"BackstageTalks/TTBT","SPORT_SPLIT_ENABLED":"on",
           "TTBT_SPORTSAPI365_DETAILS_ENABLED":"on","DETAILS_CONFIRM":"true"}
    require(all(env.get(k)==v for k,v in exact.items()),"private_guard")
    sha=env.get("GITHUB_SHA","")
    require(bool(re.fullmatch(r"[a-f0-9]{40}",sha)) and
            env.get("TTBT_SPORTSAPI365_DETAILS_OWNER_APPROVED_SHA")==sha,"exact_owner_approval_missing")
    alias=env.get("DETAILS_ALIAS")
    key=env.get("DETAILS_SCOPE_KEY","")
    require(alias in ALIASES and isinstance(key,str) and bool(key.strip()),"single_alias_required")
    require(not any(env.get(k) for k in ALIASES),"mixed_key_scope_refused")
    require(bool(env.get("SPORT_DATA_TOKEN")),"private_token_missing")
    return alias,key.strip()

class DetailsArchive(history.GitArchive):
    """Reuse exact private Git CAS writer; restrict path to own research prefix."""
    def __init__(self,root,env):
        validate_scope(env)
        self.root=Path(root).resolve()
        self.env={k:v for k,v in env.items() if k not in {*ALIASES,"DETAILS_SCOPE_KEY"}}
        self.wrapper=Path(history.__file__).resolve().parent/"scripts/private-git.sh"
    def write(self,path,obj):
        require(path.is_relative_to(DETAIL_PREFIX) and ".." not in path.parts,"detail_path_scope")
        # Existing implementation checks clean state, private repo visibility,
        # exact remote base, non-forced push and exact remote content readback.
        return super().write(path,obj)

class VerifiedProof:
    """Transport-bound account evidence returned by an independently verified resolver,
    never parsed from workflow inputs or an untrusted JSON document.
    """
    def __init__(self, data, *, alias, key, at, historical_usage, max_calls):
        require(type(data) is dict and data.get("schema")=="verified-provider-proof-v1"
                and data.get("host")==HOST and data.get("alias")==alias
                and data.get("credential_identity")==fp(key),"proof_identity_mismatch")
        require(data.get("provider_account_verified") is True
                and data.get("free_no_overage") is True
                and data.get("hard_request_stop") is True
                and data.get("no_bandwidth_overage") is True,"free_entitlement_unproven")
        # Neither the alias count nor the first detail response establishes
        # account entitlement, quota reset, monthly or bandwidth constraints.
        require(isinstance(data.get("account_binding_sha256"),str)
                and re.fullmatch(r"[a-f0-9]{64}",data["account_binding_sha256"]),"proof_account_binding_missing")
        observed=timestamp(data.get("observed_utc"))
        reset=timestamp(data.get("request_reset_utc"))
        monthly_reset=timestamp(data.get("monthly_reset_utc"))
        require(at.tzinfo is not None and observed<=at and at-observed<=dt.timedelta(minutes=3)
                and observed.date()==at.date() and reset>at+dt.timedelta(seconds=60)
                and reset-observed<=dt.timedelta(days=1,seconds=5)
                and monthly_reset>at+dt.timedelta(seconds=60),"stale_or_ambiguous_proof")
        daily=data.get("utc_usage_all_aliases")
        require(isinstance(daily,dict) and set(daily)==set(ALIASES) and all(num(x) and x<=PER_ALIAS for x in daily.values())
                and all(daily[k]>=historical_usage[k] for k in ALIASES),"shared_usage_unproven")
        limit,remaining=data.get("request_limit"),data.get("request_remaining")
        monthly_limit,monthly_remaining=data.get("monthly_limit"),data.get("monthly_remaining")
        require(num(limit) and limit==PER_ALIAS and num(remaining) and 0<remaining<=limit
                and num(monthly_limit) and 0<monthly_limit and num(monthly_remaining)
                and 0<monthly_remaining<=monthly_limit,"free_balance_unproven")
        proofs=data.get("proof_receipts")
        require(isinstance(proofs,list) and len(proofs)<max_calls
                and all(isinstance(x,str) and re.fullmatch(r"[a-f0-9]{64}",x) for x in proofs)
                and len(set(proofs))==len(proofs)
                and daily[alias]>=len(proofs),"proof_attempts_unproven")
        self.alias,self.identity,self.day=alias,fp(key),at.date()
        self.observed,self.reset,self.monthly_reset=observed,reset,monthly_reset
        self.limit,self.remaining=limit,remaining
        self.monthly_limit,self.monthly_remaining=monthly_limit,monthly_remaining
        self.daily=daily.copy()
        self.proof_calls=len(proofs)
        self.attempted=len(proofs) # Already included in authoritative daily usage; never double count.
        self.cap=max_calls
        self.binding=data["account_binding_sha256"]
    def allowed(self, at):
        return (at.date()==self.day and at>=self.observed
                and at-self.observed<=dt.timedelta(minutes=5)
                and at+dt.timedelta(seconds=60)<min(self.reset,self.monthly_reset)
                and (at.hour,at.minute)<(23,58) and self.attempted<self.cap
                and self.daily[self.alias]<PER_ALIAS and sum(self.daily.values())<TOTAL
                and self.remaining>0 and self.monthly_remaining>0)
    def reserve(self):
        self.daily[self.alias]+=1
        self.attempted+=1

def live_verified_provider_proof(alias,key,clock):
    """No documented authenticated, quota-free consumer account proof route.
    The public hub pricing page and owner hard-stop attestation are useful,
    but do not bind this credential to verified account usage and free bytes.
    A normal API request to obtain response headers would itself spend quota.
    Do not implement guessed/private dashboard endpoints or trust input flags.
    A later reviewed provider-supported account proof adapter is required.
    """
    raise Stop("provider_account_proof_unavailable")

def single_header(headers,name):
    vals=headers.get_all(name,[]) if hasattr(headers,"get_all") else [
        v for k,v in headers.items() if isinstance(k,str) and k.casefold()==name]
    require(len(vals)==1 and isinstance(vals[0],str) and re.fullmatch(r"[0-9]{1,10}",vals[0]),"unknown_quota_header")
    return int(vals[0])

def observe(proof,headers,at):
    # Reuse actual historical header parser, add stronger reset/monthly checks.
    remaining=history.quota_headers(headers)
    require(remaining is not None and single_header(headers,"x-ratelimit-requests-limit")==proof.limit
            and remaining<proof.remaining,"unknown_or_changed_quota_header")
    reset=single_header(headers,"x-ratelimit-requests-reset")
    free_limit=single_header(headers,FREE_PREFIX+"limit")
    free_rem=single_header(headers,FREE_PREFIX+"remaining")
    free_reset=single_header(headers,FREE_PREFIX+"reset")
    require(free_limit==proof.monthly_limit and 0<=free_rem<proof.monthly_remaining
            and 0<reset<=86400 and 0<free_reset<=2678400
            and abs((at+dt.timedelta(seconds=reset)-proof.reset).total_seconds())<=120
            and abs((at+dt.timedelta(seconds=free_reset)-proof.monthly_reset).total_seconds())<=120,
            "unknown_or_changed_quota_header")
    proof.remaining,proof.monthly_remaining=remaining,free_rem

def load_private_candidates(state,approved_manifest_sha):
    require(isinstance(approved_manifest_sha,str) and re.fullmatch(r"[a-f0-9]{64}",approved_manifest_sha),"manifest_unapproved")
    p=Path(state)/MANIFEST
    require(p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(Path(state).resolve()/DETAIL_PREFIX),"private_manifest_missing")
    raw=p.read_bytes()
    require(len(raw)<=4_000_000 and hashlib.sha256(raw).hexdigest()==approved_manifest_sha,"manifest_sha_mismatch")
    try:
        obj=json.loads(raw,object_pairs_hook=stats.no_duplicate_keys)
        candidates=obj["candidates"]
        require(obj.get("schema")=="matchstat-details-candidate-v1" and obj.get("canonical_write") is False
                and obj.get("candidate_sha256")==stats.sha(candidates),"manifest_integrity")
        stats.validate_pool(candidates)
        # The approved file must explicitly inventory detail requests made
        # outside this runner. The manifest digest covers the entire list.
        external=obj["external_detail_provider_ids"]
        require(isinstance(external,list),"manifest_integrity")
        excluded={stats.validate_id(mid) for mid in external}
        require(len(excluded)==len(external),"manifest_integrity")
        candidates=[c for c in candidates if str(c["provider_id"]) not in excluded]
    except (ValueError,TypeError,KeyError,stats.Stop):
        raise Stop("manifest_integrity") from None
    return candidates

def history_usage(root,today,alias,key):
    # Inventory validates every same-day historical claim/page and refuses
    # interrupted claims, unknown quota or prior inconsistent pagination.
    try:
        inv=history.Inventory(Path(root),today)
    except (history.Stop,ValueError,KeyError,TypeError,OSError):
        raise Stop("historical_reservation_unproven") from None
    used=dict.fromkeys(ALIASES,0)
    for r,_ in inv.attempts:
        if r["alias"]==alias and r["credential_identity"]!=fp(key) or r["alias"]!=alias and r["credential_identity"]==fp(key):
            raise Stop("ambiguous_credential_binding")
        used[r["alias"]]+=1
    require(all(x<=PER_ALIAS for x in used.values()) and sum(used.values())<=TOTAL,"historical_quota_exceeded")
    return used

def http_fetch(mid,key,*,approved_live=False):
    # Invoked only after a persisted reservation and verified free entitlement;
    # the current CLI proof resolver never returns, so this path is dormant.
    require(approved_live is True,"live_transport_disabled")
    url=f"https://{HOST}/msdata/v1/table_tennis/event/{stats.validate_id(mid)}/statistics"
    req=Request(url, headers={"X-RapidAPI-Key":key,"X-RapidAPI-Host":HOST,"Accept":"application/json"})
    try:
        with build_opener(history.NoRedirect()).open(req,timeout=20) as res:
            status,headers,raw=res.status,res.headers,res.read(MAX_BYTES+1)
    except HTTPError as exc:
        raise Stop("http_"+str(exc.code) if exc.code in KNOWN_HTTP else "http_error") from None
    except (URLError,TimeoutError,OSError):
        raise Stop("transport_error") from None
    require(status==200 and len(raw)<=MAX_BYTES,"transport_or_response_size")
    try: body=json.loads(raw,object_pairs_hook=stats.no_duplicate_keys)
    except (ValueError,UnicodeError,stats.Stop): raise Stop("invalid_json") from None
    return status,headers,body

def unclaimed_candidates(root, candidates):
    """Exclude any previously reserved native event, including interrupted requests."""
    stats.validate_pool(candidates)
    directory=Path(root)/CLAIMS
    claimed=set()
    try:
        if directory.exists():
            for day in directory.iterdir():
                require(day.is_dir() and not day.is_symlink() and
                        dt.date.fromisoformat(day.name).isoformat()==day.name,"invalid_claim_history")
                for path in day.iterdir():
                    require(path.is_file() and not path.is_symlink() and
                            re.fullmatch(r"claim-[0-9]{3}\.json",path.name),"invalid_claim_history")
                    claim=stats.load_json(path)
                    require(isinstance(claim,dict) and claim.get("schema")==SCHEMA and
                            claim.get("utc_day")==day.name,"invalid_claim_history")
                    claimed.add(stats.validate_id(claim["provider_id"]))
    except (OSError,ValueError,TypeError,KeyError,stats.Stop):
        raise Stop("invalid_claim_history") from None
    return [c for c in candidates if str(c["provider_id"]) not in claimed]

def pilot(root,writer,candidates,*,alias,key,max_calls,proof_resolver,fetcher,clock=utc_now):
    require(alias in ALIASES and isinstance(key,str) and bool(key),"single_alias_required")
    require(type(max_calls) is int and 1<=max_calls<=CAP,"invalid_call_cap")
    at=clock()
    require(not detail_claim_present(Path(root),at.date()),"detail_pilot_reserved_today")
    candidates=unclaimed_candidates(root,candidates)
    require(candidates,"no_unclaimed_candidates")
    used=history_usage(root,at.date(),alias,key)
    # This resolver is injected with synthetic proof in tests. Production resolver
    # fails closed, not a workflow-provided JSON/boolean or owner assertion.
    data=proof_resolver(alias,key,clock)
    proof=VerifiedProof(data,alias=alias,key=key,at=clock(),historical_usage=used,max_calls=max_calls)
    selection=stats.select(candidates,max_calls-proof.proof_calls)
    require(all(dt.date.fromisoformat(c["day"])<proof.day for c in selection),"not_historical")
    counts=Counter()
    stop="selection_complete"
    for c in selection:
        before=clock()
        if not proof.allowed(before):
            stop="budget_exhausted_or_expired";break
        claim=CLAIMS/proof.day.isoformat()/f"claim-{proof.attempted+1:03}.json"
        receipt={"schema":SCHEMA,"utc_day":proof.day.isoformat(),"alias":alias,
                 "credential_identity":proof.identity,"account_binding_sha256":proof.binding,
                 "provider_id":c["provider_id"],"candidate_sha256":stats.sha(c),
                 "ordinal":proof.attempted+1,"prior_daily_alias":proof.daily[alias],
                 "prior_daily_aggregate":sum(proof.daily.values()),
                 "prior_remaining":proof.remaining,"prior_monthly_remaining":proof.monthly_remaining,
                 "proof_calls":proof.proof_calls,"reserved_utc":before.isoformat()}
        try:
            # Existing GitArchive performs private visibility check, atomic
            # nonforce CAS and exact remote readback; never call on failed write.
            writer.write(claim,receipt)
            proof.reserve()
            after=clock()
            require(proof.allowed(after) or (after.date()==proof.day and after>=before
                    and after-before<=dt.timedelta(minutes=2) and after-proof.observed<=dt.timedelta(minutes=5)
                    and (after.hour,after.minute)<(23,58)
                    and after+dt.timedelta(seconds=60)<min(proof.reset,proof.monthly_reset)),
                    "reservation_expired")
            require(after.date()==proof.day and after>=before and after-before<=dt.timedelta(minutes=2),"reservation_expired")
            code,headers,body=fetcher(c["provider_id"],key)
            require(type(code) is int and code==200,"http_"+str(code) if code in KNOWN_HTTP else "non_200")
            observed=clock()
            require(observed.date()==proof.day,"utc_boundary")
            observe(proof,headers,observed)
            counts["valid_quota_responses"]+=1
            try:
                result=stats.audit_statistics(body,c["points"])
            except stats.Stop as exc:
                result={"rejected_"+str(exc):1}
            # Private aggregate receipt only; no raw body, names or detail values.
            result_path=DETAIL_PREFIX/"results"/proof.day.isoformat()/f"result-{proof.attempted:03}.json"
            writer.write(result_path,{"schema":SCHEMA,"receipt_sha256":history.digest(receipt),
                         "ordinal":proof.attempted,"remaining":proof.remaining,
                         "monthly_remaining":proof.monthly_remaining,"counts":result,
                         "canonical_ready":False})
            counts.update(result)
        except (Stop,history.Stop, stats.Stop, OSError, ValueError, TypeError, KeyError) as exc:
            # Sanitize: only named internal errors, no raw exceptions in report.
            reason=str(exc)
            stop=reason if isinstance(exc,(Stop,history.Stop)) and re.fullmatch(r"[a-z0-9_]{1,60}",reason) else "request_or_reservation_stopped"
            break
    return {"schema":SCHEMA,"state":stop,"attempts_including_proof":proof.attempted,
            "proof_calls":proof.proof_calls,"counts":dict(counts),
            "canonical_write":False,"runtime_activation":False}

def perform(env,max_calls):
    alias,key=validate_scope(env)
    # Fail before touching private state, secret-bearing requests, or any
    # reservation because no authenticated entitlement resolver exists yet.
    data=live_verified_provider_proof(alias,key,utc_now)
    # Future reviewed proof adapter returns authenticated evidence above.
    # No control-plane flags, guessed dashboard endpoint or manual JSON bypass.
    env_git={k:v for k,v in env.items() if k not in {*ALIASES,"DETAILS_SCOPE_KEY"}}
    try:
        subprocess.run(["bash","scripts/read-state.sh"],env=env_git,check=True,
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=120)
    except (subprocess.SubprocessError,OSError): raise Stop("private_read_failed") from None
    root=Path("state").resolve()
    candidates=load_private_candidates(root,env.get("TTBT_SPORTSAPI365_DETAILS_MANIFEST_SHA256"))
    return pilot(root,DetailsArchive(root,env),candidates,alias=alias,key=key,max_calls=max_calls,
                 proof_resolver=lambda *_:data,fetcher=lambda mid,key:http_fetch(mid,key,approved_live=True))

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--max-calls",type=int,default=CAP)
    p.add_argument("--perform",action="store_true")
    args=p.parse_args(argv)
    try:
        require(1<=args.max_calls<=CAP,"invalid_call_cap")
        if not args.perform:
            print(json.dumps({"state":"dry_run","total_cap":args.max_calls,"provider_calls":0,"actual_coverage":"NOT_MEASURED"}))
            return 0
        print(json.dumps(perform(os.environ,args.max_calls),sort_keys=True));return 0
    except (Stop,history.Stop,stats.Stop,ValueError,TypeError,KeyError,OSError) as exc:
        fixed={"provider_account_proof_unavailable","private_guard","exact_owner_approval_missing",
               "single_alias_required","mixed_key_scope_refused","private_token_missing",
               "invalid_call_cap","private_read_failed","manifest_unapproved","private_manifest_missing",
               "manifest_sha_mismatch","manifest_integrity","historical_reservation_unproven"}
        reason=str(exc) if isinstance(exc,Stop) and str(exc) in fixed else "unverified_precondition"
        print(json.dumps({"state":"stopped_safely","reason":reason,"actual_coverage":"NOT_MEASURED"}))
        return 2
if __name__=="__main__": raise SystemExit(main())
