"""Independent, pre-match distributions for best-of-five table tennis."""
from collections import Counter, defaultdict
from datetime import date
from statistics import mean
from math import log
from pathlib import Path
import json

from ttbt import Ratings, Match, LAG, elo, parse_time, player
from ttbt_ledger import load
from ttbt_pulse_daily import timestamp

VERSION = "sets-points-v1"
K = (3,4,5)


def history(root,code,now):
    elite = code=="elite"
    rows = load(root/("elite/official.json" if elite else "history.json"))
    points = load(root/"elite/points.json") if elite else {}
    output = []
    for key,r in rows.items():
        if r[7]!="final" or parse_time(r[10 if elite else 8])>now:
            continue
        if elite:
            a,b = r[8:10]
            games = points.get(key)
        else:
            a,b = map(player,r[2:4])
            games = [int(x)+int(y) for x,y in zip(r[13].split(";"),r[14].split(";"),strict=True)]
        if not games or len(games)!=sum(r[4:6]) or any(t<11 for t in games):
            continue
        output.append((Match(key,parse_time(r[1]).date(),a,b,*r[4:6],None,None),games))
    return sorted(output,key=lambda x:(x[0].day,x[0].identity))


class Model:
    def __init__(self,rows,day):
        self.ratings=Ratings()
        self.days=defaultdict(list)
        self.totals=defaultdict(Counter)
        self.first=Counter()
        self.players=defaultdict(Counter)
        for match,games in rows:
            if match.day>day-LAG:
                continue
            self.days[match.day].append(match)
            self.totals[len(games)][sum(games)]+=1
            self.first[games[0]]+=1
            for key in (match.a,match.b):
                self.players[key][games[0]]+=1
        for d in sorted(self.days):
            self.ratings.apply(d,self.days[d])
        self.n=self.first.total()

    def predict(self,a,b,day,baseline=False):
        if not self.ratings.eligible(a,b,day) or any(not self.totals[k] for k in K):
            return None
        ratings=self.ratings
        q=elo(ratings.effective(ratings.sets,a,day)-ratings.effective(ratings.sets,b,day))
        u=q*(1-q)
        theoretical={3:1-3*u,4:3*u*(1-2*u),5:6*u*u}
        weight=0 if baseline else .35
        probs={k:(1-weight)*self.totals[k].total()/self.n+weight*theoretical[k] for k in K}
        points=Counter()
        for k,dist in self.totals.items():
            for value,count in dist.items():
                points[value]+=probs[k]*count/dist.total()
        first={g:n/self.n for g,n in self.first.items()}
        if not baseline:
            first={g:mean((self.players[x][g]+60*p)/(self.players[x].total()+60) for x in (a,b))
                   for g,p in first.items()}
        return dict(sets=probs,points=points,first_points=first)


def expectation(dist):
    return sum(int(k)*p for k,p in dist.items())


def over(dist,line):
    return sum(p for k,p in dist.items() if int(k)>line)


def losses(pred,games):
    n=len(games)
    return dict(sets_mae=abs(expectation(pred["sets"])-n),
                exact_accuracy=int(max(K,key=pred["sets"].get)==n),
                exact_logloss=-log(max(1e-12,pred["sets"][n])),
                points_mae=abs(expectation(pred["points"])-sum(games)),
                first_mae=abs(expectation(pred["first_points"])-games[0]),
                over_3_5_brier=(over(pred["sets"],3.5)-(n>3.5))**2,
                over_74_5_brier=(over(pred["points"],74.5)-(sum(games)>74.5))**2,
                first_18_5_brier=(over(pred["first_points"],18.5)-(games[0]>18.5))**2)


def backtest(rows,begin,end):
    scores=defaultdict(list)
    eligible=Counter(all=0,paired=0)
    for day in sorted({m.day for m,g in rows if begin<=m.day<=end}):
        model=Model(rows,day)
        for m,games in rows:
            if m.day!=day:
                continue
            eligible["all"]+=1
            pred=model.predict(m.a,m.b,day)
            if not pred:
                continue
            eligible["paired"]+=1
            scores["model"].append(losses(pred,games))
            scores["league"].append(losses(model.predict(m.a,m.b,day,True),games))
    return dict(history=len(rows),coverage=dict(eligible),
                **{name:{k:mean(r[k] for r in samples) for k in samples[0]} for name,samples in scores.items()})


def summary(pred):
    return dict(p_sets={str(k):round(v,5) for k,v in pred["sets"].items()},
                expected_sets=round(expectation(pred["sets"]),2),
                expected_points=round(expectation(pred["points"]),2),
                expected_first=round(expectation(pred["first_points"]),2))


def priced(pred,markets,orientation=1):
    out=[]
    for market in markets:
        kind,line=market["kind"],market["line"]
        if kind.endswith("handicap"):
            if kind not in pred:
                continue
            from ttbt_handicap import probability
            home=probability(pred[kind],line,orientation)
            probs={"HOME":home,"AWAY":1-home}
            market=dict(market,orientation=orientation)
        elif kind=="sets":
            probs={str(k):v for k,v in pred[kind].items()}
        else:
            p=over(pred[kind],line)
            probs={"OVER":p,"UNDER":1-p}
        pick=max(probs,key=probs.get)
        if list(probs.values()).count(probs[pick])!=1:
            continue
        prices=market["prices"]
        if set(prices)!=set(probs) or prices[pick]["odds"]<1.50:
            continue
        fair=(1/prices[pick]["odds"])/sum(1/v["odds"] for v in prices.values())
        out.append(dict(**market,pick=pick,probability=round(probs[pick],6),
                        odds=prices[pick]["odds"],market_probability=round(fair,6)))
    return out


if __name__=="__main__":
    import sys
    root=Path(sys.argv[1])
    now=timestamp()
    print(json.dumps({c:backtest(history(root,c,now),date(2026,12,17),date(2026,12,20))
                      for c in ("elite","czech")},indent=2))
