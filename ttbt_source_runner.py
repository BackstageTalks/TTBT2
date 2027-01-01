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
from ttbt_moviodds import elite_open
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
            value=dict(id=str(row[0]),start=utc(row[1]).isoformat(),players=list(map(str,row[8])),names=row[2:4],score=row[6],league=name)
            if value["id"] in out and out[value["id"]]!=value: bad.add(value["id"])
            out[value["id"]]=value
        except (KeyError,ValueError,TypeError,IndexError,OverflowError,AttributeError):
            event_id=e.get("id") if isinstance(e,dict) else None
            if type(event_id)is int: bad.add(str(event_id))
    return {i:r for i,r in out.items() if i not in bad},bad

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

class Writer:
    """Immutable private Git CAS write + exact readback. Retry only append-only Git writes."""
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
        self.git("fetch","origin","refs/heads/ttbt-state",remote=True)
        if self.git("rev-parse","FETCH_HEAD")!=base:
            self.git("merge","--ff-only","FETCH_HEAD")
        dest=self.root/path
        require(dest.resolve().is_relative_to(self.root/ROOT),"invalid_claim_path")
        dest.parent.mkdir(parents=True,exist_ok=True)
        encoded=json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        with dest.open("x",encoding="utf8") as f: f.write(encoded+"\n")
        self.git("add","--",str(path))
        require(self.git("diff","--cached","--name-only")==str(path),"stage_scope")
        self.git("commit","-m","Record bounded TT source evidence")
        for attempt in range(3):
            try:
                self.git("push","origin","HEAD:ttbt-state",remote=True)
                break
            except Stop:
                if attempt==2:raise
                self.git("pull","--rebase","origin","ttbt-state",remote=True)
        self.git("fetch","origin","refs/heads/ttbt-state",remote=True)
        require(self.git("show",f"FETCH_HEAD:{path}")==encoded,"readback_failed")


import blinq_quota as quota
from ttbt_source_plan import LIVE, CATEGORIES, CATEGORY_ROLE


def target_proof(uid,p):
    codes={name:code for code,name in NAMES.items()}
    league=codes.get(p["league"],p["league"])
    ids=p.get("ids")
    require(league in NAMES and isinstance(ids,list) and len(ids)==2
            and all(isinstance(v,str) and v for v in ids) and ids[0]!=ids[1],
            "invalid_target_identity")
    return digest([uid,league,utc(p["start"]).isoformat(),ids])


def unresolved(ledger, covered, observed):
    codes={name:code for code,name in NAMES.items()}
    picks=[dict(p,id=k,league=codes[p["league"]]) for k,p in ledger.items()
           if k in covered and p["league"] in codes and not p.get("excluded") and p.get("score") is None]
    receipts=[dict(id=p["id"],league=p["league"],source="mov",status="unresolved",
                   observed=observed.isoformat(),target_sha256=target_proof(p["id"],p)) for p in picks]
    return picks,receipts


def valid_mov_proof(mov,uid,p,before):
    """Only a stamped exact v2 completed day-coverage witness can open a chain."""
    try:
        from ttbt_moviodds import dates
        if not (isinstance(mov,dict) and mov.get("schema")==2
                and mov.get("id")==uid and mov.get("league")==p["league"]
                and mov.get("source")=="mov" and mov.get("status")=="unresolved"
                and mov.get("target_sha256")==target_proof(uid,p)
                and mov.get("target_start")==utc(p["start"]).isoformat()
                and isinstance(mov.get("run"),str) and re.fullmatch(r"[1-9][0-9]{0,20}",mov["run"])
                and isinstance(mov.get("mov_snapshot_sha256"),str)
                and re.fullmatch(r"[a-f0-9]{64}",mov["mov_snapshot_sha256"])):
            return False
        days=mov.get("complete_days")
        if (not isinstance(days,list) or not 1<=len(days)<=2 or len(set(days))!=len(days)
                or not all(isinstance(d,str) and dt.date.fromisoformat(d).isoformat()==d for d in days)):
            return False
        started,observed=utc(mov["started"]),utc(mov["observed"])
        return (utc(p["start"])+dt.timedelta(minutes=15)<=started<=observed<=before
                and observed-started<=dt.timedelta(minutes=30)
                and dates(p,started)<=set(days))
    except (Stop,ValueError,TypeError,KeyError,AttributeError):
        return False


