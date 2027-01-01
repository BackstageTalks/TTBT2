"""Materialize already-held API.SH TT Elite early 2026 source facts only; no provider calls."""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import zlib
from collections import Counter
from pathlib import Path

UTC=dt.timezone.utc
FIRST,LAST=dt.date(2026,1,1),dt.date(2026,6,15)
PREFIX=Path("research/tdb-elite-apish-early/v1")
MANIFEST=Path("docs/tdb-elite-apish-early-manifest.json")
APPROVAL="OWNER_APPROVED_TDB_ELITE_EARLY_SOURCE_STAGE_50331"
EXPECTED=50331
class Stop(Exception):pass
def require(flag,reason):
    if not flag: raise Stop(reason)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def blob(raw):return hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()
def canonical(obj):return json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
def date(s):return dt.date.fromisoformat(s)
def utc(s):
    v=dt.datetime.fromisoformat(s.replace("Z","+00:00"))
    require(v.utcoffset() is not None,"naive_timestamp")
    return v.astimezone(UTC)
def id_value(x):
    return str(x) if type(x) in (str,int) and re.fullmatch("[1-9][0-9]{0,20}",str(x)) else None
def legal(totals,points):
    if (not isinstance(totals,list) or len(totals)!=2 or not all(type(v)is int for v in totals)
        or sorted(totals) not in ([0,3],[1,3],[2,3]) or not isinstance(points,list)
        or len(points)!=sum(totals)): return False
    won=[0,0]
    for p in points:
        if not isinstance(p,list) or len(p)!=2 or not all(type(v)is int and v>=0 for v in p):return False
        hi,lo=max(p),min(p)
        if max(won)>=3 or not (hi==11 and lo<=9 or hi>11 and hi-lo==2):return False
        won[p[1]>p[0]]+=1
    return won==totals
def safe_read(root,relative):
    path=root/relative
    require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()),"source_path_unverified")
    return path.read_bytes()
def source_rows(raw,source):
    require(blob(raw)==source["git_blob"],"source_blob_mismatch")
    decoded=gzip.decompress(raw)
    require(zlib.crc32(decoded)==source["crc32"],"source_crc_mismatch")
    rows=json.loads(decoded)
    require(isinstance(rows,list) and len(rows)==source["raw_rows"],"source_length_mismatch")
    day=date(source["day"]);out=[];held=Counter();seen=set()
    counts=Counter(finals=0,legalNative=0,legalMissingIds=0,missingPointsNative=0,missingBoth=0)
    for r in rows:
        if not isinstance(r,list) or len(r)<8 or not isinstance(r[4],str) or "elite series" not in r[4].casefold():continue
        require(r[4].casefold()=="tt elite series poland","unexpected_elite_league_label")
        if utc(r[1]).date()!=day or r[5]!="finished":continue
        counts["finals"]+=1
        mid=id_value(r[0]);require(mid and mid not in seen,"duplicate_or_invalid_event")
        seen.add(mid)
        ids=r[8] if len(r)>8 else None
        home,away=(id_value(ids[0]),id_value(ids[1])) if isinstance(ids,list) and len(ids)==2 else (None,None)
        native=bool(home and away and home!=away);good=legal(r[6],r[7])
        field="legalNative" if good and native else "legalMissingIds" if good else "missingPointsNative" if native else "missingBoth"
        counts[field]+=1
        if not (good and native):
            held[field]+=1
            continue
        require(all(isinstance(name,str) and name.strip() for name in r[2:4]),"missing_source_player_name")
        out.append(dict(source="api.sh",source_event_id=mid,source_player_ids=[home,away],
                        source_player_names=r[2:4],scheduled_utc=utc(r[1]).isoformat(),
                        league="TT Elite Series",sets=r[6],points=r[7],
                        source_path=source["path"],source_git_blob=source["git_blob"],canonical_ready=False))
    expected=source["expected"]
    require(all(counts[k]==expected[k] for k in counts),"source_aggregate_changed")
    return out,counts,seen

def no_overlap(root,manifest):
    # Early source-only dates must not overlap any existing authoritative or
    # already materialized Elite dates. Cross-provider native ID is NOT assumed.
    enriched=Path("research/tdb-apish-enriched/v1/history-enriched.json.gz")
    raw=safe_read(root,enriched)
    require(sha(raw)==manifest["enriched_gzip_sha256"],"enriched_archive_changed")
    sets=[json.loads(gzip.decompress(raw))["cards"],json.loads(safe_read(root,Path("elite/official.json")))]
    active=json.loads(safe_read(root,Path("elite/elite-rich-v3-01/history.json")))
    sets.append(active["cards"])
    for cards in sets:
        require(isinstance(cards,dict),"canonical_cards_shape")
        for r in cards.values():
            require(not FIRST<=utc(r[1]).date()<=LAST,"existing_official_date_overlap")
    betdone=json.loads(safe_read(root,Path("research/tdb-betdone-historical/v1/manifest.json")))
    require("TT Elite Series/2026" not in betdone["by_league_year"],"existing_betdone_2026_requires_reconciliation")
    for base in (Path("research/sportsapi365-history/v1/pages/elite"),Path("research/allsports-history/v1/days/1340")):
        if (root/base).exists():
            for p in (root/base).iterdir():
                d=date(p.name[:10])
                require(not FIRST<=d<=LAST,"other_provider_date_overlap")
    require(not (root/PREFIX).exists() and not (root/PREFIX).is_symlink(),"stage_already_exists")

