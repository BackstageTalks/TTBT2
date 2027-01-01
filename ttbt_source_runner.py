"""Bounded private shadow result runner. Nothing writes canonical ledgers or publishes."""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.request import build_opener, Request
from urllib.parse import urlencode

from moviodds_probe import URL as MOV_URL, rows as mov_rows, MAX_BYTES as MOV_MAX
from ttbt_moviodds import sets as mov_sets
from ttbt_apish import compact as ash_compact, fetch as ash_fetch
from ttbt_leagues import complete as legal
from ttbt_allsports import compact as ra_compact
from sportsapi365_probe import NoRedirect
from ttbt_source_plan import _plan, utc, role_allowed, ALIASES

ROOT=Path("research/tt-result-orchestration/v1")
HOST="tabletennisapi.p.rapidapi.com"
CAPS={"mov":4500,"apish":900,"recodex":50}
PROVIDER_CAPS={"mov":5000,"apish":1000,"recodex":50}
SOURCE_ALIAS={"mov":"MOV","apish":"ASH_L"}
NAMES={"elite":"TT Elite Series","czech":"Czech Liga Pro","ttcup":"TT Cup","setka":"Setka Cup"}
UTC=dt.timezone.utc

class Stop(Exception): pass
def require(flag,code):
    if not flag: raise Stop(code)
def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
def load(path):
    return json.loads(path.read_text(encoding="utf-8"))
def fingerprint(key):
    return hashlib.sha256(("tt-result-orchestration-v1\0"+key).encode()).hexdigest()
def now():
    return dt.datetime.now(UTC)
