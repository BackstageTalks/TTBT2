"""Read-only adapter: actual issued TT league and Elite records, no fuzzy identities."""
import argparse
import datetime as dt
import gzip
import json
import re
from pathlib import Path
from ttbt_source_consumers import load,utc,now

LEAGUES={"Czech Liga Pro":"czech","TT Cup":"ttcup","Setka Cup":"setka"}
LABELS={"czech":"Czech Liga Pro Czech Republic","ttcup":"TT Cup Czech Republic","setka":"Setka Cup Ukraine"}
def native(v):
    return isinstance(v,(str,int)) and not isinstance(v,bool) and re.fullmatch("[1-9][0-9]*",str(v)) is not None
def valid_score(s):
    return isinstance(s,(tuple,list)) and len(s)==2 and all(type(v)is int and 0<=v<=3 for v in s) and max(s)==3 and min(s)<=2
def start(v):
    t=dt.datetime.fromisoformat(v)
    if t.utcoffset() is None: raise ValueError("naive start")
    return t.astimezone(dt.timezone.utc).isoformat()
def league_binding(p,league,rows):
    # Only specific fixture binding already established when issued; no surname/initial.
    if not native(p.get("fixture")) or not all(native(v) for v in p["ids"]):
        return {}
    found=[r for r in rows if str(r[0])==str(p["fixture"])]
    if len(found)!=1:
        return {}
    r=found[0]
    if (r[4]!=LABELS[league] or start(r[1])!=start(p["start"]) or len(r[8])!=2
        or not all(native(x) for x in r[8]) or len(set(map(str,r[8])))!=2):
        return {}
    pair=list(map(str,r[8])); ids=list(map(str,p["ids"]))
    sides=[0,1] if ids==pair else [1,0] if ids==pair[::-1] else None
    if sides is None:
        return {}
    return {"apish":dict(verified=True,event=str(r[0]),start=start(r[1]),provider_league=r[4],
                         ordered_provider_players=pair,sides=sides)}

def build(ledger,batches,winners,cards,api_rows,rows,at):
    picks={}; held=0; invalid=0
    for uid,p in ledger.items():
        try:
            league=LEAGUES[p["league"]]
            if not isinstance(uid,str) or not uid.startswith("fortuna:") or len(p["ids"])!=2 or len(set(p["ids"]))!=2:
                raise ValueError()
            st=start(p["start"]); score=p.get("score")
            if score is not None and not valid_score(score):
                raise ValueError()
            b=league_binding(p,league,rows)
            picks[uid]=dict(id=uid,league=league,start=st,score=score,excluded=bool(p.get("excluded")),bindings=b)
            held+=not b and score is None and not p.get("excluded")
        except (ValueError,TypeError,KeyError,IndexError):
            invalid+=1
    elite={}
    for b in [*batches,dict(picks=winners)]:
        for uid,p in b["picks"].items():
            try:
                c=cards[uid]
                if (not re.fullmatch("official-elite:[0-9]+:[0-9]+",uid)
                    or c[1]!=p["start"] or list(c[8:10])!=list(p["ids"]) or len(set(p["ids"]))!=2):
                    raise ValueError()
                st=start(p["start"])
                q=api_rows.get(uid,{})
                score=list(c[4:6]) if c[7]=="final" and valid_score(c[4:6]) else None
                if score is None and q.get("start")==c[1] and q.get("ids")==c[8:10] and valid_score(q.get("score")) and utc(st)<utc(q["agreed"])<=at:
                    score=q["score"]
                x=dict(id=uid,league="elite",start=st,score=score,excluded=False,bindings={})
                if uid in elite and elite[uid]!=x:
                    raise ValueError()
                elite[uid]=x
            except (ValueError,TypeError,KeyError,IndexError):
                invalid+=1
                elite.pop(uid,None)
    held+=sum(p["score"] is None for p in elite.values())
    picks.update(elite)
    # No independent full receipt/CDB crosswalk proof; deliberately cannot execute #50.
    return dict(schema="tt-normalized-queue-v1",as_of=at.isoformat(),complete=False,
                picks=sorted(picks.values(),key=lambda x:x["id"]),receipts=[],
                diagnostic=dict(invalid=invalid,unbound_open=held,settled=sum(p["score"] is not None for p in picks.values())))

def snapshot(state,at):
    from ttbt_rich import NAME
    elite=state/"elite"
    rows=[]
    for p in sorted((state/"leagues").glob("open-*.json.gz")):
        rows.extend(json.loads(gzip.decompress(p.read_bytes())))
    # Include immutable dated API.SH files; duplicates are conservatively held.
    for p in sorted((elite/"apish/days").glob("20??-??-??.json.gz")):
        rows.extend(json.loads(gzip.decompress(p.read_bytes())))
    return build(load(state/"leagues/ledger.json"),load(elite/NAME/"daily150.json"),
                 load(elite/NAME/"winners.json") if (elite/NAME/"winners.json").exists() else {},
                 load(elite/"official.json"),load(elite/"api-results.json") if (elite/"api-results.json").exists() else {},rows,at)
def main():
    a=argparse.ArgumentParser()
    a.add_argument("--state",type=Path,required=True)
    a.add_argument("--private-output",type=Path,required=True)
    args=a.parse_args()
    result=snapshot(args.state,now())
    with args.private_output.open("x",encoding="utf-8") as f:
        json.dump(result,f,sort_keys=True)
    # Only aggregate numbers; private output never GitHub artifact/public.
    print(json.dumps(result["diagnostic"]))
if __name__=="__main__":
    try:
        main()
    except Exception:
        raise SystemExit("TT private queue adapter blocked")
