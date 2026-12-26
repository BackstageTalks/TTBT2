"""Retrospective Czech research. Estimate totals from 2024 market strength bands."""
import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean
from ttbt import price, read_history, replay
from ttbt_shadow import shadow


def band(q):
    return str(min(8, int(max(q, 1-q)*10)))


def totals(year):
    with open(f"data/{year}.csv", encoding="utf-8-sig") as src:
        for r in csv.DictReader(src, delimiter=";"):
            if r["Tournament"] != "Czech Liga Pro" or not r["Event date"].endswith(str(year)):
                continue
            a,b = (price(r[f"Player {i} closing odds"]) for i in (1,2))
            if not a or not b:
                continue
            try:
                games = [tuple(map(int,r[f"Set {i}"].split(":"))) for i in range(1,6) if r[f"Set {i}"]]
                if not 3 <= len(games) <= 5 or any(min(x,y)<0 or max(x,y)!=max(11,min(x,y)+2) for x,y in games):
                    continue
                wins = sum(x>y for x,y in games)
                if (wins,len(games)-wins) != tuple(map(int,r["Match result (sets)"].split(":"))):
                    continue
                if max(wins,len(games)-wins)!=3 or ((games[-1][0]>games[-1][1]) != (wins==3)):
                    continue
            except ValueError:
                continue
            yield band(b/(a+b)), len(games), sum(map(sum,games))


def benchmark():
    groups = defaultdict(list)
    for k,n,p in totals(2024):
        for key in (k,"all"):
            groups[key].append((n,p))
    model = {k:dict(n=len(rows), sets=mean(n for n,p in rows), points=mean(p for n,p in rows),
                    over_3_5=mean(n>=4 for n,p in rows)) for k,rows in groups.items()}
    sample = list(totals(2025))
    errors = {}
    for name in ("constant","bands"):
        rows = [(model.get(k,model["all"]) if name=="bands" else model["all"],n,p) for k,n,p in sample]
        errors[name] = dict(n=len(rows),sets_mae=mean(abs(m["sets"]-n) for m,n,p in rows),
                            points_mae=mean(abs(m["points"]-p) for m,n,p in rows),
                            brier_over_3_5=mean((m["over_3_5"]-(n>=4))**2 for m,n,p in rows))
    matches,_ = read_history([Path(f"data/{y}.csv") for y in range(2023,2026)],"Czech Liga Pro")
    days = defaultdict(list)
    for m,(e,s),ready in replay(matches):
        if not ready or m.day.year!=2025 or not m.odds_a or not m.odds_b:
            continue
        q = m.odds_b/(m.odds_a+m.odds_b)
        pred = shadow(q,(e+s)/2,1.2,.05)
        prob = max(pred,1-pred)
        odd = m.odds_a if pred>.5 else m.odds_b
        if prob>=.60 and odd>=1.50:
            days[m.day].append((prob,m.identity,(pred>.5)==m.y,(q>.5)==m.y))
    picks = [r for day in days.values() for r in sorted(day, reverse=True)[:5]]
    return dict(train_2024=model, test_2025=errors, top_2025=dict(n=len(picks),days=len(days),
                accuracy=mean(r[2] for r in picks),market_accuracy=mean(r[3] for r in picks),
                mean_prediction=mean(r[0] for r in picks)))


if __name__ == "__main__":
    print(json.dumps(benchmark(),indent=2,sort_keys=True))
