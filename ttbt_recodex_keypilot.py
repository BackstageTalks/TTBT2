"""One-shot REcodeX key pilot: one pre-reserved historical day per independent alias."""
import datetime as dt
import gzip
import hashlib
import json
import os
import time
from pathlib import Path
from urllib.request import Request, build_opener
from ttbt_recodex_history import (ALIASES, ROOT, HOST, CATEGORY, LIMIT, MAX_BYTES, UTC,
                                 NoRedirect, normalize, unobserved_dates, read, write,
                                 allocation_guard, proof as verify_account, gateway_proof, quotas, gateway_headers)

FIRST, LAST = dt.date(2023,1,1), dt.date(2023,2,6)
ATTESTATION = "OWNER_ATTESTS_SIX_INDEPENDENT_BASIC_FREE_HARD50_NO_OVERAGE"
APPROVAL = "OWNER_APPROVED_RECODEX_SIX_HISTORY_KEY_PILOT"


class Blocked(ValueError):
    def __init__(self, alias, reason):
        super().__init__(reason)
        self.alias, self.reason = alias, reason


def credentials(env):
    keys, digests = {}, {}
    for alias in ALIASES:
        key=env.get(alias,"").strip()
        if not key:
            raise Blocked(alias,"missing_credential")
        digest=hashlib.sha256(key.encode()).hexdigest()
        if digest in digests.values():
            raise Blocked(alias,"duplicate_credential")
        keys[alias],digests[alias]=key,digest
    return keys,digests


def confirm(env):
    import re
    sha=env.get("APPROVED_MAIN_SHA","")
    if (env.get("OWNER_APPROVAL")!=APPROVAL or env.get("OWNER_ATTESTATION")!=ATTESTATION
        or not re.fullmatch(r"[0-9a-f]{40}",sha) or sha!=env.get("GITHUB_SHA")
        or env.get("GITHUB_REPOSITORY")!="BackstageTalks/TTBT2"
        or env.get("GITHUB_REF")!="refs/heads/main" or env.get("GITHUB_RUN_ATTEMPT")!="1"):
        raise Blocked("none","exact_owner_approval_missing")
    return sha


def reserve(state,env,clock=lambda:dt.datetime.now(UTC)):
    sha=confirm(env)
    keys,digests=credentials(env)
    accounts=allocation_guard(state,env,keys)
    at=clock()
    cap,left,reset=history_gateway(accounts,keys,at)
    root=state/ROOT
    marker=root/"keypilot"/"reservation.json"
    if marker.exists():
        # A previous reservation is enough to block repeats forever, even if interrupted
        # or a provider window resets. Never infer permission from midnight or elapsed time.
        raise Blocked("none","one_shot_already_reserved")
    if (root/"usage.json").exists():
        # A bulk collector may already own the same credentials/window.
        # Don't allow a pilot to consume a second lane's reserved quota.
        ledger=read(root/"usage.json")
        for alias,record in ledger["accounts"].items():
            if alias in ALIASES or record["credential_sha256"] in digests.values():
                raise Blocked("none","existing_bulk_reservation")
    dates=unobserved_dates(state,FIRST,LAST)[:len(ALIASES)]
    if len(dates)!=len(ALIASES):
        raise Blocked("none","insufficient_unique_missing_dates")
    run=env.get("GITHUB_RUN_ID")
    if not run:
        raise Blocked("none","run_identity_missing")
    data={"schema":1,"run":run,"approved_sha":sha,"reserved_at":clock().isoformat(),
          "issuer_attests_independent_basic_free_hard50_no_overage":True,
          "status":"pending","allocation_sha256":env["ALLOCATION_SHA256"],
          "gateway":{"limit":cap,"remaining_before":left,"reset":reset.isoformat()},"entries":[dict(alias=a,credential_sha256=digests[a],
                   day=d,calls_reserved=1) for a,d in zip(ALIASES,dates)]}
    marker.parent.mkdir(parents=True,exist_ok=True)
    # Exclusive even on the runner; remote CAS push and readback are required
    # by the workflow before collect has access to any credential.
    with marker.open("x",encoding="utf-8") as f:
        json.dump(data,f,sort_keys=True,indent=1)
    return 0


def headers(h,now):
    vals=[h.get("x-ratelimit-requests-"+suffix) for suffix in ("limit","remaining","reset")]
    if not all(isinstance(v,str) and v.isdecimal() for v in vals):
        raise ValueError("missing quota evidence")
    cap,left,seconds=map(int,vals)
    if cap!=LIMIT or not 0<=left<LIMIT or not 0<seconds<=86400:
        raise ValueError("unexpected quota proof")
    return dict(limit=cap,remaining=left,reset_seconds=seconds,
                observed_at=now.isoformat(),expires_at=(now+dt.timedelta(seconds=seconds)).isoformat())


def history_gateway(accounts,keys,at):
    caps,remaining,resets=set(),[],[]
    for alias,key in keys.items():
        p=accounts[alias]
        verify_account(p,alias,key,at)
        cap,left,reset=gateway_proof(p,at)
        caps.add(cap);remaining.append(left);resets.append(reset)
        if p["remaining"]<1: raise Blocked(alias,"no_verified_headroom")
    if len(caps)!=1 or max(resets)-min(resets)>dt.timedelta(seconds=120) or min(remaining)<len(keys):
        raise Blocked("none","shared_gateway_unverified")
    return next(iter(caps)),min(remaining),min(resets)