def hashfile(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def validate_inputs(snapshot, proof, action, key, at, run):
    source=action["source"]
    alias=action.get("alias") or SOURCE_ALIAS.get(source)
    require(source in CAPS and key and isinstance(key,str),"missing_source_key")
    require(snapshot.get("schema")=="tt-normalized-queue-v1" and snapshot.get("complete") is True
            and dt.timedelta(0)<=at-utc(snapshot["as_of"])<=dt.timedelta(minutes=5),"queue_not_verified")
    # Independent private attestation bound to exact snapshot / current consumer migration.
    require(proof.get("schema")=="tt-orchestration-proof-v1" and proof.get("source")==source
            and proof.get("alias")==alias and proof.get("fingerprint")==fingerprint(key)
            and proof.get("snapshot_sha256")==digest(snapshot)
            and proof.get("exclusive_consumer_verified") is True
            and proof.get("free_no_overage") is True and proof.get("all_billable_caps_verified") is True,
            "account_or_consumer_binding_unproven")
    # Do not infer independence from a different secret. An account binding is provider-verified.
    account=proof.get("account_sha256")
    require(isinstance(account,str) and re.fullmatch("[a-f0-9]{64}",account),"account_binding_unproven")
    if source=="recodex":
        require(all(role_allowed("recodex","live",alias,p["league"]) for p in snapshot["picks"]
                    if p["id"] in action["targets"]),"alias_role_mismatch")
        require(proof.get("hard50_verified") is True,"hard50_unverified")
    limit=proof.get("limit")
    left=proof.get("remaining")
    observed,reset=utc(proof["observed"]),utc(proof["reset"])
    require(type(limit)is int and limit==PROVIDER_CAPS[source] and type(left)is int and 0<left<=limit
            and dt.timedelta(0)<=at-observed<=dt.timedelta(minutes=3)
            and at+dt.timedelta(seconds=60)<reset and limit-left<CAPS[source],"quota_proof_unverified")
    require(isinstance(run,str) and re.fullmatch("[0-9]{1,30}",run),"run_invalid")
    if source!="recodex":
        # Monthly proof tied to the provider billing cycle; do not assume UTC reset.
        require(reset-observed<=dt.timedelta(days=32),"provider_window_invalid")
    if source=="recodex":
        require(reset-observed<=dt.timedelta(days=1,minutes=2),"provider_window_invalid")
        gateway=proof.get("gateway_limit"),proof.get("gateway_remaining")
        require(all(type(v)is int for v in gateway) and 0<gateway[1]<=gateway[0]
                and at+dt.timedelta(seconds=60)<utc(proof["gateway_reset"]),"gateway_unverified")
    return alias,left

def claims(root):
    for path in sorted((root/ROOT/"claims").glob("*.json")):
        require(path.is_file() and not path.is_symlink(),"claim_path_invalid")
        claim=load(path)
        require(claim.get("schema")=="tt-orchestration-claim-v1" and claim.get("source") in CAPS,"claim_schema_invalid")
        outcome=root/ROOT/"outcomes"/path.name
        require(outcome.is_file() and not outcome.is_symlink(),"pending_claim")
        result=load(outcome)
        require(result.get("schema")=="tt-orchestration-outcome-v1" and result.get("canonical_ready") is False and result.get("claim_sha256")==digest(claim) and result.get("status")=="complete","unresolved_claim")
        yield claim,result

def reserve(root, writer, snapshot, proof, action, key, at, run):
    alias,left=validate_inputs(snapshot,proof,action,key,at,run)
    source=action["source"]; used=0
    gateway=proof.get("gateway_remaining")
    # All providers must share the same remote CAS lane. Any incomplete prior claim stops the lane.
    for old,result in claims(root):
        if old["source"]==source and old["day"]==action["day"] and old.get("category")==action.get("category"):
            # MOV 30-minute slots global per day (even after another pick appears).
            # Other sources no second attempt for the same event; new eligible picks must wait.
            if source=="mov" and at-utc(old["reserved"])<dt.timedelta(minutes=30):
                raise Stop("source_day_cooldown")
            if source!="mov" and set(old["targets"]) & set(action["targets"]):
                raise Stop("event_already_attempted")
            if source!="mov" and at-utc(old["reserved"])<dt.timedelta(minutes=30):
                raise Stop("source_day_cooldown")
        if source=="recodex" and old["source"]==source and abs((utc(old["gateway_reset"])-utc(proof["gateway_reset"])).total_seconds())<=120:
            require(utc(result["observed"])<=utc(proof["observed"]),"stale_gateway_proof")
            gateway=min(gateway,result["gateway_remaining"])
        matching=(old["source"]==source and
                  (old["account_sha256"]==proof["account_sha256"] or old["alias"]==alias or
                   old["fingerprint"]==proof["fingerprint"]))
        if matching:
            require((old["account_sha256"],old["alias"],old["fingerprint"])==
                    (proof["account_sha256"],alias,proof["fingerprint"]),"account_alias_changed")
            if abs((utc(old["reset"])-utc(proof["reset"])).total_seconds())<=120:
                require(utc(result["observed"])<=utc(proof["observed"]),"stale_account_proof")
                used+=1;left=min(left,result["remaining"])
            elif utc(old["reset"])>at or utc(proof["observed"])<utc(old["reset"]):
                raise Stop("provider_window_unconfirmed")
    require(used<CAPS[source] and PROVIDER_CAPS[source]-left<CAPS[source],"shared_budget_stop")
    require(left>0 and (source!="recodex" or gateway>0),"quota_exhausted")
    claim=dict(schema="tt-orchestration-claim-v1", source=source, alias=alias,day=action["day"],
               category=action.get("category"),targets=action["targets"],reserved=at.isoformat(),
               reset=proof["reset"],account_sha256=proof["account_sha256"],fingerprint=proof["fingerprint"],
               remaining_before=left,snapshot_sha256=digest(snapshot))
    if source=="recodex":
        claim.update(gateway_reset=proof["gateway_reset"],gateway_remaining_before=gateway)
    path=ROOT/"claims"/(run+".json")
    writer.write(path,claim)
    return claim

def header(headers,name):
    values=headers.get_all(name,[]) if hasattr(headers,"get_all") else [v for k,v in headers.items() if k.casefold()==name]
    require(len(values)==1 and isinstance(values[0],str) and re.fullmatch("[0-9]{1,10}",values[0]),"quota_header_unverified")
    return int(values[0])
def gate_header(h,suffix):
    found=[]
    for p in ("x-ratelimit-rapid-free-plans-hard-limit-","x-rate-limit-rapid-free-plans-hard-limit-"):
        if h.get(p+suffix) is not None: found.append(header(h,p+suffix))
    require(found and len(set(found))==1,"gateway_header_unverified")
    return found[0]

def native_rows(events,source,day,category=None):
    out={}; bad=set()
    for e in events:
        try:
            if source=="recodex":
                category_id=e["tournament"]["category"]["id"]
                if category_id!=category or type(category_id)is not int: continue
                if (e.get("status") or {}).get("type")!="finished": continue
                if type(e.get("startTimestamp")) is not int: raise ValueError()
                row=ra_compact(e); name=e["tournament"]["name"]
            else:
                row=ash_compact(e); name=row[4]
            if row[5]!="finished" or utc(row[1]).date().isoformat()!=day: continue
            if not (type(row[0]) is int and row[0]>0 and len(row[8])==2
                    and all(type(x)is int and x>0 for x in row[8]) and row[8][0]!=row[8][1]
                    and all(type(x)is int for x in row[6]) and legal(row[6],row[7])):
                raise ValueError()
            value=dict(id=str(row[0]),start=utc(row[1]).isoformat(),players=list(map(str,row[8])),score=row[6],league=name)
            if value["id"] in out and out[value["id"]]!=value: bad.add(value["id"])
            out[value["id"]]=value
        except (KeyError,ValueError,TypeError,IndexError,OverflowError,AttributeError):
            event_id=e.get("id") if isinstance(e,dict) else None
            if type(event_id)is int: bad.add(str(event_id))
    return {i:r for i,r in out.items() if i not in bad},bad

def provider(claim,key,proof,opener=None,clock=now):
    opener=opener or build_opener(NoRedirect())
    source,day=claim["source"],claim["day"]
    remaining=claim["remaining_before"]
    if source=="apish":
        events,left=ash_fetch(day,key,opener,fresh=True)
        require(type(left)is int and 0<=left<remaining,"quota_header_unverified")
        cards,bad=native_rows(events,source,day)
        return cards,bad,left,None,digest(events)
    if source=="mov":
        url=MOV_URL+"?"+urlencode(dict(sport="table_tennis",date=day))
        headers={"X-API-Key":key,"Accept":"application/json","User-Agent":"BlinQ-TTBT/1.0"}
        maxbytes=MOV_MAX
    else:
        d=dt.date.fromisoformat(day)
        url=f"https://{HOST}/api/table-tennis/category/{claim['category']}/events/{d.day}/{d.month}/{d.year}"
        headers={"x-rapidapi-key":key,"x-rapidapi-host":HOST,"Accept":"application/json"}
        maxbytes=20_000_000
    with opener.open(Request(url,headers=headers),timeout=45) as answer:
        require(answer.status==200,"unexpected_status")
        raw=answer.read(maxbytes+1)
        require(len(raw)<=maxbytes,"oversized_response")
        payload=json.loads(raw)
        if source=="recodex":
            hd=answer.headers
            cap,left,seconds=(header(hd,"x-ratelimit-requests-"+s) for s in ("limit","remaining","reset"))
            gcap,gleft,gsec=(gate_header(hd,s) for s in ("limit","remaining","reset"))
            at=clock()
            require(cap==50 and 0<=left<remaining and 0<seconds<=86400 and
                    abs((at+dt.timedelta(seconds=seconds)-utc(claim["reset"])).total_seconds())<=120 and
                    gcap==proof["gateway_limit"] and 0<=gleft<claim["gateway_remaining_before"] and gsec>0 and
                    abs((at+dt.timedelta(seconds=gsec)-utc(claim["gateway_reset"])).total_seconds())<=120,
                    "provider_quota_mismatch")
        else:
            # MOV endpoint has no verified live quota counters. A new independently
            # attested monthly proof is required before each call; pessimistically charge.
            left,gleft=remaining-1,None
    if source=="mov":
        rows=mov_rows(payload);require(type(payload.get("count")) is int and payload["count"]==len(rows),"incomplete_mov_response")
        out={}; bad=set()
        for row in rows:
            i=str(row["fixture_id"])
            score=mov_sets(row)
            if not row["fixture_id"] or not score: continue
            v=dict(id=i,score=score,league=row["league"],finished_at=row["finished_at"])
            if i in out and out[i]!=v: bad.add(i)
            out[i]=v
        return {i:r for i,r in out.items() if i not in bad},bad,left,gleft,hashlib.sha256(raw).hexdigest()
    require(isinstance(payload,dict) and isinstance(payload.get("events"),list),"unexpected_payload")
    cards,bad=native_rows(payload["events"],source,day,claim["category"])
    return cards,bad,left,gleft,hashlib.sha256(raw).hexdigest()

def evaluate(snapshot,claim,cards,bad,at):
    """Use only supplied independently verified bindings; never fuzzy-settle.
    A candidate final is a shadow result and never writes an issued pick.
    """
    picks={p["id"]:p for p in snapshot["picks"]}
    evidence=[]
    for i in claim["targets"]:
        p=picks[i]; source=claim["source"]; b=p.get("bindings",{}).get(source)
        base=dict(id=i,league=p["league"],source=source,observed=at.isoformat(),status="unresolved")
        if b is not None:
            require(sum(1 for q in snapshot["picks"] if q.get("bindings",{}).get(source,{}).get("event")==b.get("event"))==1,"native_binding_reused")
            require(b.get("verified") is True and isinstance(b.get("event"),str),"binding_unverified")
            event=b["event"]; card=cards.get(event)
            if event in bad: base["status"]="conflict"
            elif card:
                if source=="mov":
                    # No player IDs/kickoff in feed; only a separate established fixture
                    # mapping and finish window can generate shadow result.
                    same=(card["league"]==b.get("provider_league")==NAMES[p["league"]] and b.get("sides") in ([0,1],[1,0])
                        and utc(p["start"])+dt.timedelta(minutes=8)<=utc(card["finished_at"])<=min(at,utc(p["start"])+dt.timedelta(minutes=50)))
                    score=[card["score"][j] for j in b["sides"]] if same else None
                else:
                    same=(card["start"]==utc(b["start"]).isoformat()==utc(p["start"]).isoformat()
                        and card["league"]==b.get("provider_league") and
                        (card["league"]==NAMES[p["league"]] if source=="recodex" else card["league"]==NAMES[p["league"]]+(" Poland" if p["league"]=="elite" else " Ukraine" if p["league"]=="setka" else " Czech Republic")) and
                        card["players"]==b.get("ordered_provider_players") and b.get("sides") in ([0,1],[1,0]))
                    score=[card["score"][j] for j in b["sides"]] if same else None
                if same: base.update(status="final",candidate_score=score)
                else: base["status"]="conflict"
        evidence.append(base)
    return evidence

def run(root,writer,snapshot,proof,key,run_id,source,day,category,opener=None,clock=now):
    at=clock()
    if source=="recodex":
        legacy=root/"research/recodex-history/v1"
        require(not (legacy/"usage.json").exists() and not (legacy/"keypilot/reservation.json").exists(),"legacy_recodex_usage_unreconciled")
    receipts=list(snapshot["receipts"])
    # Persisted prior source receipts, not only caller's queue. No new call on missing outcome.
    for _,outcome in claims(root): receipts.extend(outcome["receipts"])
    candidates=_plan(snapshot["picks"],receipts,at,include_targets=True)["actions"]
    matching=[a for a in candidates if (a["source"],a["day"],a["category"])==(source,day,category)]
    require(len(matching)==1 and source in CAPS,"no_due_source_action")
    action=matching[0]
    # A midnight MOV result cannot prove complete relevant dates from one response:
    # hold that pick, pending a reviewed multi-day adapter.
    if source=="mov":
        require(not any(a is not action and a["source"]=="mov" and set(a["targets"])&set(action["targets"]) for a in candidates),"multi_day_mov_requires_adapter")
    claim=reserve(root,writer,snapshot,proof,action,key,at,run_id)
    cards,bad,left,gateway,source_digest=provider(claim,key,proof,opener,clock)
    finish=clock()
    require(finish<utc(claim["reset"]) and (source!="recodex" or finish<utc(claim["gateway_reset"])),"provider_window_ended")
    evidence=evaluate(snapshot,claim,cards,bad,finish)
    result=dict(schema="tt-orchestration-outcome-v1",claim_sha256=digest(claim),status="complete",
                observed=finish.isoformat(),remaining=left,gateway_remaining=gateway,receipts=evidence,
                candidates=len(cards),invalid_ids=len(bad),source_body_sha256=source_digest,
                source_candidates=cards,conflicted_native_ids=sorted(bad),canonical_ready=False)
    writer.write(ROOT/"outcomes"/(run_id+".json"),result)
    return dict(status="complete",attempted=1,events=len(evidence),final_candidates=sum(r["status"]=="final" for r in evidence))

class Writer:
    """Immutable private Git CAS write + exact readback. No rebase or retry."""
    def __init__(self,root,env):
        self.root=root.resolve()
        self.wrapper=Path(__file__).resolve().parent/"scripts/private-git.sh"
        self.env={k:v for k,v in env.items() if k not in (*ALIASES,"ORCHESTRATION_KEY","MOV","ASH_L")}
    def git(self,*args,remote=False):
        cmd=["bash",str(self.wrapper),*args] if remote else ["git",*args]
        try:
            return subprocess.run(cmd,cwd=self.root,env=self.env,check=True,stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL,timeout=120).stdout.decode().strip()
        except (OSError,subprocess.SubprocessError): raise Stop("private_git_failed") from None
    def write(self,path,obj):
        require(path.is_relative_to(ROOT) and not (self.root/path).exists(),"invalid_claim_path")
        require(not self.git("status","--porcelain"),"dirty_state")
        base=self.git("rev-parse","HEAD")
        self.git("fetch","--depth=1","origin","refs/heads/ttbt-state",remote=True)
        require(self.git("rev-parse","FETCH_HEAD")==base,"state_advanced")
        dest=self.root/path
        require(dest.resolve().is_relative_to(self.root/ROOT),"invalid_claim_path")
        dest.parent.mkdir(parents=True,exist_ok=True)
        encoded=json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        with dest.open("x",encoding="utf8") as f: f.write(encoded+"\n")
        self.git("add","--",str(path))
        require(self.git("diff","--cached","--name-only")==str(path),"stage_scope")
        self.git("commit","-m","Record bounded TT source evidence")
        head=self.git("rev-parse","HEAD")
        self.git("push","origin","HEAD:ttbt-state",remote=True)
        self.git("fetch","--depth=1","origin","refs/heads/ttbt-state",remote=True)
        require(self.git("rev-parse","FETCH_HEAD")==head and self.git("show",f"FETCH_HEAD:{path}")==encoded,"readback_failed")

def guard(env):
    expected={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
              "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1",
              "DATA_REPO":"BackstageTalks/TTBT","SPORT_SPLIT_ENABLED":"on",
              "TTBT_SOURCE_RUNNER_ENABLED":"on","OWNER_APPROVAL":"OWNER_APPROVED_TT_SHADOW_RESULT_RUNNER"}
    require(all(env.get(k)==v for k,v in expected.items()) and env.get("SPORT_DATA_TOKEN"),"execution_guard")
    sha=env.get("APPROVED_MAIN_SHA","")
    require(re.fullmatch("[0-9a-f]{40}",sha) and sha==env.get("GITHUB_SHA"),"commit_not_approved")
    # Enabling legacy consumers concurrently is explicitly forbidden.
    require(env.get("TTBT_DAILY")!="enabled" and env.get("TTBT_MOVIODDS")!="on" and env.get("TTBT_RECODEX_HISTORY_ENABLED")!="on"
            and env.get("TTBT_RECODEX_KEY_PILOT_ENABLED")!="on","legacy_consumer_enabled")
    require(env.get("TTBT_SOURCE_EXCLUSIVE_VERIFIED")=="on","legacy_migration_unverified")

def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument("--source",choices=tuple(CAPS),required=True)
    parser.add_argument("--day",required=True)
    parser.add_argument("--category",type=int)
    args=parser.parse_args(argv)
    if os.environ.get("TTBT_SOURCE_RUNNER_ENABLED")!="on":
        print('{"status":"disabled","attempted":0}');return 0
    guard(os.environ)
    root=Path("state")
    snap=root/ROOT/"queue.json"; proof=root/ROOT/"provider-proof.json"
    require(hashfile(snap)==os.environ.get("SNAPSHOT_SHA256") and hashfile(proof)==os.environ.get("PROOF_SHA256"),"private_input_not_approved")
    obj=load(proof)
    require(obj.get("approved_main_sha")==os.environ["GITHUB_SHA"],"proof_commit_mismatch")
    result=run(root,Writer(root,os.environ),load(snap),obj,os.environ.get("ORCHESTRATION_KEY",""),
               os.environ["GITHUB_RUN_ID"],args.source,args.day,args.category)
    print(json.dumps(result));return 0

if __name__=="__main__":
    try: raise SystemExit(main())
    except Exception: raise SystemExit("TT source runner blocked or failed; no retry")
