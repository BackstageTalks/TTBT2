"""Freeze unpriced projections and any verified Pulse experiments separately."""
from datetime import timedelta
from pathlib import Path
from statistics import mean
import json
from ttbt_handicap import MarginModel, margins, actual as margin_actual
from ttbt import parse_time, player
from ttbt_ledger import load
from ttbt_pulse_daily import timestamp, write_once
from ttbt_distributions import Model, history, summary, priced, VERSION


def fresh(row,now):
    return (row.get("bookmaker")=="Fortuna SK" and
            row.get("source","").startswith("https://www.ifortuna.sk/") and
            now+timedelta(minutes=2)<parse_time(row["start_utc"])<=now+timedelta(days=1) and
            now-timedelta(hours=6)<=parse_time(row["provider_updated_at_utc"])<=parse_time(row["retrieved_at_utc"])<=now and
            now-parse_time(row["retrieved_at_utc"])<=timedelta(minutes=10))


def collect(root,code,now,rows):
    elite=code=="elite"
    folder=root/"elite" if elite else root
    cards=load(folder/"official.json") if elite else {}
    model=Model(rows,now.date())
    margin_model=MarginModel(rows,margins(root,code),now.date())
    fixtures={}
    for path in sorted((folder/"issues").glob("*/*.json"))[-3:]:
        for row in load(path).get("board",[]):
            key=(row.get("official") or {}).get("official_event") if elite else row["event_id"]
            if key:
                fixtures[key]=row
    result={}
    for key in (cards if elite else fixtures):
        row=fixtures.get(key)
        if elite:
            r=cards[key]
            if r[7]!="scheduled" or not now-timedelta(hours=2)<=parse_time(r[10])<=now:
                continue
            start,names,ids=r[1],r[2:4],r[8:10]
            if row and (row["start_utc"]!=start or set(row["official"]["ids"])!=set(ids)):
                row=None
        else:
            if not fresh(row,now):
                continue
            start,names=row["start_utc"],[row["player_a"],row["player_b"]]
            ids=list(map(player,names))
        when=parse_time(start)
        if not now+timedelta(minutes=5)<when<=now+timedelta(hours=24):
            continue
        pred=model.predict(*ids,when.date())
        if not pred:
            continue
        record=dict(version=VERSION,league=code,issued=now.isoformat(),start=start,
                    players=names,ids=ids,**summary(pred),offers=[])
        spread=margin_model.predict(*ids)
        if spread:
            pred.update(spread)
            record["margin"]={k:round(sum(d*p for d,p in dist.items()),2) for k,dist in spread.items()}
        if row and fresh(row,now):
            orientation=-1 if elite and row["official"]["ids"]!=ids else 1
            record["offers"]=priced(pred,row.get("totals_markets",[]),orientation)
            if record["offers"]:
                record["pulse"]={k:row[k] for k in ("event_id","betradar_id","source","match_name",
                                                    "retrieved_at_utc","provider_updated_at_utc")}
        result[key]=record
    return result


def update(root,now):
    archive=root/"distributions"
    archive.mkdir(exist_ok=True)
    prior,offers,spreads={},{},{}
    for path in sorted(archive.glob("*.json")):
        batch=load(path)
        spreads.update(batch.get("margins",{}))
        prior.update(batch["forecasts"])
        offers.update(batch["priced"])
    new,quotes,new_spreads={},{},{}
    metrics={}
    excluded=set()
    for code in ("elite","czech"):
        rows=history(root,code,now)
        for key,item in collect(root,code,now,rows).items():
            if key in prior and (item["ids"]!=prior[key]["ids"] or item["start"]!=prior[key]["start"]):
                continue
            if key not in spreads and "margin" in item:
                new_spreads[key]={k:item[k] for k in ("issued","start","ids","margin")}
            if key not in prior:
                new[key]=item
            if key not in offers and item["offers"]:
                quotes[key]=item
        cards=load(root/("elite/official.json" if code=="elite" else "history.json"))
        results={m.identity:(m,g) for m,g in rows}
        settled=[]
        profits=[]
        deltas=margins(root,code)
        by_market={}
        for key,item in {**prior,**new}.items():
            if item["league"]==code and key in cards:
                actual=cards[key]
                if (actual[7]=="final" or actual[1]!=item["start"] or
                       (code=="elite" and actual[8:10]!=item["ids"])):
                    excluded.add(key)
            if item["league"]!=code or key not in results:
                continue
            m,g=results[key]
            r=cards[key]
            if item["ids"]!=[m.a,m.b] or item["start"]!=r[1]:
                continue
            settled.append((abs(len(g)-item["expected_sets"]),abs(sum(g)-item["expected_points"])))
            q=quotes.get(key,offers.get(key))
            if not q or q["ids"]!=item["ids"] or q["start"]!=item["start"]:
                continue
            for offer in q["offers"]:
                kind=offer["kind"]
                if kind.endswith("handicap"):
                    if key not in deltas:
                        continue
                    edge=margin_actual(deltas[key],kind)*offer["orientation"]+offer["line"]
                    correct="HOME" if edge>0 else "AWAY"
                else:
                    actual={"sets":len(g),"points":sum(g),"first_points":g[0]}[kind]
                    correct=str(actual) if kind=="sets" else ("OVER" if actual>offer["line"] else "UNDER")
                profit=offer["odds"]-1 if offer["pick"]==correct else -1
                profits.append(profit)
                by_market.setdefault(kind,[]).append(profit)
        metrics[code]=dict(by_market={k:dict(n=len(v),roi=mean(v),accuracy=mean(p>0 for p in v))
                                      for k,v in by_market.items()},settled=len(settled),sets_mae=mean(s for s,p in settled) if settled else None,
                           points_mae=mean(p for s,p in settled) if settled else None,
                           bets=len(profits),roi=mean(profits) if profits else None)
    if new or quotes or new_spreads:
        write_once(archive/now.strftime("%Y%m%dT%H%M%SZ.json"),dict(forecasts=new,priced=quotes,margins=new_spreads))
    future={k:p for k,p in {**prior,**new}.items() if k not in excluded and now<parse_time(p["start"])<=now+timedelta(days=1)}
    for key,s in {**spreads,**new_spreads}.items():
        if key in future and future[key]["ids"]==s["ids"] and future[key]["start"]==s["start"]:
            future[key]={**future[key],"margin":s["margin"],"margin_issued":s["issued"]}
    active={k:q for k,q in {**offers,**quotes}.items() if k in future and
            now-parse_time(q["pulse"]["retrieved_at_utc"])<timedelta(minutes=10)}
    export=dict(version=VERSION,as_of=now.isoformat(),research_only=True,metrics=metrics,
                forecasts={k:{f:v for f,v in p.items() if f not in ("offers","pulse")} for k,p in future.items()},
                priced=active)
    (root/"sets-points.json").write_text(json.dumps(export,ensure_ascii=False,indent=2),encoding="utf8")
    print("New totals",len(new),"upcoming",len(future),"Pulse matched",len(active))


if __name__=="__main__":
    import sys
    update(Path(sys.argv[1]),timestamp())

