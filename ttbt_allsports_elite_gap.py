"""Two exact AllSports PL1340 day queries for known Elite set-point gaps. No canonical writes."""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import subprocess
import unicodedata
from collections import Counter,defaultdict
from pathlib import Path

from allsports_quota_client import AccountClient,Stop
from ttbt_allsports import KEYS,DAILY,KEEP,usage,compact,target,shared_credentials,shared_mode

DAYS=("2026-10-17","2026-10-18")
MISSING={"2026-10-17":198,"2026-10-18":247}
CATEGORY="1340"
PREFIX=Path("research/allsports-elite-gap-pilot/v1")
ARCHIVE=Path("research/tdb-apish-enriched/v1/history-enriched.json.gz")
ARCHIVE_SHA="e8e924e698670de22b0e75677be236145e839e5a5defd65107ac8b249c8e4c6d"
APPROVAL="OWNER_APPROVED_ALLSPORTS_ELITE_GAP_2"
UTC=dt.timezone.utc

def require(flag,reason):
    if not flag:raise Stop(reason)
def now():return dt.datetime.now(UTC)
def sha(b):return hashlib.sha256(b).hexdigest()
def canonical(obj):return json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
def when(s):
    v=dt.datetime.fromisoformat(s.replace("Z","+00:00"))
    require(v.utcoffset() is not None,"naive_utc")
    return v.astimezone(UTC).isoformat()
def identifier(x):
    return str(x) if type(x) in (str,int) and re.fullmatch("[1-9][0-9]{0,20}",str(x)) else None
def legal(totals,points):
    if not isinstance(totals,list) or len(totals)!=2 or not all(type(v)is int for v in totals) or sorted(totals) not in ([0,3],[1,3],[2,3]) or not isinstance(points,list) or len(points)!=sum(totals):return False
    won=[0,0]
    for p in points:
        if not isinstance(p,list) or len(p)!=2 or not all(type(v)is int and v>=0 for v in p):return False
        hi,lo=max(p),min(p)
        if max(won)>=3 or not (hi==11 and lo<=9 or hi>11 and hi-lo==2):return False
        won[p[1]>p[0]]+=1
    return won==totals
def full_name(s):
    if not isinstance(s,str):return None
    plain="".join(c for c in unicodedata.normalize("NFKD",s) if not unicodedata.combining(c)).replace("ł","l").replace("Ł","L").casefold()
    tokens=re.findall("[a-z]+",plain)
    return tuple(sorted(tokens)) if len(tokens)>=2 and all(len(t)>1 for t in tokens) else None
def pairing(start,home,away,score):
    a,b=full_name(home),full_name(away)
    if a is None or b is None or a==b:return None
    flipped=a>b
    return (when(start),tuple(sorted((a,b))),tuple(score[::-1] if flipped else score)),flipped

def load_archive(root):
    path=root/ARCHIVE
    require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()),"archive_missing")
    raw=path.read_bytes()
    require(sha(raw)==ARCHIVE_SHA,"archive_not_pinned")
    obj=json.loads(gzip.decompress(raw))
    require(len(obj["cards"])==51886 and len(obj["scores"])==49326,"archive_counts_changed")
    for day,n in MISSING.items():
        cards=[i for i,r in obj["cards"].items() if r[1].startswith(day) and r[7]=="final"]
        require(sum(i not in obj["scores"] for i in cards)==n,"gap_counts_changed")
    return obj

def normalize(events,day):
    """Archive raw provider compact rows and identify only strict target finals."""
    raw=[];valid=[];counts=Counter()
    for e in events:
        # Preserve provider's complete compact list in standard private day path.
        row=compact(e);raw.append(row)
        counts["raw"]+=1
        t=e.get("tournament") or {};cat=t.get("category") or {}
        if t.get("name")!="TT Elite Series" or cat.get("name")!="Poland":continue
        if type(cat.get("id")) is not int or cat["id"]!=1340:
            counts["held_category"]+=1;continue
        if when(row[1])[:10]!=day:
            counts["adjacent"]+=1;continue
        if row[5]!="finished":
            counts["nonfinal"]+=1;continue
        counts["target_finals"]+=1
        m=identifier(row[0]);players=row[8]
        if (not m or type(e.get("startTimestamp")) is not int or not isinstance(players,list) or len(players)!=2
            or not identifier(players[0]) or not identifier(players[1]) or identifier(players[0])==identifier(players[1])
            or not legal(row[6],row[7])):
            counts["held_invalid"]+=1;continue
        counts["valid_native_points"]+=1;valid.append(row)
    return raw,valid,dict(counts)

