"""Build a self-contained private preview from TTBT state only."""
import base64
import json
from pathlib import Path
from datetime import timedelta
from ttbt_ledger import load, parse_time, timestamp, TZ

HERE = Path(__file__).parent/"table"


def profile(name, key, directory, profiles):
    entry = profiles.get(key,{})
    image = None
    if entry.get("image"):
        path = (directory/entry["image"]).resolve()
        kind = {".png":"png",".jpg":"jpeg",".webp":"webp"}.get(path.suffix.lower())
        if path.is_relative_to(directory.resolve()) and kind and path.is_file() and path.stat().st_size<=100000:
            image = f"data:image/{kind};base64,"+base64.b64encode(path.read_bytes()).decode()
    return dict(name=entry.get("name") or name,image=image,country=entry.get("country"))


def official_score(card, ids, now):
    """Project only a verified final observed after kickoff and no later than now."""
    if card[7] != "final" or not parse_time(card[1]) < parse_time(card[10]) <= now:
        return None
    score = card[4:6]
    if not all(type(x) is int for x in score) or sorted(score) not in ([0,3],[1,3],[2,3]):
        return None
    if ids == card[8:10]:
        return score
    if ids == card[8:10][::-1]:
        return score[::-1]
    return None


def build(root,now):
    day = now.astimezone(TZ).date()
    directory = root/"players"
    profiles = load(directory/"profiles.json") if (directory/"profiles.json").exists() else {}
    people,rows = {},{}
    def person(name,key):
        if key not in people:
            people[key]=profile(name,key,directory,profiles)
        return key
    def in_window(start):
        return -7 <= (parse_time(start).astimezone(TZ).date()-day).days <= 1

    cards = load(root/"elite/official.json")
    from ttbt_api_results import load as agreed_results, overlay
    cards = overlay(cards,agreed_results(root/"elite"),now)
    for path in sorted((root/"elite/independent").glob("*.json")):
        for key,p in load(path).items():
            if not in_window(p["start"]):
                continue
            card=cards.get(key)
            if not card or card[1]!=p["start"] or card[8:10]!=p["ids"]:
                continue
            rows[key]=dict(league="PL",start=p["start"],people=[person(n,i) for n,i in zip(p["players"],p["ids"])],
                probability=p["match_a"],issued=p["issued"],source=p["source"],top=False,
                score=official_score(card,p["ids"],now),model="Elo · bez kurzov")
    for folder,league in [(root,"CZ"),(root/"elite","PL")]:
        finals=load(folder/"history.json")
        for path in sorted((folder/"issues").glob("*/*.json")):
            if path.parent.name < (day-timedelta(days=8)).isoformat():
                continue
            report=load(path)
            for item in report.get("board",[]):
                if not in_window(item["start_utc"]):
                    continue
                ref=item.get("official") or {}
                key=ref.get("official_event",item["event_id"])
                old=rows.get(key,{})
                if old.get("top"):
                    continue
                names=[item["player_a"],item["player_b"]]
                ids=ref.get("ids") or [league+":"+n for n in names]
                card=cards.get(key)
                if card and (card[1]!=item["start_utc"] or set(card[8:10])!=set(ids)):
                    continue
                display=[card[2+card[8:10].index(i)] for i in ids] if card else names
                forecast=item["forecast"]
                prob=old.get("probability")
                if prob is not None and old["people"][0]!=ids[0]:
                    prob=1-prob
                if forecast:
                    prob=forecast["probability"] if forecast["selection"]==names[0] else 1-forecast["probability"]
                final=finals.get(item["event_id"])
                score=final[4:6] if final and final[1:4]==[item["start_utc"],*names] else None
                if card and card[7]=="final":
                    score=official_score(card,ids,now)
                rows[key]=dict(league=league,start=item["start_utc"],people=[person(n,i) for n,i in zip(display,ids)],
                    probability=prob,top=item["decision"]=="issued",score=score,
                    model="TTBT · Pulse" if forecast else old.get("model","Bez predikcie"),
                    issued=item["as_of_utc"] if forecast else old.get("issued"),
                    odds=[item["odds_a"],item["odds_b"]] if item["odds_a"] and item["odds_b"] else None,
                    totals=item.get("totals_markets",[]),observed=item["retrieved_at_utc"],source=item["source"],label=item["match_name"])
    for path in sorted((root/"elite/nike").glob("*.json")):
        report=load(path)
        for key,q in report["board"].items():
            if key not in rows or rows[key]["start"]!=q["start"] or set(rows[key]["people"])!=set(q["ids"]):
                continue
            row=rows[key]
            if row.get("nike",{}).get("pick"):
                continue
            reverse=row["people"]!=q["ids"]
            row["nike"]=dict(odds=q["ordered_odds"][::-1] if reverse else q["ordered_odds"],
                             probability=1-q["probability_a"] if reverse else q["probability_a"],
                             pick=key in report["picks"],observed=q["observed"],issued=q["forecast_time"],
                             source=q["source"],label=" – ".join(q["names"]),selection=q["selection"],
                             review=report["review"],updated=q["updated"])
    if (root/"sets-points.json").exists():
        research=load(root/"sets-points.json")
        for key,d in research["forecasts"].items():
            if key not in rows or rows[key]["start"]!=d["start"]:
                continue
            if d["league"]=="elite" and set(rows[key]["people"])!=set(d["ids"]):
                continue
            if d.get("margin") and d["league"]=="elite" and rows[key]["people"]!=d["ids"]:
                d=dict(d,margin={k:-v for k,v in d["margin"].items()})
            rows[key]["distribution"]=d
            rows[key]["experiment"]=research["priced"].get(key)
    from ttbt_top5 import NAME,summary
    log = root/'elite'/NAME/'top5.json'
    top5 = summary(load(log) if log.exists() else [],cards,now)
    from ttbt_top5 import daily_summary
    daily = log.with_name('daily150.json')
    fixed = daily_summary(load(daily) if daily.exists() else [],cards,now)
    from ttbt_winners import report
    path = log.with_name('winners.json')
    winners = report(load(path) if path.exists() else {},cards,now)
    from ttbt_quality import locks
    winners["receipt_quality"] = locks(winners["items"], now.isoformat())
    from ttbt_leagues import rows as league_rows
    return dict(leagues=league_rows(root),daily150=fixed,top5=top5,winners=winners,schema="ttbt.offline.v1",generated=now.isoformat(),players=people,rows=sorted(rows.values(),key=lambda m:m["start"]))


def render(root,dest,now,only_if_changed=False):
    data = build(root,now)
    snapshot = dest.with_suffix(".json")
    if only_if_changed and dest.is_file() and snapshot.is_file():
        old = load(snapshot)
        if {k:v for k,v in old.items() if k != "generated"} == {k:v for k,v in data.items() if k != "generated"}:
            return False
    # The verified private runtime template must be present before rewriting either output.
    template = (HERE/"preview.html").read_text(encoding="utf8")
    if template.count("__DATA__") != 1:
        raise ValueError("invalid private preview template")
    payload=json.dumps(data,ensure_ascii=False,allow_nan=False).replace("<","\\u003c")
    html = template.replace("__DATA__",payload)
    snapshot.write_text(payload,encoding="utf8")
    dest.write_text(html,encoding="utf8")
    return True


if __name__=="__main__":
    render(Path("state"),Path("state/TTBT.html"),timestamp())