def first_fetch(opener,key,day,clock,account,cap,gleft,greset):
    y,m,d=day.split("-")
    url=f"https://{HOST}/api/table-tennis/category/1369/events/{int(d)}/{int(m)}/{y}"
    req=Request(url,headers={"x-rapidapi-key":key,"x-rapidapi-host":HOST,"Accept":"application/json"})
    with opener.open(req,timeout=60) as reply:
        at=clock()
        proof=headers(reply.headers,at)
        quotas(reply.headers,at,dt.datetime.fromisoformat(account["expires_at"]),account["remaining"]-1)
        proof["gateway_remaining"]=gateway_headers(reply.headers,at,cap,greset,gleft-1)
        if reply.status==204:
            return [],proof,204
        if reply.status!=200:
            raise ValueError("unexpected HTTP status")
        raw=reply.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            raise ValueError("oversized")
        events=json.loads(raw).get("events")
        if not isinstance(events,list):
            raise ValueError("unexpected payload")
        return events,proof,200


def collect(state,env,opener=None,clock=lambda:dt.datetime.now(UTC),pause=time.sleep):
    sha=confirm(env)
    keys,digests=credentials(env)
    accounts=allocation_guard(state,env,keys)
    cap,gleft,greset=history_gateway(accounts,keys,clock())
    root=state/ROOT/"keypilot"
    marker=root/"reservation.json"
    rec=read(marker)
    if (rec.get("schema")!=1 or rec.get("run")!=env.get("GITHUB_RUN_ID") or rec.get("approved_sha")!=sha
        or rec.get("status")!="pending" or rec.get("issuer_attests_independent_basic_free_hard50_no_overage") is not True
        or rec.get("allocation_sha256")!=env.get("ALLOCATION_SHA256")
        or rec.get("gateway")!={"limit":cap,"remaining_before":gleft,"reset":greset.isoformat()}):
        raise Blocked("none","reservation_mismatch")
    entries=rec["entries"]
    dates=[e["day"] for e in entries]
    observed=unobserved_dates(state,FIRST,LAST)
    if ([e["alias"] for e in entries]!=list(ALIASES) or len(set(dates))!=len(ALIASES)
        or any(e["credential_sha256"]!=digests[e["alias"]] or e["calls_reserved"]!=1 for e in entries)
        or any(day not in observed for day in dates)):
        raise Blocked("none","reservation_overlap_or_invalid")
    if (root/"report.json").exists():
        raise Blocked("none","one_shot_report_exists")
    report={"schema":1,"status":"incomplete","aliases":[],"calls":0,"rows":0,"bulk_eligible":False}
    known=set()
    opener=opener or build_opener(NoRedirect())
    for e in entries:
        alias,day=e["alias"],e["day"]
        row={"alias":alias,"day":day,"attempted":True}
        report["aliases"].append(row)
        report["calls"]+=1
        try:
            verify_account(accounts[alias],alias,keys[alias],clock())
            events,proof,http=first_fetch(opener,keys[alias],day,clock,accounts[alias],cap,gleft,greset)
            if not 0<=proof["gateway_remaining"]<gleft: raise ValueError("gateway headroom unverified")
            gleft=proof["gateway_remaining"]
            row.update(http_status=http,quota=proof,status="observed")
            rows,counts=normalize(events,day)
            counts["previous_day_id_held"]=sum(r[0] in known for r in rows)
            rows=[r for r in rows if r[0] not in known]
            known.update(r[0] for r in rows)
            path=root/"days"/"1369"/(day+".json.gz")
            path.parent.mkdir(parents=True,exist_ok=True)
            data={"schema":1,"provider":HOST,"category":CATEGORY,"utc_day":day,
                  "canonical_ready":False,"rows":rows,"counts":counts}
            with path.open("xb") as f:
                f.write(gzip.compress(json.dumps(data,ensure_ascii=False,sort_keys=True).encode(),mtime=0))
            row["rows"]=len(rows)
            report["rows"]+=len(rows)
        except Exception as exc:
            row.update(status="stopped",error=type(exc).__name__,http_status=getattr(exc,"code",None))
            # Entire reservation remains spent/held; no fallback to another key
            # after an entitlement, HTTP, reset/header or transport failure.
            break
        if alias!=ALIASES[-1]:
            pause(1.1)
    report["not_attempted"]=[a for a in ALIASES if a not in {x["alias"] for x in report["aliases"]}]
    if not report["not_attempted"] and all(x["status"]=="observed" for x in report["aliases"]):
        report["status"]="complete"
        rec["status"]="observed"
    write(root/"report.json",report)
    write(marker,rec)
    return int(report["status"]!="complete")


def main(argv=None):
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("step", choices=("reserve","collect"))
    args=parser.parse_args(argv)
    try:
        if args.step=="reserve":
            return reserve(Path("state"),os.environ)
        return collect(Path("state"),os.environ)
    except Blocked as error:
        # Alias names are fixed public code constants; never emit digests, keys,
        # principal identity, raw responses, exception strings or user values.
        try:
            os.write(3,f"keypilot_blocked={error.alias}:{error.reason}\n".encode("ascii"))
        except OSError:
            pass
        return 1


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("REcodeX key pilot blocked by private evidence or reservation")
