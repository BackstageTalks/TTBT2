"""Point margins from the perspective of the first player on the official schedule."""
from collections import Counter, defaultdict
from datetime import date
from statistics import mean
from pathlib import Path
import json
from ttbt import LAG, MIN_HISTORY
from ttbt_ledger import load
from ttbt_distributions import history, Model

KINDS=("handicap","first_handicap")


def margins(root,code):
    if code=="elite":
        return load(root/"elite/margins.json")
    return {key:[int(a)-int(b) for a,b in zip(r[13].split(";"),r[14].split(";"),strict=True)]
            for key,r in load(root/"history.json").items()}


def actual(games,kind):
    return sum(games) if kind=="handicap" else games[0]


class MarginModel:
    def __init__(self,rows,values,day):
        self.by={k:defaultdict(Counter) for k in KINDS}
        self.pool={k:Counter() for k in KINDS}
        for m,g in rows:
            if m.day>day-LAG or m.identity not in values:
                continue
            games=values[m.identity]
            if len(games)!=len(g) or sum(x>0 for x in games)!=m.sets_a or sum(x<0 for x in games)!=m.sets_b:
                raise ValueError("unverified point differential")
            for kind in KINDS:
                d=actual(games,kind)
                self.by[kind][m.a][d]+=1
                self.by[kind][m.b][-d]+=1
                self.pool[kind].update([d,-d])

    def predict(self,a,b):
        result={}
        for kind in KINDS:
            x,y=self.by[kind][a],self.by[kind][b]
            if min(x.total(),y.total())<MIN_HISTORY:
                return {}
            pooled=self.pool[kind]
            result[kind]={d:((x[d]+y[-d])+40*n/pooled.total())/(x.total()+y.total()+40)
                          for d,n in pooled.items()}
        return result


def probability(dist,line,orientation):
    if orientation not in (-1,1) or line%1!=.5:
        raise ValueError("expected oriented half point line")
    return sum(p for d,p in dist.items() if orientation*d+line>0)


def benchmark(root,code,now):
    rows=history(root,code,now)
    values=margins(root,code)
    results=defaultdict(list)
    for day in sorted({m.day for m,g in rows if date(2026,12,17)<=m.day<=date(2026,12,20)}):
        model=MarginModel(rows,values,day)
        eligible=Model(rows,day)
        for m,g in rows:
            if m.day!=day or not eligible.ratings.eligible(m.a,m.b,day):
                continue
            pred=model.predict(m.a,m.b)
            for k,dist in pred.items():
                target=actual(values[m.identity],k)
                line=-2.5 if k=="first_handicap" else -7.5
                q=probability(dist,line,1)
                base=probability(model.pool[k],line,1)/model.pool[k].total()
                y=int(target+line>0)
                results[k].append(dict(mae=abs(sum(d*p for d,p in dist.items())-target),
                                       baseline_mae=abs(target),brier=(q-y)**2,baseline_brier=(base-y)**2))
    return {k:dict(n=len(results[k]),**{metric:mean(r[metric] for r in results[k])
            for metric in results[k][0]}) if results[k] else {"n":0} for k in KINDS}


if __name__=="__main__":
    from ttbt_pulse_daily import timestamp
    import sys
    print(json.dumps({c:benchmark(Path(sys.argv[1]),c,timestamp()) for c in ("elite","czech")},indent=2))
