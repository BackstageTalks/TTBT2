"""Exact native TT league witnesses for the existing MOV/API.SH collection.
No network I/O; no inference from file mtimes, merged cached day lists or names alone.
"""
import datetime as dt
import hashlib
import json
import re
from pathlib import Path

# Only these two live leagues have the same proven native event/participant
# namespace in the existing API.SH archive and SofaScore-style day list.
LABELS={"Czech Liga Pro":"Czech Liga Pro Czech Republic","TT Cup":"TT Cup Czech Republic"}
CODES={"Czech Liga Pro":"czech","TT Cup":"ttcup"}
NAMES={v:k for k,v in CODES.items()}
OBS=Path("leagues/source-observations-v1")
HOUR=dt.timedelta(hours=1)
UTC=dt.timezone.utc

def utc(v):
    if not isinstance(v,str):raise ValueError("invalid UTC stamp")
    t=dt.datetime.fromisoformat(v.replace("Z","+00:00"))
    if t.utcoffset()!=dt.timedelta(0):raise ValueError("invalid UTC offset")
    return t

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()

def target_proof(uid,p):
    league=CODES.get(p["league"],p["league"])
    ids=p["ids"]
    if not (isinstance(uid,str) and uid and isinstance(ids,list) and len(ids)==2
            and all(isinstance(v,str) and v for v in ids) and ids[0]!=ids[1]):
        raise ValueError("invalid identity")
    return digest([uid,league,utc(p["start"]).isoformat(),ids])

def issuance_proof(p):
    """Pin the complete issued record, apart from settlement-only fields and
    adapter keys. Even a reissue with the same native pair/start must HOLD.
    """
    fields={k:v for k,v in p.items() if k not in
            {"id","bindings","score","settled","result_start","moviodds","last_live",
             "recodex","recodex_observed","recodex_evidence"}}
    fields["league"]=NAMES.get(fields["league"],fields["league"])
    fields["start"]=utc(fields["start"]).isoformat()
    fields["issued"]=utc(fields["issued"]).isoformat()
    return digest(fields)

def native_id(value):
    if type(value) is int and value>0:return str(value)
    if isinstance(value,str) and re.fullmatch(r"[1-9][0-9]*",value):return value
    raise ValueError("invalid native ID")

def run_ok(v):
    return isinstance(v,str) and re.fullmatch(r"[1-9][0-9]{0,20}",v) is not None

def exact_binding(uid,p,ledger,rows):
    """Reuse the existing nearest-one-meeting rule, strengthened to exact
    native event, UTC and participant IDs; names are only a cross-check.
    An ambiguous/simultaneous/consumed row never creates a binding.
    """
    from ttbt_leagues import same,tokens
    try:
        league=NAMES.get(p["league"],p["league"])
        start=utc(p["start"]); ids=[native_id(v) for v in p["ids"]]
        if (league not in LABELS or len(ids)!=2 or len(set(ids))!=2
                or p.get("score") is not None or p.get("excluded") or p.get("shadow")
                or utc(p["issued"])>=start or len(p["players"])!=2):
            return None
        found=[]
        duplicates={}
        for row in rows:
            try:
                eid=native_id(row[0]); duplicates[eid]=duplicates.get(eid,0)+1
                rid=[native_id(v) for v in row[8]]
                if (row[4]==LABELS[league] and utc(row[1])==start
                        and len(rid)==2 and set(rid)==set(ids)):
                    found.append((eid,rid,row))
            except (KeyError,IndexError,ValueError,TypeError,AttributeError):continue
        if len(found)!=1:return None
        eid,rid,row=found[0]
        if duplicates[eid]!=1 or (p.get("fixture") and native_id(p["fixture"])!=eid):
            return None
        sides=[rid.index(v) for v in ids]
        if any(not same(tokens(p["players"][i]),tokens(row[2+j])) for i,j in enumerate(sides)):
            return None
        for other,q in ledger.items():
            if other==uid:continue
            if str(q.get("fixture") or "")==eid or str(q.get("recodex") or "")==eid:
                return None
            if NAMES.get(q["league"],q["league"])!=league or set(q["ids"])!=set(p["ids"]):
                continue
            other_start=utc(q["start"])
            if (abs(start-other_start)==dt.timedelta(0)
                    or q.get("result_start") and utc(q["result_start"])==start
                    or q.get("moviodds") and abs(start-other_start)<=2*HOUR):
                return None
        return dict(event=eid,start=start.isoformat(),provider_league=league,
                    ordered_provider_players=rid,sides=sides,verified=True)
    except (KeyError,IndexError,ValueError,TypeError,AttributeError):
        return None

