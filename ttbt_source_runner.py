"""Default-off TT Czech/Cup supplement. No additional API.SH requests.
Only a persisted, exact native result can settle an existing open league pick.
"""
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
from ttbt_apish import compact as ash_compact
from ttbt_leagues import complete as legal, same as same_name, tokens
from ttbt_source_bindings import observations,validate_apish,issuance_proof,LABELS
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
    out={}; bad=set(); encountered=set()
    for e in events:
        try:
            eid=e.get("id")
            if type(eid) is int:
                if eid in encountered:bad.add(str(eid))
                encountered.add(eid)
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
            value=dict(id=str(row[0]),start=utc(row[1]).isoformat(),players=list(map(str,row[8])),names=row[2:4],score=row[6],points=row[7],league=name)
            if value["id"] in out: bad.add(value["id"])
            out[value["id"]]=value
        except (KeyError,ValueError,TypeError,IndexError,OverflowError,AttributeError):
            event_id=e.get("id") if isinstance(e,dict) else None
            if type(event_id)is int: bad.add(str(event_id))
    return {i:r for i,r in out.items() if i not in bad},bad

def legal_native_card(card):
    try:
        score,points=card["score"],card["points"]
        return (isinstance(score,list) and len(score)==2 and all(type(v)is int for v in score)
                and isinstance(points,list)
                and all(isinstance(row,list) and len(row)==2 and all(type(v)is int for v in row) for row in points)
                and legal(score,points))
    except (KeyError,ValueError,TypeError):return False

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
                        card["players"]==b.get("ordered_provider_players") and b.get("sides") in ([0,1],[1,0])
                        and legal_native_card(card)
                        and all(same_name(tokens(p["players"][i]),tokens(card["names"][j])) for i,j in enumerate(b["sides"]))
                        and not any(c["id"]!=event and c["league"]==card["league"] and c["start"]==card["start"]
                                    and set(c["players"])==set(card["players"]) for c in cards.values()))
                    score=[card["score"][j] for j in b["sides"]] if same else None
                if same: base.update(status="final",candidate_score=score,event=event)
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
    def write(self,path,obj,before_append=None):
        require(path.is_relative_to(ROOT) and not (self.root/path).exists(),"invalid_claim_path")
        require(not self.git("status","--porcelain"),"dirty_state")
        base=self.git("rev-parse","HEAD")
        self.git("fetch","origin","refs/heads/ttbt-state",remote=True)
        if self.git("rev-parse","FETCH_HEAD")!=base:
            self.git("merge","--ff-only","FETCH_HEAD")
        if before_append is not None:
            # Recalculate against the exact latest branch before reservation.
            # A competing writer's non-fast-forward push must end this claim,
            # never rebase it under the old budget decision.
            require(before_append(),"admission_changed")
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
                if before_append is not None or attempt==2:raise
                self.git("pull","--rebase","origin","ttbt-state",remote=True)
        self.git("fetch","origin","refs/heads/ttbt-state",remote=True)
        require(self.git("show",f"FETCH_HEAD:{path}")==encoded,"readback_failed")

    def refresh(self):
        require(not self.git("status","--porcelain"),"dirty_state")
        self.git("fetch","origin","refs/heads/ttbt-state",remote=True)
        if self.git("rev-parse","FETCH_HEAD")!=self.git("rev-parse","HEAD"):
            self.git("merge","--ff-only","FETCH_HEAD")

    def settle(self,path,at):
        # Re-read exact durable evidence and the latest ledger. Only the normal
        # settlement fields on still-open proven picks may change.
        self.refresh()
        claim=load(self.root/ROOT/"claims"/path.name)
        outcome=load(self.root/path)
        ledger_path=self.root/"leagues/ledger.json"
        ledger=load(ledger_path)
        if not reconcile_outcome(ledger,claim,outcome,at,path.name,self.root):
            return
        encoded=json.dumps(ledger,ensure_ascii=False,indent=1)
        ledger_path.write_text(encoded,encoding="utf8")
        self.git("add","--","leagues/ledger.json")
        require(self.git("diff","--cached","--name-only")=="leagues/ledger.json","settle_scope")
        self.git("commit","-m","Settle exact verified Czech/Cup result")
        # No rebase or retry of a ledger mutation; an overlapping writer holds.
        self.git("push","origin","HEAD:ttbt-state",remote=True)
        self.git("fetch","origin","refs/heads/ttbt-state",remote=True)
        require(self.git("show","FETCH_HEAD:leagues/ledger.json")==encoded,"settlement_readback_failed")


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


