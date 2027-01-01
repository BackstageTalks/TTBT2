"""Research-only MoviOdds historical results: two fixed UTC days, no canonical writes."""
import argparse
import csv
import datetime as dt
import gzip
import json
import os
import re
import unicodedata
from collections import Counter
from pathlib import Path

UTC = dt.timezone.utc
DAYS = ("2026-10-07", "2026-12-29")
LIMIT = 4500
APPROVAL = "MOV FREE HISTORY 2"
ROOT = Path("research/moviodds-history/v1")
USAGE = Path("leagues/moviodds.json")
LEAGUES = {"TT Elite Series": "elite", "Czech Liga Pro": "czech",
           "TT Cup": "cup", "Setka Cup": "setka"}
DAY_LABELS = {"TT Elite Series Poland": "elite", "Czech Liga Pro Czech Republic": "czech",
              "TT Cup Czech Republic": "cup", "Setka Cup Ukraine": "setka"}

def instant(v):
    t = dt.datetime.fromisoformat(v)
    if t.utcoffset() is None:
        raise ValueError("naive timestamp")
    return t.astimezone(UTC)

def month(now):
    return now.strftime("%Y-%m")

def read(path):
    return json.loads(path.read_text(encoding="utf-8"))

def write(path, data, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x" if exclusive else "w", encoding="utf-8") as f:
        json.dump(data, f, sort_keys=True)

def reserve(state, observed_used, checked, now, run):
    if (type(observed_used) is not int or not 0 <= observed_used <= LIMIT - 2
        or not 0 <= (now - checked).total_seconds() <= 600 or month(checked) != month(now)
        or month(now + dt.timedelta(minutes=5)) != month(now) or not re.fullmatch(r"[0-9]+", run)):
        raise ValueError("fresh Free quota witness required")
    root = state/ROOT
    marker = root/"reservation.json"
    if marker.exists():
        raise ValueError("one-shot scope already reserved")
    old = read(state/USAGE) if (state/USAGE).exists() else {}
    if not isinstance(old, dict):
        raise ValueError("bad shared ledger")
    if old:
        if not isinstance(old.get("month"), str) or type(old.get("calls")) is not int or old["calls"] < 0:
            raise ValueError("bad shared ledger")
        if old["month"] > month(now):
            raise ValueError("unexpected future ledger")
    calls = max(observed_used, old["calls"] if old.get("month") == month(now) else 0)
    if calls + 2 > LIMIT:
        raise ValueError("shared monthly quota exhausted")
    record = dict(schema=1, run=run, days=list(DAYS), month=month(now), reserved=2,
                  observed_used=observed_used, calls_after=calls+2, checked=checked.isoformat(),
                  reserved_at=now.isoformat())
    write(marker, record, exclusive=True)
    write(state/USAGE, dict(month=month(now), calls=calls+2, checked=now.isoformat(),
                            waiting=0, settled=0, failed=True))
    return record

def name(s):
    if not isinstance(s, str):
        raise ValueError("invalid name")
    v = unicodedata.normalize("NFKD", s.casefold())
    words = re.findall(r"[^\W\d_]+", "".join(c for c in v if not unicodedata.combining(c)))
    if len(words) < 2 or any(len(w) < 2 for w in words):
        raise ValueError("abbreviated name")
    return tuple(sorted(words))

def vector(points, final):
    if not isinstance(points, (list, tuple)) or not 3 <= len(points) <= 5:
        return None
    h = a = 0
    out = []
    for i, p in enumerate(points):
        if not isinstance(p, (list,tuple)) or len(p) != 2 or any(type(x) is not int or x < 0 for x in p):
            return None
        x,y = p
        if max(x,y) < 11 or abs(x-y) < 2 or (max(x,y)>11 and abs(x-y)!=2):
            return None
        h += x>y
        a += y>x
        if max(h,a)==3 and i!=len(points)-1:
            return None
        out.append((x,y))
    return tuple(out) if (h,a)==tuple(final) and max(h,a)==3 else None

def score(s):
    if not isinstance(s,str) or not re.fullmatch(r"[0-3]-[0-3]",s):
        raise ValueError("invalid final")
    a,b = map(int,s.split("-"))
    if max(a,b)!=3 or min(a,b)>2:
        raise ValueError("invalid final")
    return (a,b)

def provider_row(r, day):
    if r.get("league") not in LEAGUES or r.get("status") != "finished":
        return None
    uid = r.get("fixture_id")
    if not isinstance(uid,(str,int)) or isinstance(uid,bool) or not str(uid).isascii() or not str(uid).isdigit() or int(uid)<=0:
        raise ValueError("invalid ID")
    t = instant(r["finished_at"])
    if t.date().isoformat()!=day:
        raise ValueError("date mismatch")
    pair = name(r["home"]),name(r["away"])
    if pair[0]==pair[1]:
        raise ValueError("same people")
    final=score(r["final_score"])
    periods=r["periods"]
    if not isinstance(periods,list) or not 3<=len(periods)<=5:
        raise ValueError("period shape")
    points=[]
    for p in periods:
        s=p["score"]
        if not isinstance(s,str) or not re.fullmatch(r"\d{1,3}-\d{1,3}",s):
            raise ValueError("invalid period")
        points.append(tuple(map(int,s.split("-"))))
    v=vector(points,final)
    if v is None:
        raise ValueError("illegal vector")
    return (str(uid),LEAGUES[r["league"]],t,pair,final,v)

def archive_row(uid,league,start,home,away,final,points):
    if not all(type(v) is int and 0<=v<=3 for v in final) or max(final)!=3 or min(final)>2:
        return None
    try:
        pair=name(home),name(away)
        if pair[0]==pair[1]:
            return None
    except ValueError:
        return None
    return (str(uid),league,instant(start),pair,tuple(final),vector(points,final))

def baseline(state,day):
    out=[]
    day_start=instant(day+"T00:00:00Z")
    def add(r):
        if r and day_start-dt.timedelta(minutes=50) <= r[2] < day_start+dt.timedelta(days=1):
            out.append(r)
    if day==DAYS[0]:
        with gzip.open(state/"research/tdb-apish-enriched/v1/history-enriched.json.gz","rt",encoding="utf-8") as f:
            data=json.load(f)
        if data.get("source")!="official-elite" or not isinstance(data.get("cards"),dict) or not isinstance(data.get("scores"),dict):
            raise ValueError("Elite archive schema invalid")
        for uid,r in data["cards"].items():
            if len(r)!=12 or uid!=r[0] or r[6]!="TT Elite Series":
                raise ValueError("Elite card shape")
            if r[7]=="final":
                add(archive_row(uid,"elite",r[1],r[2],r[3],r[4:6],data["scores"].get(uid)))
        with gzip.open(state/"research/tdb-apish-other-three/v1/matches.csv.gz","rt",encoding="utf-8") as f:
            for r in csv.DictReader(f):
                league=LEAGUES.get(r["league"])
                if league in ("czech","cup","setka"):
                    if not r["scheduled_utc"].startswith(("2026-10-06",day)):
                        continue
                    final=(int(r["sets_home"]),int(r["sets_away"]))
                    try:
                        points=[tuple(map(int,p.split("-"))) for p in r["set_scores"].split()]
                    except ValueError:
                        points=None
                    add(archive_row(r["source_match_id"],league,r["scheduled_utc"],r["home_name"],r["away_name"],final,points))
    else:
        for d in ("2026-12-28",day):
            with gzip.open(state/("elite/apish/days/"+d+".json.gz"),"rt",encoding="utf-8") as f:
                rows=json.load(f)
            for r in rows:
                if r[4] in DAY_LABELS and r[5]=="finished":
                    add(archive_row(r[0],DAY_LABELS[r[4]],r[1],r[2],r[3],r[6],r[7]))
    # No same-ID or same-event silent overwrite.
    ids=Counter((r[0],r[1]) for r in out)
    return [r for r in out if ids[r[0],r[1]]==1]

def compare(report,day,arch):
    raw=report.get("results")
    if report.get("state")!="complete" or report.get("http_status")!=200:
        return dict(day=day,status="http_or_transport_failure",http_status=report.get("http_status"))
    if report.get("archive")!="postgres":
        return dict(day=day,status="memory_not_archive" if report.get("archive")=="memory" else "unexpected_archive")
    if not isinstance(raw,list) or type(report.get("reported_count")) is not int or report["reported_count"]!=len(raw):
        return dict(day=day,status="incomplete_payload")
    totals={l:Counter() for l in LEAGUES.values()}
    ids=Counter(str(r.get("fixture_id")) for r in raw if isinstance(r,dict))
    source=[]
    for r in raw:
        l=LEAGUES.get(r.get("league"))
        if l is None:
            continue
        totals[l]["rows"]+=1
        if ids[str(r.get("fixture_id"))]!=1:
            totals[l]["duplicate_id_held"]+=1
            continue
        try:
            a=provider_row(r,day)
            if a is None:
                totals[l]["nonfinal"]+=1
                continue
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
            totals[l]["invalid_held"]+=1
            continue
        totals[l]["legal_unique_finals"]+=1
        source.append(a)
    for r in arch:
        if r[2].date().isoformat()==day:
            totals[r[1]]["baseline_cards"]+=1
            totals[r[1]]["baseline_missing_points"]+=r[5] is None
    # last seen live != kickoff. Full ordered names and feasible delay narrowly select
    # candidates only: no player/event namespace crosswalk, no canonical gain.
    candidates=[]
    for s in source:
        fit=[]
        for a in arch:
            if a[1]!=s[1] or not dt.timedelta(minutes=8)<=s[2]-a[2]<=dt.timedelta(minutes=50):
                continue
            if s[3]==a[3]:
                fit.append((a,s[4],s[5]))
            elif s[3]==a[3][::-1]:
                fit.append((a,s[4][::-1],tuple(p[::-1] for p in s[5])))
        candidates.append((s,fit))
    claimed=Counter((fits[0][0][0],fits[0][0][1]) for _,fits in candidates if len(fits)==1)
    for s,fits in candidates:
        c=totals[s[1]]
        if not fits:
            c["unmatched"]+=1
        elif len(fits)!=1 or claimed[fits[0][0][0],fits[0][0][1]]!=1:
            c["ambiguous_held"]+=1
        else:
            a,final,v=fits[0]
            c["unique_name_time_candidates"]+=1
            if final!=a[4]:
                c["score_conflict_held"]+=1
            elif a[5] is None:
                c["provisional_missing_points_candidates"]+=1
            elif a[5]==v:
                c["existing_vector_agrees"]+=1
            else:
                c["vector_conflict_held"]+=1
    return dict(day=day,status="archive_observed",raw=len(raw),canonical_new=0,
                leagues={l:dict(c) for l,c in totals.items()})

def collect(state,run,key,read_provider,clock):
    r=read(state/ROOT/"reservation.json")
    now=clock()
    if (r.get("run")!=run or r.get("days")!=list(DAYS) or r.get("reserved")!=2
        or r.get("month")!=month(now) or month(now+dt.timedelta(minutes=3))!=month(now)
        or (now-instant(r["checked"])).total_seconds()>600
        or read(state/USAGE).get("calls")!=r.get("calls_after")
        or not isinstance(key,str) or not key.strip()):
        raise ValueError("reservation/proof unavailable")
    path=state/ROOT/"report.json"
    if path.exists():
        raise ValueError("scope already observed")
    # Validate baseline before any data request.
    base={day:baseline(state,day) for day in DAYS}
    report=dict(schema=1,source="MoviOdds",run=run,reserved=2,calls=0,
                canonical_new=0,status="partial",days=[])
    for day in DAYS:
        if clock().date()!=now.date() or (clock()-instant(r["checked"])).total_seconds()>600:
            break
        report["calls"]+=1
        result=read_provider(day,key)
        summary=compare(result,day,base[day])
        q=result.get("quota")
        if q is not None and (q.get("limit")!=5000 or q.get("remaining")!=5000-r["observed_used"]-report["calls"]):
            summary=dict(day=day,status="unexpected_quota",canonical_new=0)
        summary["quota_header_observed"]=q is not None
        report["days"].append(summary)
        # Any refusal, memory fallback, malformed response or nonarchive return stops the run.
        if summary["status"]!="archive_observed":
            break
    if len(report["days"])==2 and all(x["status"]=="archive_observed" for x in report["days"]):
        report["status"]="complete"
    write(path,report,exclusive=True)
    return int(report["status"]!="complete")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("step",choices=("reserve","collect"))
    a=parser.parse_args()
    state=Path("state")
    now=dt.datetime.now(UTC)
    run=os.environ["GITHUB_RUN_ID"]
    if a.step=="reserve":
        reserve(state,int(os.environ["FREE_USED"]),instant(os.environ["FREE_CHECKED"]),now,run)
        return 0
    from moviodds_probe import probe
    return collect(state,run,os.environ.get("MOV"),lambda day,key:probe(day,key,strict=True),lambda:dt.datetime.now(UTC))

if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("MoviOdds historical pilot blocked; private evidence or reservation unavailable")
