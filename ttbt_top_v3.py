"""Retrospective V3 daily ranking. Complete UTC slate, closing prices, flat unit."""
import calendar
import json
from collections import defaultdict
from pathlib import Path
from statistics import median
from ttbt_v3 import archive, rows


def summary(days, year, pct, minimum=1):
    picks, counts = [], []
    for day in sorted(days):
        slate = sorted(days[day], key=lambda r: (-r[0],r[1]))
        limit = (len(slate)*pct+50)//100
        selected = [r for r in slate[:limit] if r[2]>=minimum]
        counts.append(len(selected))
        picks.extend(selected)
    n = len(picks)
    wins = sum(r[3] for r in picks)
    profit = sum(r[2]*r[3]-1 for r in picks)
    length = 365+calendar.isleap(year)
    return dict(n=n,wins=wins,hit=wins/n if n else None,
                mean_odds=sum(r[2] for r in picks)/n if n else None,
                profit=round(profit,6),roi=profit/n if n else None,
                per_active=n/len(days),median_active=median(counts),max_active=max(counts),
                zero_active=counts.count(0),per_calendar=n/length,
                calendar_without_pick=length-len(days)+counts.count(0))


def run():
    import numpy as np
    import catboost as cb
    reference = json.loads(Path('reports/v3.json').read_text())
    matches,detail,files = archive(sorted(Path('data').glob('tt-elite-series-202[2-5].csv')))
    if files!=reference['files'] or cb.__version__!=reference['catboost'] or reference['choice']!='20':
        raise ValueError('V3 reference mismatch')
    records = [(m,x[:20]) for m,x,_,_ in rows(matches,detail)]
    X = np.array([x for m,x in records if m.day.year<=2023])
    y = np.array([m.y for m,x in records if m.day.year<=2023])
    model = cb.CatBoostClassifier(iterations=140,depth=5,learning_rate=.055,
        random_seed=42,thread_count=4,verbose=False,allow_writing_files=False)
    model.fit(np.vstack([X,-X]),np.r_[y,1-y])
    report = {}
    for year in (2024,2025):
        sample = [(m,x) for m,x in records if m.day.year==year and m.odds_a and m.odds_b]
        data = np.array([x for m,x in sample])
        probs = (1+model.predict_proba(data)[:,1]-model.predict_proba(-data)[:,1])/2
        days = defaultdict(list)
        for (m,_),p in zip(sample,probs,strict=True):
            odds,won = (m.odds_a,m.y) if p>=.5 else (m.odds_b,1-m.y)
            days[m.day].append((float(max(p,1-p)),m.identity,odds,won))
        full = summary(days,year,100)
        ref = reference[str(year)]['20']
        if full['n']!=ref['n'] or abs(full['hit']-ref['accuracy'])>1e-10:
            raise ValueError('V3 replay mismatch')
        report[year] = dict(days=len(days),first=str(min(days)),last=str(max(days)),all=full,
            top={p:summary(days,year,p) for p in (5,10,20)},
            after_min_150={p:summary(days,year,p,1.5) for p in (5,10,20)})
    Path('reports/top-v3.json').write_text(json.dumps(report,indent=2),encoding='utf8')


if __name__=='__main__':
    run()