def marker_proof(marker,uid,p,at):
    """Reuse #60's exact original MOV v2 stamp, never a later substitute."""
    try:
        if not (marker["schema"]==2 and isinstance(marker["league"],dict)
                and marker["elite"]=={} and uid in marker["league"]
                and target_proof(uid,marker["league"][uid])==target_proof(uid,p)
                and marker["league"][uid].get("issuance_sha256")==issuance_proof(p)):
            return None
        proof=dict(schema=2,id=uid,league=p["league"],source="mov",status="unresolved",
                   observed=utc(marker["at"]).isoformat(),started=utc(marker["started"]).isoformat(),
                   target_start=utc(p["start"]).isoformat(),target_sha256=target_proof(uid,p),
                   run=marker["run"],complete_days=marker["days"],mov_snapshot_sha256=digest(marker),
                   issuance_sha256=issuance_proof(p))
        return proof if valid_mov_proof(proof,uid,p,at) else None
    except (Stop,ValueError,TypeError,KeyError,AttributeError):return None


def ordinary_witnesses(root,picks,ledger,covered,at):
    """Read immutable ordinary MOV/APISH receipts. Only an observed pending
    native fixture after the original completed MOV read and +75 minutes is
    eligible. No re-query, missing-card inference or stale file mtime.
    """
    packets=list(observations(root,at))
    require(any(x["source"]=="mov" and x["marker"]==covered and x["run"]==covered["run"]
                and x["observed"]==covered["at"] for x in packets),"mov_not_persisted")
    result={}
    for p in picks:
        uid=p["id"]
        movs=[]
        for packet in packets:
            if packet["source"]=="mov" and packet.get("marker",{}).get("run")==packet["run"] and packet.get("marker",{}).get("at")==packet["observed"]:
                m=marker_proof(packet["marker"],uid,p,at)
                if m:movs.append(m)
        witnesses=[]
        for packet in packets:
            if packet["source"]!="apish":continue
            b=validate_apish(packet,uid,p,ledger,at)
            if b is None:continue
            earlier=[m for m in movs if utc(m["observed"])<=utc(packet["started"])]
            if not earlier:continue
            chosen=min(earlier,key=lambda m:utc(m["observed"]))
            witnesses.append((packet,b,chosen))
        if not witnesses or len({digest(b) for _,b,_ in witnesses})!=1:continue
        # Newest qualifying ordinary APISH observation, bound to its true
        # preceding MOV proof. Any conflicting exact mapping holds the pick.
        packet,b,mov=max(witnesses,key=lambda w:utc(w[0]["observed"]))
        result[uid]=(packet,b,mov)
    return result


def claim_bindings(claim,picks,ledger,at):
    """Revalidate every binding against the persisted native APISH row, original
    MOV stamp and whole current ledger, before orienting a returned final.
    """
    bound=[]
    for p in picks:
        uid=p["id"]
        if uid not in claim["targets"]:continue
        packet=claim.get("apish_proofs",{}).get(uid,{})
        m=claim.get("mov_proofs",{}).get(uid,{})
        if (claim.get("target_proofs",{}).get(uid)!=target_proof(uid,p)
                or claim.get("issuance_proofs",{}).get(uid)!=issuance_proof(p)
                or m.get("issuance_sha256")!=issuance_proof(p)
                or not valid_mov_proof(m,uid,p,at)):continue
        b=validate_apish(packet,uid,p,ledger,at)
        if b is None or utc(m["observed"])>utc(packet["started"]) or utc(packet["observed"])>utc(claim["reserved"]):
            continue
        bound.append(dict(p,bindings={"recodex":b}))
    # Two issued picks must never share one native result.
    counts={}
    for p in bound:
        e=p["bindings"]["recodex"]["event"];counts[e]=counts.get(e,0)+1
    return [p for p in bound if counts[p["bindings"]["recodex"]["event"]]==1]