def compare(archive,byday):
    official=defaultdict(list)
    for i,r in archive["cards"].items():
        if r[7]!="final" or r[1][:10] not in DAYS:continue
        pair=pairing(r[1],r[2],r[3],r[4:6])
        if pair: official[pair[0]].append((i,pair[1]))
    native_counts=Counter(identifier(r[0]) for day,rows in byday.items() for r in rows)
    mappings=defaultdict(list);counts={day:Counter() for day in byday}
    for day,rows in byday.items():
        for r in rows:
            mid=identifier(r[0])
            if native_counts[mid]!=1:
                counts[day]["duplicate_or_conflict_native"]+=1;continue
            pair=pairing(r[1],r[2],r[3],r[6])
            if not pair:
                counts[day]["missing_full_name"]+=1;continue
            hits=official.get(pair[0],[])
            if len(hits)!=1:
                counts[day]["ambiguous_or_unmatched"]+=1;continue
            uid,flip=hits[0]
            points=[p[::-1] if flip!=pair[1] else p for p in r[7]]
            players=[identifier(x) for x in r[8]]
            if flip!=pair[1]:players.reverse()
            mappings[uid].append((day,mid,players,points,r[1]))
    out=[]
    for uid,rows in mappings.items():
        if len(rows)!=1:
            for day,*_ in rows:counts[day]["ambiguous_or_unmatched"]+=1
            continue
        day,mid,players,pts,start=rows[0]
        if uid in archive["scores"]:
            counts[day]["already_held_exact" if archive["scores"][uid]==pts else "conflict_held"]+=1
            continue
        counts[day]["new_point_candidates"]+=1
        out.append(dict(official_id=uid,provider_id=mid,provider_players_official_order=players,
                        scheduled_utc=when(start),points=pts,canonical_ready=False))
    return {day:dict(c) for day,c in counts.items()},out

def guard(env):
    exact={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
           "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1",
           "DATA_REPO":"BackstageTalks/TTBT","SPORT_SPLIT_ENABLED":"on",
           "TTBT_ALLSPORTS_ELITE_GAP_PILOT_ENABLED":"on","OWNER_APPROVAL":APPROVAL}
    require(all(env.get(k)==v for k,v in exact.items()),"pilot_disabled")
    approved=env.get("APPROVED_MAIN_SHA","")
    require(re.fullmatch("[0-9a-f]{40}",approved) and approved==env.get("GITHUB_SHA"),"exact_approval_missing")
    require(shared_mode(env),"central_quota_not_migrated")
    alias,key=env.get("PL_ALIAS"),env.get("PL_SCOPE_KEY","")
    require(alias in KEYS and key and not any(env.get(k) for k in KEYS) and env.get("SPORT_DATA_TOKEN"),"single_alias_required")
    pepper,token=shared_credentials(env)
    return alias,key,pepper,token

