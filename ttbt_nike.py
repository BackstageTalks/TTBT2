"""Pair Pulse Niké SK TT Elite prices with already frozen independent Elo forecasts."""
from collections import Counter
from pathlib import Path
from datetime import timedelta
import re
from ttbt import parse_time, player, Metrics
from ttbt_elite_live import link
from ttbt_ledger import load, write_once
from ttbt_markets import active, odd
from ttbt_pulse_daily import TZ


def validate(r,seen):
    if (r.get("sport")!="table_tennis" or r.get("league")!="TT Elite Series" or r.get("live") is not False
        or not re.fullmatch(r"[1-9][0-9]+",str(r.get("eventId")))
        or not re.fullmatch(r"[1-9][0-9]+",str(r.get("betradarId")))
        or r.get("slug")!="/tipovanie/zapas/"+str(r["eventId"])):
        return
    start,updated=map(parse_time,(r["startTime"],r["updatedAt"]))
    if not seen-timedelta(hours=6)<=updated<=seen<start<=seen+timedelta(days=1):
        return
    markets=[m for m in r["markets"] if active(m) and m.get("canonicalMarket")=="MATCH_RESULT"
             and m.get("period")=="FULL_TIME" and m.get("line") is None]
    if len(markets)!=1:
        return
    m=markets[0]
    mid=str(m.get("marketId"))
    opts=m.get("selections")
    if not mid.isdecimal() or not isinstance(opts,list) or len(opts)!=2:
        return
    values={}
    for opt in opts:
        if not active(opt):
            return
        side=opt.get("canonicalOutcome")
        price=odd(opt.get("odds"))
        oid=opt.get("selectionId","")
        if (side not in ("HOME","AWAY") or not price or not re.fullmatch(mid+r":\d+",oid)
            or player(opt["rawName"])!=player(r[side.lower()]) or opt.get("line") is not None):
            return
        values[side]=(float(price),oid)
    if len(values)!=2 or values["HOME"][1]==values["AWAY"][1]:
        return
    return dict(event_id=str(r["eventId"]),betradar_id=str(r["betradarId"]),market_id=mid,
                start=start.isoformat(),updated=updated.isoformat(),observed=seen.isoformat(),
                names=[r["home"],r["away"]],source="https://www.nike.sk"+r["slug"],
                odds=[values[k][0] for k in ("HOME","AWAY")],
                selections=[values[k][1] for k in ("HOME","AWAY")])


def pair(receipt,cards,predictions,now,review=False,validate=validate,scope=None,book="Niké SK",coverage_root=None):
    seen=parse_time(receipt["observed_utc"])
    if seen>now or (not review and now-seen>timedelta(minutes=10)):
        raise ValueError("unusable receipt time")
    valid=[]
    for r in receipt["body"]["events"]:
        try:
            q=validate(r,seen)
        except (KeyError,AttributeError,TypeError,ValueError):
            continue
        if q:
            valid.append(q)
    ids=Counter(q["event_id"] for q in valid)
    br=Counter(q["betradar_id"] for q in valid)
    unique=[q for q in valid if ids[q["event_id"]]==br[q["betradar_id"]]==1]
    fixtures=[[q["event_id"],"","",q["start"],*q["names"]] for q in unique]
    linked=link(cards,fixtures,seen)
    uses=Counter(ref["official_event"] for ref in linked.values())
    board={}
    for q in unique:
        ref=linked.get(q["event_id"])
        if not ref or uses[ref["official_event"]]!=1:
            continue
        key=ref["official_event"]
        p=predictions.get(key)
        if not p or p["start"]!=q["start"] or set(p["ids"])!=set(ref["ids"]) or parse_time(p["issued"])>seen:
            continue
        rev=p["ids"]!=ref["ids"]
        odds=q["odds"][::-1] if rev else q["odds"]
        a=p["match_a"]
        side=int(a<.5)
        pick=max(a,1-a)>=.60 and odds[side]>=1.50 and parse_time(q["start"])>now+timedelta(minutes=5)
        board[key]=dict(**q,ids=p["ids"],players=p["players"],reversed=rev,ordered_odds=odds,
                        probability_a=a,market_a=odds[1]/sum(odds),forecast_time=p["issued"],
                        selection=p["players"][side],selection_odds=odds[side],candidate=pick)
    try:
        from ttbt_quote_gaps import trace
        trace(coverage_root, book, receipt["body"]["events"], seen, cards, fixtures, linked, scope, board)
    except Exception:
        try:
            if Path('capture').is_dir():
                Path('capture/quote-trace-failed').touch()
        except OSError:
            pass
    try:
        from ttbt_counts import observe
        observe(book, receipt["body"]["events"], seen, cards, fixtures, linked, scope,
                sum(scope is None or i in scope for i in board), len(valid), len(valid)-len(unique), root=coverage_root)
    except Exception:
        pass
    return dict(observed=seen.isoformat(),paired_at=now.isoformat(),review=review,
                counts=dict(valid=len(valid),linked=len(linked),paired=len(board)),board=board)


def record(root,receipt,now,review=False,other_issued=0,scope=None):
    predictions={}
    for path in (root/"independent").glob("*.json"):
        predictions.update(load(path))
    report=pair(receipt,load(root/"official.json"),predictions,now,review)
    # Scope only after the full board identity match, preserving ambiguity checks.
    if scope is not None:
        report['board'] = {i:q for i,q in report['board'].items() if i in scope}
        report['counts']['paired'] = len(report['board'])
    directory=root/"nike"
    directory.mkdir(exist_ok=True)
    prior=[load(path) for path in directory.glob("*.json")]
    claimed={k for batch in prior for k in batch["picks"]}
    for path in (root/"issues").glob("*/*.json"):
        claimed.update(q["official"]["official_event"] for q in load(path)["top"] if q.get("official"))
    used=sum(len(b["picks"]) for b in prior if parse_time(b["paired_at"]).astimezone(TZ).date()==now.astimezone(TZ).date())
    candidates=[k for k,q in report["board"].items() if q["candidate"] and k not in claimed]
    candidates.sort(key=lambda k:-abs(report["board"][k]["probability_a"]-.5))
    report["picks"]=candidates[:max(0,5-used-other_issued)]
    write_once(directory/now.strftime("%Y%m%dT%H%M%SZ.json"),report)
    return report


def evaluate(root):
    cards=load(root/"official.json")
    result={}
    for kind in ("review","prospective"):
        model,market=Metrics(),Metrics()
        profits=[]
        pending=0
        for path in (root/"nike").glob("*.json"):
            report=load(path)
            if report["review"]!=(kind=="review"):
                continue
            for key in report["picks"]:
                q=report["board"][key]
                c=cards.get(key)
                if not c or c[7]!="final" or c[1]!=q["start"] or c[8:10]!=q["ids"]:
                    pending+=1
                    continue
                y=int(c[4]>c[5])
                model.add(q["probability_a"],y)
                market.add(q["market_a"],y)
                profits.append(q["selection_odds"]-1 if (q["probability_a"]>.5)==y else -1)
        result[kind]=dict(pending=pending,model=model.summary(),market=market.summary(),
                          roi=sum(profits)/len(profits) if profits else None)
    return result

def count_picks(root,day):
    return sum(len(r["picks"]) for path in (root/"nike").glob("*.json")
               if parse_time((r:=load(path))["paired_at"]).astimezone(TZ).date()==day)