def historic_receipts(root,picks,at):
    """Exact immutable prior source attempts; unknown outcome is not permission to retry."""
    targets={p["id"]:p for p in picks};result=[]
    paths=root/ROOT/"claims"
    for f in paths.glob("*.json"):
        claim=load(f)
        source=claim.get("source")
        if source not in ("apish","recodex"):continue
        current=set(claim.get("targets",[])) & targets.keys()
        if not current:continue
        observed=utc(claim["reserved"])
        require(observed<=at,"future_claim")
        saved_path=root/ROOT/"outcomes"/f.name
        saved=load(saved_path) if saved_path.exists() else {}
        exact=saved.get("status")=="complete" and saved.get("claim_sha256")==digest(claim)
        for uid in current:
            p=targets[uid];proof=target_proof(uid,p)
            matches=[r for r in saved.get("receipts",[]) if r.get("id")==uid]
            mov=claim.get("mov_proofs",{}).get(uid)
            if (exact and claim.get("schema")=="tt-orchestration-claim-v2"
                    and isinstance(claim.get("run"),str) and re.fullmatch(r"[1-9][0-9]{0,20}",claim["run"])
                    and claim.get("target_proofs",{}).get(uid)==proof and len(matches)==1
                    and matches[0].get("target_sha256")==proof and matches[0].get("source")==source
                    and matches[0].get("league")==p["league"]
                    and observed<=utc(matches[0]["observed"])<=at
                    and valid_mov_proof(mov,uid,p,observed)
                    and (source!="apish" or (mov["run"]==claim["run"]
                         and observed-utc(mov["observed"])<=dt.timedelta(minutes=30)))):
                result.extend((matches[0],mov))
            else:
                # An incomplete/unstamped witness must never be replaced with
                # today's newer observation; that would falsify source order.
                result.append(dict(id=uid,league=p["league"],source=source,status="pending",observed=observed.isoformat()))
    # MOV finals are private candidates, not canonical settlements. Keep a
    # matching historical final on hold, rather than buying another result.
    for f in (root/ROOT/"outcomes").glob("*.json"):
        saved=load(f)
        if saved.get("source")!="mov" or saved.get("status")!="complete":continue
        for r in saved.get("receipts",[]):
            uid=r.get("id");p=targets.get(uid)
            if (p and r.get("source")=="mov" and r.get("status")=="final"
                    and r.get("league")==p["league"] and r.get("target_sha256")==target_proof(uid,p)
                    and utc(r["observed"])<=at):
                result.append(r)
    return result

def budget(root,alias,at):
    history=[]
    gateway=[]
    for f in (root/ROOT/"claims").glob("*.json"):
        claim=load(f)
        if claim.get("alias")!=alias and claim.get("source")!="recodex":continue
        row=dict(at=utc(claim["reserved"]).timestamp(),count=1)
        outcome=root/ROOT/"outcomes"/f.name
        if outcome.exists():
            result=load(outcome)
            if result.get("status") in ("complete","denied") and result.get("claim_sha256")==digest(claim):
                row.update(result.get("quota",{}))
        if claim.get("source")=="recodex":gateway.append(row)
        if claim.get("alias")==alias:history.append(row)
    start=at.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp()
    if alias=="ASH_L":
        path=root/"elite/apish/state.json"
        book=load(path) if path.exists() else {}
        month=at.strftime("%Y-%m")
        left=book.get("left") if book.get("left_month")==month else None
        used=sum(r["at"]>=start for r in history)
        if any(r.get("credits",1000)<=20 for r in history if r["at"]>=start):
            return 0
        return min(80, left-20 if left is not None else 80,
                   900-book.get("used",{}).get(month,0))-used
    # Charge unresolved grants against the last known shared gateway balance.
    balance=None
    for row in sorted(gateway,key=lambda r:r["at"]):
        if row.get("gateway_reset",0)>at.timestamp():
            balance=row["gateway_left"]
        elif balance is not None:
            balance-=1
    if balance is not None and balance<=0:return 0
    return quota.capacity(history,at.timestamp(),start,20_000_001)


