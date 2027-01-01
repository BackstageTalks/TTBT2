"""Exact null-only Elite history score activation proposal. Default OFF; no provider/model code."""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import re
from pathlib import Path

TARGET=Path("elite/elite-rich-v3-01/history.json")
SOURCE=Path("research/tdb-apish-enriched/v1/history-enriched.json.gz")
BASE_SHA="710e6b943662aab57c82d9ab2af4710cdc5b51c692032736e3e6dba16264bb18"
SOURCE_SHA="e8e924e698670de22b0e75677be236145e839e5a5defd65107ac8b249c8e4c6d"
OUTPUT_SHA="45ef568d5afd9a4a7d00bcde5c6a6b1731c36fdacd8d1ddc60129ccd195a1a1b"
APPROVAL="OWNER_APPROVED_ELITE_ACTIVE_POINTS_40102"
COUNTS=(51886,9224,49326,40102,161672)

class Stop(ValueError): pass
def require(flag,code):
    if not flag: raise Stop(code)
def sha(raw): return hashlib.sha256(raw).hexdigest()
def pairs(values):
    out={}
    for k,v in values:
        require(k not in out,"duplicate_json_key")
        out[k]=v
    return out
def parse(raw):
    obj=json.loads(raw,object_pairs_hook=pairs)
    require(isinstance(obj,dict) and set(obj)=={"source","cards","scores"} and obj["source"]=="official-elite"
            and isinstance(obj["cards"],dict) and isinstance(obj["scores"],dict),"history_schema")
    return obj
def utc(s):
    v=dt.datetime.fromisoformat(s.replace("Z","+00:00"))
    require(v.utcoffset() is not None,"naive_timestamp")
    return v.astimezone(dt.timezone.utc)
def legal(points,score):
    if not isinstance(score,list) or sorted(score) not in ([0,3],[1,3],[2,3]) or not all(type(v)is int for v in score):return False
    if not isinstance(points,list) or len(points)!=sum(score):return False
    wins=[0,0]
    for q in points:
        if not isinstance(q,list) or len(q)!=2 or any(type(v)is not int or v<0 for v in q):return False
        hi,lo=max(q),min(q)
        if 3 in wins or not (hi==11 and lo<=9 or hi>11 and hi-lo==2):return False
        wins[q[1]>q[0]]+=1
    return wins==score
def validate_cards(obj):
    seen=set()
    for i,r in obj["cards"].items():
        require(isinstance(r,list) and len(r)>=11 and i==r[0] and r[6]=="TT Elite Series" and r[7]=="final"
                and all(isinstance(p,str) and p.startswith("official-elite:") for p in r[8:10]) and r[8]!=r[9]
                and all(type(v)is int for v in r[4:6]) and sorted(r[4:6]) in ([0,3],[1,3],[2,3])
                and utc(r[1])<utc(r[10]),"invalid_card")
        key=(utc(r[1]),tuple(sorted(r[8:10])))
        require(key not in seen,"duplicate_card_identity")
        seen.add(key)
    require(set(obj["scores"])<=set(obj["cards"]) and all(legal(v,obj["cards"][i][4:6]) for i,v in obj["scores"].items()),"invalid_points")
def _validate(active_raw,source_raw,base_sha,source_sha,output_sha,counts):
    require(sha(source_raw)==source_sha,"source_pin_mismatch")
    output=gzip.decompress(source_raw)
    require(sha(output)==output_sha,"output_pin_mismatch")
    enriched=parse(output);validate_cards(enriched)
    cards,before,after,added,added_sets=counts
    require(len(enriched["cards"])==cards and len(enriched["scores"])==after,"output_count_mismatch")
    if sha(active_raw)==output_sha:
        require(active_raw==output,"replay_mismatch")
        return output,dict(status="already_staged",cards=cards,before=after,after=after,added=0,added_sets=0,provider_calls=0)
    require(sha(active_raw)==base_sha,"active_base_pin_mismatch")
    old=parse(active_raw);validate_cards(old)
    require(old["cards"]==enriched["cards"] and old["source"]==enriched["source"],"card_identity_or_ft_changed")
    require(len(old["scores"])==before and all(i in enriched["scores"] and v==enriched["scores"][i] for i,v in old["scores"].items()),"existing_points_changed")
    delta=set(enriched["scores"])-set(old["scores"])
    require(len(delta)==added and sum(len(enriched["scores"][i]) for i in delta)==added_sets,"delta_mismatch")
    return output,dict(status="candidate_ready",cards=cards,before=before,after=after,added=added,added_sets=added_sets,provider_calls=0)
def validate(active_raw,source_raw):
    return _validate(active_raw,source_raw,BASE_SHA,SOURCE_SHA,OUTPUT_SHA,COUNTS)
def safe_path(root,relative):
    p=root/relative
    require(p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root.resolve()),"unsafe_path")
    return p
def guard(env):
    exact={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"workflow_dispatch",
        "GITHUB_RUN_ATTEMPT":"1","SPORT_SPLIT_ENABLED":"on","DATA_REPO":"BackstageTalks/TTBT",
        "TTBT_ELITE_ACTIVE_POINTS_ENABLED":"on","OWNER_APPROVAL":APPROVAL,"APPROVED_SOURCE_SHA256":SOURCE_SHA}
    require(all(env.get(k)==v for k,v in exact.items()),"disabled")
    approved=env.get("APPROVED_MAIN_SHA","")
    require(re.fullmatch(r"[a-f0-9]{40}",approved) and approved==env.get("GITHUB_SHA"),"main_approval_mismatch")
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);mode=p.add_mutually_exclusive_group();mode.add_argument("--perform",action="store_true");mode.add_argument("--preflight",action="store_true");args=p.parse_args(argv)
    try:
        if args.preflight:
            guard(os.environ);print('{"status":"preflight_authorized","provider_calls":0}');return 0
        if not args.perform:
            print(json.dumps({"status":"default_off","expected_delta":COUNTS[3],"provider_calls":0}));return 0
        guard(os.environ);root=Path("state").resolve()
        target,source=safe_path(root,TARGET),safe_path(root,SOURCE)
        old,held=target.read_bytes(),source.read_bytes();output,report=validate(old,held)
        if report["status"]=="candidate_ready":
            require(target.read_bytes()==old and source.read_bytes()==held,"local_source_changed")
            temp=target.with_name(target.name+".active-points-stage")
            with temp.open("xb") as f:f.write(output)
            os.replace(temp,target)
            require(target.read_bytes()==output,"local_readback_mismatch")
        print(json.dumps(report,sort_keys=True));return 0
    except (ValueError,TypeError,KeyError,OSError,EOFError):
        print('{"status":"stopped_safely","provider_calls":0}');return 2
if __name__=="__main__":raise SystemExit(main())