def valid_outcome_checksum(outcome):
    value=outcome.get("outcome_sha256")
    return isinstance(value,str) and value==digest({k:v for k,v in outcome.items() if k!="outcome_sha256"})

def reconcile_outcome(ledger,claim,outcome,at,evidence_name,root):
    """Pure ledger delta, no changes to issued fields. Candidate receipts
    become canonical only after their exact independent identity is verified.
    """
    if (outcome.get("status")!="complete" or not valid_outcome_checksum(outcome)
            or claim.get("source")!="recodex" or claim.get("category")!=1369
            or claim.get("alias")!=LIVE["czech"]
            or claim.get("schema")!="tt-orchestration-claim-v2"
            or outcome.get("claim_sha256")!=digest(claim)
            or evidence_name!=digest([claim["run"],"recodex",claim["day"],claim["category"]])+".json"):return 0
    picks=[dict(p,id=uid,league={"Czech Liga Pro":"czech","TT Cup":"ttcup"}[p["league"]])
           for uid,p in ledger.items() if uid in claim["targets"] and p["league"] in LABELS
           and p["score"] is None and not p.get("excluded") and not p.get("shadow")
           and dt.timedelta(minutes=75)<=at-utc(p["start"])<=dt.timedelta(days=3)]
    bound=claim_bindings(claim,picks,ledger,at)
    if not bound:return 0
    # A second claim of the same target, even one whose response is unknown,
    # invalidates automatic settlement; never choose between billed attempts.
    counts={}
    for f in (root/ROOT/"claims").glob("*.json"):
        c=load(f)
        if c.get("source")=="recodex":
            for uid in set(c.get("targets",[])):counts[uid]=counts.get(uid,0)+1
    bound=[p for p in bound if counts.get(p["id"])==1]
    packets=list(observations(root,at))
    # Exact original observations must still exist in the private receipt
    # archive. A reconstructed or changed marker/packet can never settle.
    bound=[p for p in bound if any(x==claim["apish_proofs"][p["id"]] for x in packets)
           and any(x["source"]=="mov" and x.get("marker",{}).get("run")==x["run"]
                   and x.get("marker",{}).get("at")==x["observed"]
                   and marker_proof(x["marker"],p["id"],p,at)==claim["mov_proofs"][p["id"]]
                   for x in packets)]
    if not bound:return 0
    cards=outcome["source_candidates"]
    narrowed=dict(claim,targets=[p["id"] for p in bound])
    evidence=evaluate(dict(picks=bound),narrowed,cards,set(outcome.get("bad",[])),at)
    count=0
    for r in evidence:
        uid=r["id"]
        matches=[old for old in outcome["receipts"] if old.get("id")==uid]
        if len(matches)!=1 or r["status"]!="final":continue
        old=matches[0]
        if (old.get("status")!="final" or old.get("event")!=r["event"]
                or old.get("candidate_score")!=r["candidate_score"]
                or old.get("target_sha256")!=target_proof(uid,ledger[uid])
                or old.get("issuance_sha256")!=issuance_proof(ledger[uid])
                or not utc(claim["reserved"])<=utc(old["observed"])<=at):continue
        p=ledger[uid]
        # Check once more against any settlement already applied in this batch.
        if p["score"] is not None:continue
        b=validate_apish(claim["apish_proofs"][uid],uid,p,ledger,at)
        if b is None:continue
        p.update(score=r["candidate_score"],settled=at.isoformat(),result_start=b["start"],
                 recodex=r["event"],recodex_observed=old["observed"],recodex_evidence=evidence_name)
        count+=1
    return count


