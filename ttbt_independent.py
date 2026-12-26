"""Prospective independent TT Elite predictions. No prices or TOP publishing."""
from collections import Counter, defaultdict
from datetime import timedelta
import json
from pathlib import Path
from ttbt import LAG, Match, Metrics, Ratings, parse_time
from ttbt_pulse_daily import timestamp, write_once
from ttbt_ledger import load


def prospective(cards, prior, now):
    days = defaultdict(list)
    future = []
    for r in cards.values():
        start, seen = parse_time(r[1]), parse_time(r[10])
        if seen > now or r[8]==r[9]:
            continue
        if r[7]=="final" and start.date()<=now.date()-LAG and start<seen:
            days[start.date()].append(Match(r[0],start.date(),*r[8:10],*r[4:6],None,None))
        elif (r[7]=="scheduled" and now+timedelta(minutes=5)<start<=now+timedelta(hours=24)
              and now-seen<=timedelta(hours=2)):
            future.append(r)
    ratings = Ratings()
    for day in sorted(days):
        ratings.apply(day,sorted(days[day],key=lambda m:m.identity))
    result = {}
    for r in future:
        a,b = r[8:10]
        day = parse_time(r[1]).date()
        if r[0] in prior or not ratings.eligible(a,b,day):
            continue
        e,s = ratings.predict(a,b,day)
        result[r[0]] = dict(start=r[1],ids=[a,b],players=r[2:4],observed=r[10],source=r[11],
                            issued=now.isoformat(),match_a=e,set_a=s,blend_a=(e+s)/2)
    return result


def score(cards, prior, now, v2=False):
    metrics = {k:Metrics() for k in ("match_a","set_a","blend_a")}
    if v2:
        metrics["v2_a"] = Metrics()
    counts = Counter()
    for key,p in prior.items():
        r = cards.get(key)
        if not r or r[1]!=p["start"] or r[8:10]!=p["ids"] or parse_time(p["issued"])>=parse_time(p["start"]):
            counts["excluded_identity_or_time"]+=1
        elif r[7]!="final" or parse_time(r[10])>now:
            counts["pending"]+=1
            if now-parse_time(p["start"])>timedelta(hours=24):
                counts["overdue"]+=1
        else:
            counts["settled"]+=1
            for field,m in metrics.items():
                m.add(p[field],int(r[4]>r[5]))
    return {"research_only":True,"version":"elite-v2-01" if v2 else "elite-independent-v1","issued":len(prior),
            "counts":dict(counts),"metrics":{k:m.summary() for k,m in metrics.items()}}


def update(root, now, v2=False):
    from ttbt_v2 import shadow
    name = "shadow-v2-01" if v2 else "independent"
    cards = load(root/"official.json")
    folder = root/name
    folder.mkdir(exist_ok=True)
    prior = {}
    for path in folder.glob("*.json"):
        batch = load(path)
        if prior.keys() & batch.keys():
            raise ValueError("duplicate prospective forecast")
        prior.update(batch)
    batch = (shadow if v2 else prospective)(cards,prior,now)
    if batch:
        write_once(folder/now.strftime("%Y%m%dT%H%M%SZ.json"),batch)
    report = score(cards,{**prior,**batch},now,v2)
    report.update(as_of=now.isoformat(),new=len(batch))
    (root/f"{name}-score.json").write_text(json.dumps(report,indent=2),encoding="utf8")
    print(report)


if __name__=="__main__":
    import sys
    update(Path("state/elite"),timestamp(), "--v2" in sys.argv)