def save(root,packet):
    source=packet["source"]; run=packet["run"]
    if source not in ("mov","apish") or not run_ok(run):return
    day=utc(packet["observed"]).date().isoformat()
    dest=root/OBS/(f"{source}-{day}-{run}-{digest(packet)}.json")
    dest.parent.mkdir(parents=True,exist_ok=True)
    encoded=json.dumps(packet,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if dest.exists():
        if dest.read_text(encoding="utf8")!=encoded+"\n":raise ValueError("observation changed")
        return
    with dest.open("x",encoding="utf8") as f:f.write(encoded+"\n")
    return dest

def record_mov(root,marker):
    # The complete marker is stored without rewriting its actual read timestamps.
    if marker.get("schema")!=2 or not run_ok(marker.get("run")):return
    return save(root,dict(schema=1,source="mov",run=marker["run"],observed=marker["at"],marker=marker))

def record_apish(root,run,day,started,observed,rows,ledger):
    """Call only from the ordinary fresh API.SH league fetch, BEFORE merging
    older rows. A failed/empty/partially decoded response cannot be a witness.
    Need one exact native *present pending* card, not a missing or invalid final.
    """
    if not run_ok(run) or not rows or observed<started or observed-started>dt.timedelta(minutes=5):return
    targets={}
    for uid,p in ledger.items():
        try:
            if p["league"] not in LABELS or utc(p["start"]).date().isoformat()!=day:continue
            if observed<utc(p["start"])+dt.timedelta(minutes=75):continue
            b=exact_binding(uid,p,ledger,rows)
            if b is None:continue
            raw=next(row for row in rows if native_id(row[0])==b["event"])
            if raw[5] not in ("notstarted","inprogress","interrupted"):continue
            targets[uid]=dict(target_sha256=target_proof(uid,p),issuance_sha256=issuance_proof(p),binding=b,row=raw)
        except (KeyError,ValueError,TypeError,StopIteration,IndexError):continue
    if not targets:return
    return save(root,dict(schema=1,source="apish",run=run,day=day,
                started=started.isoformat(),observed=observed.isoformat(),
                snapshot_sha256=digest(rows),targets=targets))

def observations(root,at):
    # Bounded by the existing three-day lateness window; read only exact
    # content-addressed observations of completed ordinary jobs.
    for i in range(4):
        day=(at.date()-dt.timedelta(days=i)).isoformat()
        for f in sorted((root/OBS).glob(f"*-{day}-*.json")):
            packet=json.loads(f.read_text(encoding="utf8"))
            if not (packet.get("schema")==1 and packet.get("source") in ("mov","apish")
                    and run_ok(packet.get("run"))
                    and utc(packet["observed"]).date().isoformat()==day
                    and utc(packet["observed"])<=at
                    and f.name==f'{packet["source"]}-{day}-{packet["run"]}-{digest(packet)}.json'):
                raise ValueError("invalid persisted observation")
            yield packet

def validate_apish(packet,uid,p,ledger,at):
    try:
        start=utc(p["start"]); started,observed=utc(packet["started"]),utc(packet["observed"])
        if not (packet.get("schema")==1 and packet["source"]=="apish" and run_ok(packet["run"])
                and packet["day"]==start.date().isoformat()
                and start<=started<=observed<=at
                and observed-started<=dt.timedelta(minutes=5)
                and observed>=start+dt.timedelta(minutes=75)
                and re.fullmatch(r"[a-f0-9]{64}",packet["snapshot_sha256"])):
            return None
        proof=packet["targets"][uid]
        if proof["target_sha256"]!=target_proof(uid,p) or proof.get("issuance_sha256")!=issuance_proof(p):return None
        row=proof["row"]
        if row[5] not in ("notstarted","inprogress","interrupted"):return None
        b=exact_binding(uid,p,ledger,[row])
        if b is None or b!=proof["binding"]:return None
        return b
    except (KeyError,IndexError,TypeError,AttributeError,ValueError):return None