def replay_saved(root,writer,clock=now):
    """Only a previously persisted, independently verified final candidate
    may be replayed. A lost ledger write never becomes another billed request.
    Scan small, recent matching claims before reading their result files.
    """
    writer.refresh()
    path=root/"leagues/ledger.json"
    if not path.exists():return
    ledger=load(path)
    at=clock()
    active={uid for uid,p in ledger.items() if p.get("score") is None
            and not p.get("excluded") and not p.get("shadow") and p.get("league") in LABELS
            and dt.timedelta(minutes=75)<=at-utc(p["start"])<=dt.timedelta(days=3)}
    if not active:return
    candidates=[]; counts={}
    for f in sorted((root/ROOT/"claims").glob("*.json")):
        claim=load(f)
        if (claim.get("source")!="recodex" or not set(claim.get("targets",[]))&active
                or not claim.get("issuance_proofs")):continue
        if not dt.timedelta(0)<=at-utc(claim["reserved"])<=dt.timedelta(days=3):continue
        out=ROOT/"outcomes"/f.name
        if not (root/out).exists():continue
        outcome=load(root/out)
        if (outcome.get("status")!="complete" or not valid_outcome_checksum(outcome)
                or outcome.get("claim_sha256")!=digest(claim)):continue
        finals={r.get("id") for r in outcome.get("receipts",[]) if r.get("id") in active and r.get("status")=="final"}
        if not finals:continue
        candidates.append((out,finals))
        for uid in finals:counts[uid]=counts.get(uid,0)+1
    for out,finals in candidates:
        # Multiple competing receipts for an open target are not arbitrated.
        if any(counts[uid]!=1 for uid in finals):continue
        # The writer fetches latest state, revalidates the *same* claim/result
        # and all issuance/identity proofs, and refuses a non-fast-forward.
        # Neither the source observation nor the issued time is reconstructed.
        writer.settle(out,clock())