class Writer:
    """Immutable one-path private commit + exact remote binary readback."""
    def __init__(self,root,env):
        self.root=root.resolve()
        self.wrapper=Path(__file__).resolve().parent/"scripts/private-git.sh"
        self.env={k:v for k,v in env.items() if k not in {*KEYS,"PL_SCOPE_KEY","ALLSPORTS_SHARED_QUOTA_PEPPER","ALLSPORTS_QUOTA_TOKEN_TTBT2"}}
    def git(self,*args,remote=False):
        cmd=["bash",str(self.wrapper),*args] if remote else ["git",*args]
        try:return subprocess.run(cmd,cwd=self.root,env=self.env,check=True,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=120).stdout
        except (OSError,subprocess.SubprocessError):raise Stop("private_git_failed") from None
    def write(self,path,raw):
        allowed={Path("research/allsports-history/v1/days/1340")/(day+".json.gz") for day in DAYS}
        require(path in allowed or path in (PREFIX/"reservation.json",PREFIX/"report.json"),"invalid_archive_scope")
        dest=self.root/path
        require(not dest.exists() and not dest.is_symlink() and dest.resolve().is_relative_to(self.root),"archive_exists")
        require(not self.git("status","--porcelain"),"dirty_state")
        base=self.git("rev-parse","HEAD").strip()
        self.git("fetch","--depth=1","origin","refs/heads/ttbt-state",remote=True)
        require(self.git("rev-parse","FETCH_HEAD").strip()==base,"state_advanced")
        dest.parent.mkdir(parents=True,exist_ok=True)
        with dest.open("xb") as f:f.write(raw)
        self.git("add","--",str(path))
        require(self.git("diff","--cached","--name-only").decode().strip()==str(path),"stage_scope")
        self.git("commit","-m","Archive exact bounded Elite source pilot evidence")
        head=self.git("rev-parse","HEAD").strip()
        self.git("push","origin","HEAD:ttbt-state",remote=True)
        self.git("fetch","--depth=1","origin","refs/heads/ttbt-state",remote=True)
        require(self.git("rev-parse","FETCH_HEAD").strip()==head and self.git("show",f"FETCH_HEAD:{path}")==raw,"readback_failed")

def run(root,writer,archive,client,alias,clock=now):
    require(alias in KEYS and not (root/PREFIX).exists() and not (root/PREFIX).is_symlink(),"pilot_already_reserved")
    require(all(not target(root,day,CATEGORY).exists() for day in DAYS),"source_day_already_held")
    at=clock()
    current=usage(root,at.date().isoformat())
    require(current.get(alias,0)+len(DAYS)<=DAILY-KEEP,"local_budget_stop")
    claim=dict(schema="allsports-elite-gap-pilot-v1",dates=list(DAYS),category=CATEGORY,alias=alias,
               archive_sha256=ARCHIVE_SHA,known_missing=MISSING,physical_gets_reserved=2,reserved_utc=at.isoformat(),
               canonical_write=False)
    writer.write(PREFIX/"reservation.json",canonical(claim)+b"\n")
    reports={};byday={};attempted=0
    for day in DAYS:
        require(clock().date()==at.date(),"utc_boundary")
        y,m,d=day.split("-")
        # Central AccountClient performs durable provider-account reserve,
        # exactly one GET and finish; no retry or other-key fallback.
        status,body=client.get(f"/api/table-tennis/category/1340/events/{int(d)}/{int(m)}/{y}")
        attempted+=1
        require(status in (200,204) and isinstance(body,bytes),"provider_response_unverified")
        events=[] if status==204 else json.loads(body).get("events")
        require(isinstance(events,list),"invalid_response")
        raw,valid,counts=normalize(events,day)
        packed=gzip.compress(canonical(raw),mtime=0)
        writer.write(target(root,day,CATEGORY).relative_to(root),packed)
        reports[day]=dict(counts,body_sha256=sha(body),source_gzip_sha256=sha(packed),http_status=status)
        byday[day]=valid
    comparisons,candidates=compare(archive,byday)
    for day,c in comparisons.items():reports[day]["comparison"]=c
    report=dict(schema="allsports-elite-gap-pilot-v1",status="complete",attempted=attempted,
                claim_sha256=sha(canonical(claim)),reports=reports,candidates=candidates,canonical_ready=False)
    writer.write(PREFIX/"report.json",canonical(report)+b"\n")
    return dict(status="complete",attempted=attempted,reports=reports,new_point_candidates=len(candidates),canonical_write=False)

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--perform",action="store_true");args=p.parse_args(argv)
    try:
        if not args.perform:
            print(json.dumps({"state":"dry_run","days":DAYS,"known_missing":MISSING,"physical_gets":0}));return 0
        alias,key,pepper,token=guard(os.environ)
        root=Path("state").resolve();archive=load_archive(root)
        client=AccountClient("TTBT2",alias,key,pepper,token,enabled=True)
        result=run(root,Writer(root,os.environ),archive,client,alias)
        # Aggregate only; response bodies, identities and candidates remain private.
        print(json.dumps(result,sort_keys=True));return 0
    except (Stop,ValueError,TypeError,KeyError,OSError):
        print('{"state":"stopped_safely","canonical_write":false}');return 2
if __name__=="__main__":raise SystemExit(main())