def manifest_provenance(raw_manifest,manifest):
    require(isinstance(raw_manifest,bytes) and json.loads(raw_manifest)==manifest,"manifest_raw_object_mismatch")
    return dict(manifest_sha256=sha(raw_manifest),manifest_raw_bytes=len(raw_manifest),
                manifest_canonical_sha256=sha(canonical(manifest)),manifest_canonical_bytes=len(canonical(manifest)))

def reconstruct(root,raw_manifest):
    manifest=json.loads(raw_manifest)
    provenance=manifest_provenance(raw_manifest,manifest)
    require(manifest.get("schema")=="tdb-elite-apish-early-stage-v1" and manifest.get("canonical_write") is False
            and manifest.get("provider_calls")==0,"manifest_schema")
    sources=manifest["sources"]
    want=[(FIRST+dt.timedelta(days=i)).isoformat() for i in range((LAST-FIRST).days+1)]
    require([x["day"] for x in sources]==want,"manifest_scope")
    no_overlap(root,manifest)
    rows=[];counts=Counter();seen=set()
    for source in sources:
        rel=Path("elite/apish/days")/(source["day"]+".json.gz")
        require(Path(source["path"])==rel,"source_path_scope")
        fresh,total,ids=source_rows(safe_read(root,rel),source)
        require(not seen&ids,"cross_day_native_duplicate")
        seen.update(ids);rows.extend(fresh);counts.update(total)
    require(len(rows)==EXPECTED==manifest["expected"]["eligible"] and
            counts["finals"]==manifest["expected"]["finals"] and len(seen)==counts["finals"],
            "stage_total_changed")
    require(counts["legalMissingIds"]==14 and counts["missingPointsNative"]==74 and counts["missingBoth"]==0,"stage_hold_changed")
    rows.sort(key=lambda r:(r["scheduled_utc"],r["source_event_id"]))
    data=dict(schema="tdb-elite-apish-early-source-v1",source="api.sh",scope=[FIRST.isoformat(),LAST.isoformat()],
              canonical_ready=False,rows=rows)
    raw=gzip.compress(canonical(data),mtime=0)
    report=dict(schema="tdb-elite-apish-early-stage-report-v1",source_days=len(sources),
                counts=dict(counts),source_unique_final_ids=len(seen),eligible=len(rows),canonical_ready=0,
                canonical_write=False,provider_calls=0,artifact_sha256=sha(raw),artifact_bytes=len(raw),
                **provenance,late_scope_not_included=True)
    return raw,report

def guard(env,digest):
    exact={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
           "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1","SPORT_SPLIT_ENABLED":"on",
           "DATA_REPO":"BackstageTalks/TTBT","TTBT_ELITE_APISH_STAGE_ENABLED":"on","OWNER_APPROVAL":APPROVAL}
    require(all(env.get(k)==v for k,v in exact.items()),"stage_disabled")
    approved=env.get("APPROVED_MAIN_SHA","")
    require(re.fullmatch("[a-f0-9]{40}",approved) and approved==env.get("GITHUB_SHA")
            and digest==env.get("APPROVED_MANIFEST_SHA256"),"stage_exact_approval_missing")

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--perform",action="store_true")
    args=p.parse_args(argv)
    try:
        raw_manifest=MANIFEST.read_bytes();manifest=json.loads(raw_manifest)
        if not args.perform:
            print(json.dumps({"state":"dry_run","expected":manifest["expected"],"provider_calls":0,"canonical_write":False}))
            return 0
        guard(os.environ,sha(raw_manifest))
        root=Path("state").resolve()
        data,report=reconstruct(root,raw_manifest)
        folder=root/PREFIX
        folder.mkdir(parents=True,exist_ok=False)
        with (folder/"matches.json.gz").open("xb") as f:f.write(data)
        with (folder/"manifest.json").open("xb") as f:f.write(canonical(report)+b"\n")
        print(json.dumps(report,sort_keys=True));return 0
    except (Stop,ValueError,TypeError,KeyError,OSError):
        print('{"state":"stopped_safely","provider_calls":0,"canonical_write":false}')
        return 2
if __name__=="__main__":raise SystemExit(main())