def collect(root,writer,env,covered,clock=now,opener=None):
    opener=opener or build_opener(NoRedirect())
    replay_saved(root,writer,clock)
    path=root/"leagues/ledger.json"
    ledger=load(path) if path.exists() else {}
    at=clock()
    require(isinstance(covered,dict) and covered.get("schema")==2
            and covered.get("run")==env["GITHUB_RUN_ID"] and isinstance(covered.get("league"),dict)
            and covered.get("elite")=={},"mov_coverage_unverified")
    started,observed=utc(covered["started"]),utc(covered["at"])
    require(started<=observed<=at and at-observed<=dt.timedelta(minutes=30),"mov_time_unverified")
    picks=[]
    for uid,old in covered["league"].items():
        p=ledger.get(uid)
        if not p or p["league"] not in LABELS or p["score"] is not None or p.get("excluded") or p.get("shadow"):continue
        q=dict(p,id=uid,league={"Czech Liga Pro":"czech","TT Cup":"ttcup"}[p["league"]])
        if marker_proof(covered,uid,q,at):picks.append(q)
    if not picks:return
    witnessed=ordinary_witnesses(root,picks,ledger,covered,at)
    receipts=[marker_proof(covered,p["id"],p,at) for p in picks]
    receipts.extend(historic_receipts(root,picks,at))
    for uid,(packet,b,mov) in witnessed.items():
        p=next(x for x in picks if x["id"]==uid)
        receipts.extend((mov,dict(id=uid,league=p["league"],source="apish",status="unresolved",
                       observed=packet["observed"],target_sha256=target_proof(uid,p))))
    blocked=set(); outcomes=[]
    for a in _plan(picks,receipts,clock(),include_targets=True)["actions"]:
        if a["source"]!="recodex" or a["category"]!=1369:continue
        targets=[uid for uid in a["targets"] if uid in witnessed]
        if not targets:continue
        a=dict(a,targets=targets,events=len(targets))
        alias=a["alias"]; key=env.get(alias,"").strip(); at=clock()
        if alias in blocked or not key or budget(root,alias,at)<=0:continue
        name=digest([env["GITHUB_RUN_ID"],"recodex",a["day"],a["category"]])+".json"
        claim=dict(a,alias=alias,run=env["GITHUB_RUN_ID"],reserved=at.isoformat(),schema="tt-orchestration-claim-v2",
                   target_proofs={uid:target_proof(uid,ledger[uid]) for uid in targets},
                   issuance_proofs={uid:issuance_proof(ledger[uid]) for uid in targets},
                   mov_proofs={uid:witnessed[uid][2] for uid in targets},
                   apish_proofs={uid:witnessed[uid][0] for uid in targets})
        # Exact branch and local account admission are revalidated before the
        # unique durable claim. Unknown shared gateway/enrollment remains HOLD
        # for deployment; no competing runner or account pooling is allowed.
        def admit():
            latest=load(path)
            if budget(root,alias,clock())<=0:return False
            if any(set(load(f).get("targets",[]))&set(targets) and load(f).get("source")=="recodex"
                   for f in (root/ROOT/"claims").glob("*.json")):return False
            return all(uid in latest and latest[uid]["score"] is None and not latest[uid].get("excluded")
                       and target_proof(uid,latest[uid])==claim["target_proofs"][uid]
                       and issuance_proof(latest[uid])==claim["issuance_proofs"][uid]
                       and validate_apish(claim["apish_proofs"][uid],uid,latest[uid],latest,clock())
                       for uid in targets)
        writer.write(ROOT/"claims"/name,claim,before_append=admit)
        try:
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
            cards,bad=native_rows(events,"recodex",a["day"],a["category"])
        except Exception as exc:
            if getattr(exc,"code",None) in (401,403,429):
                stamp=clock().timestamp()
                try:until=quota.window(exc.headers,stamp)["reset"]
                except (ValueError,TypeError,AttributeError):until=stamp+quota.DAY
                writer.write(ROOT/"outcomes"/name,dict(status="denied",canonical_ready=False,
                             claim_sha256=digest(claim),quota=dict(blocked=until,end=stamp),receipts=[]))
            # The durable claim stays spent. No repeat or automatic escalation.
            print("::warning::TT source unavailable",alias)
            blocked.add(alias)
            continue
        stamp=clock()
        bound=claim_bindings(claim,picks,ledger,stamp)
        narrowed=dict(claim,targets=[p["id"] for p in bound])
        evidence=evaluate(dict(picks=bound),narrowed,cards,bad,stamp)
        # An absent/changed native identity remains private, never substitutes
        # a later meeting. Preserve every attempted target even if unbound.
        for uid in targets:
            if not any(r["id"]==uid for r in evidence):
                p=next(x for x in picks if x["id"]==uid)
                evidence.append(dict(id=uid,league=p["league"],source="recodex",status="conflict",observed=stamp.isoformat()))
        for r in evidence:
            r["target_sha256"]=claim["target_proofs"][r["id"]]
            r["issuance_sha256"]=claim["issuance_proofs"][r["id"]]
        proof["end"]=clock().timestamp()
        out=ROOT/"outcomes"/name
        packet=dict(status="complete",canonical_ready=False,quota=proof,
                    claim_sha256=digest(claim),receipts=evidence,source_candidates=cards,bad=sorted(bad))
        writer.write(out,dict(packet,outcome_sha256=digest(packet)))
        if any(r["status"]=="final" for r in evidence):outcomes.append(out)
    # Durable evidence first, then compare-and-set only exact open ledger rows.
    # No provider retry even if this separate local/remote settlement fails.
    for out in outcomes:writer.settle(out,clock())

def main():
    env=os.environ
    if env.get("TTBT_SOURCE_RUNNER_ENABLED")!="on":return
    require(env.get("GITHUB_REF")=="refs/heads/main" and env.get("GITHUB_REPOSITORY")=="BackstageTalks/TTBT2"
            and env.get("DATA_REPO","").lower()=="backstagetalks/ttbt" and env.get("GITHUB_RUN_ATTEMPT")=="1","guard")
    marker=Path(env["RUNNER_TEMP"])/"mov-covered.json"
    root=Path("state")
    writer=Writer(root,env)
    if not marker.exists() or not load(marker):
        replay_saved(root,writer)
        return
    collect(root,writer,env,load(marker))


if __name__=="__main__":
    try:main()
    except Exception:raise SystemExit("TT supplement held")