def collect(root,writer,env,covered,clock=now,opener=None):
    opener=opener or build_opener(NoRedirect())
    path=root/"leagues/ledger.json"
    ledger=load(path) if path.exists() else {}
    at=clock()
    require(isinstance(covered,dict) and covered.get("schema")==2
            and covered.get("run")==env["GITHUB_RUN_ID"] and isinstance(covered.get("league"),dict)
            and isinstance(covered.get("elite"),dict) and isinstance(covered.get("days"),list),
            "mov_coverage_unverified")
    started,observed=utc(covered["started"]),utc(covered["at"])
    require(started<=observed<=at and at-observed<=dt.timedelta(minutes=30)
            and len(covered["days"])==len(set(covered["days"])) and 1<=len(covered["days"])<=2
            and all(dt.date.fromisoformat(d).isoformat()==d for d in covered["days"]),"mov_time_unverified")
    from ttbt_moviodds import dates
    ids=set()
    for uid,old in covered["league"].items():
        p=ledger.get(uid)
        if (p and target_proof(uid,p)==target_proof(uid,old)
                and dates(p,started)<=set(covered["days"])):
            ids.add(uid)
    current=elite_open(root,at) if covered["elite"] else {}
    finals=[]
    for uid,old in covered["elite"].items():
        pick=current.get(uid)
        if not pick or any(old[k]!=pick[k] for k in ("ids","start","players")) or not dates(pick,started)<=set(covered["days"]):
            continue
        if old["score"] is not None:
            finals.append(dict(id=uid,league="elite",source="mov",status="final",
                observed=observed.isoformat(),target_sha256=target_proof(uid,pick),candidate_score=old["score"],fixture=old["moviodds"]))
        else:
            ledger[uid]=pick
            ids.add(uid)
    if finals:
        writer.write(ROOT/"outcomes"/(digest([env["GITHUB_RUN_ID"],"mov-elite"])+".json"),
            dict(source="mov",status="complete",canonical_ready=False,receipts=finals,mov_snapshot_sha256=digest(covered)))
    picks,receipts=unresolved(ledger,ids,observed)
    if not picks:return
    mov_proofs={r["id"]:dict(r,schema=2,mov_snapshot_sha256=digest(covered),run=covered["run"],
                complete_days=covered["days"],started=started.isoformat(),
                target_start=utc(next(p["start"] for p in picks if p["id"]==r["id"])).isoformat()) for r in receipts}
    require(all(valid_mov_proof(mov_proofs[p["id"]],p["id"],p,at) for p in picks),"mov_stamp_invalid")
    receipts=list(mov_proofs.values())
    receipts.extend(historic_receipts(root,picks,at))
    blocked=set()
    for source in ("apish","recodex"):
        actions=_plan(picks,receipts,clock(),include_targets=True)["actions"]
        for a in actions:
            if a["source"]!=source:continue
            alias=a["alias"] or "ASH_L"
            key=env.get(alias,"").strip()
            at=clock()
            if alias in blocked or not key or budget(root,alias,at)<=0:continue
            name=digest([env["GITHUB_RUN_ID"],source,a["day"],a["category"]])+".json"
            # Preserve the actual earlier MOV receipt which authorized this source chain.
            # A newer MOV observation must not erase the earlier immutable attempt.
            prior_mov={}
            for uid in a["targets"]:
                p=next(p for p in picks if p["id"]==uid)
                candidates=[r for r in receipts if valid_mov_proof(r,uid,p,at)]
                if source=="recodex":
                    ash_at=min(utc(r["observed"]) for r in receipts if r.get("id")==uid and r.get("source")=="apish" and r.get("status")=="unresolved")
                    candidates=[r for r in candidates if utc(r["observed"])<=ash_at]
                require(bool(candidates),"missing_prior_mov_proof")
                chosen=min(candidates,key=lambda r:utc(r["observed"]))
                prior_mov[uid]=chosen
            claim=dict(a,alias=alias,run=env["GITHUB_RUN_ID"],reserved=at.isoformat(),schema="tt-orchestration-claim-v2",
                target_proofs={uid:mov_proofs[uid]["target_sha256"] for uid in a["targets"]},mov_proofs=prior_mov)
            writer.write(ROOT/"claims"/name,claim)
            try:
                if source=="apish":
                    events,left=ash_fetch(a["day"],key,opener,fresh=True)
                    require(type(left)is int and 0<=left<1000,"invalid_credits")
                    proof=dict(credits=left)
                else:
                    d=dt.date.fromisoformat(a["day"])
                    url=f"https://{HOST}/api/table-tennis/category/{a['category']}/events/{d.day}/{d.month}/{d.year}"
                    req=Request(url,headers={"x-rapidapi-key":key,"x-rapidapi-host":HOST})
                    with opener.open(req,timeout=30) as resp:
                        require(resp.status==200,"unexpected_status")
                        proof=quota.window(resp.headers,clock().timestamp())
                        gateway_left=gate_header(resp.headers,"remaining")
                        seconds=gate_header(resp.headers,"reset")
                        require(0<=gateway_left<gate_header(resp.headers,"limit") and 0<seconds<=32*quota.DAY,
                                "gateway_unverified")
                        proof.update(gateway_left=gateway_left,gateway_reset=clock().timestamp()+seconds)
                        raw=resp.read(20_000_001)
                        require(len(raw)<=20_000_000,"oversize")
                        proof.update(bytes=len(raw))
                        events=json.loads(raw)["events"]
                require(isinstance(events,list),"invalid_events")
                cards,bad=native_rows(events,source,a["day"],a["category"])
            except Exception as exc:
                if source=="recodex" and getattr(exc,"code",None) in (401,403,429):
                    stamp=clock().timestamp()
                    try:
                        until=quota.window(exc.headers,stamp)["reset"]
                    except (ValueError,TypeError,AttributeError):
                        until=stamp+quota.DAY
                    writer.write(ROOT/"outcomes"/name,dict(status="denied",canonical_ready=False,
                                 claim_sha256=digest(claim),quota=dict(blocked=until,end=stamp),receipts=[]))
                # The durable claim stays spent. No evidence authorizes escalation.
                print("::warning::TT source unavailable",alias)
                blocked.add(alias)
                continue
            evidence=evaluate(dict(picks=picks),claim,cards,bad,clock())
            for r in evidence:
                r["target_sha256"]=claim["target_proofs"][r["id"]]
                p=next(x for x in picks if x["id"]==r["id"])
                if p["league"]=="elite" and r["status"]=="unresolved":
                    # Official player IDs and provider IDs belong to different namespaces.
                    # Retain exact ordered name/time matches as research candidates only.
                    expected="TT Elite Series Poland" if source=="apish" else "TT Elite Series"
                    matches=[c for c in cards.values() if c["league"]==expected and
                             utc(c["start"])==utc(p["start"]) and
                             c["names"] in (p["players"],p["players"][::-1])]
                    if matches:
                        r.update(status="conflict",candidate_events=[c["id"] for c in matches])
                    continue
                # Unbound same-time scores cannot establish a final or justify another billable lookup.
                if source=="apish" and not p.get("bindings",{}).get(source) and any(
                        card["start"]==utc(p["start"]).isoformat() and card["league"].startswith(NAMES[p["league"]])
                        and set(card["players"])==set(map(str,p.get("ids",[]))) for card in cards.values()):
                    r["status"]="conflict"
            proof["end"]=clock().timestamp()
            writer.write(ROOT/"outcomes"/name,dict(status="complete",canonical_ready=False,quota=proof,
                         claim_sha256=digest(claim),receipts=evidence,source_candidates=cards))
            receipts.extend(evidence)


def main():
    env=os.environ
    if env.get("TTBT_SOURCE_RUNNER_ENABLED")!="on":return
    require(env.get("GITHUB_REF")=="refs/heads/main" and env.get("GITHUB_REPOSITORY")=="BackstageTalks/TTBT2"
            and env.get("DATA_REPO","").lower()=="backstagetalks/ttbt" and env.get("GITHUB_RUN_ATTEMPT")=="1","guard")
    marker=Path(env["RUNNER_TEMP"])/"mov-covered.json"
    if not marker.exists() or not load(marker):return
    root=Path("state")
    collect(root,Writer(root,env),env,load(marker))


if __name__=="__main__":
    try:main()
    except Exception:raise SystemExit("TT supplement held")
