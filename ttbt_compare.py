"""Chronological paired retrospective. No candidate promotion."""
import json
from collections import defaultdict
from itertools import groupby
from pathlib import Path
from ttbt import LAG, Ratings, Metrics, read_history
from ttbt_coverage import recent_predict
from ttbt_shadow import shadow


def compare(matches):
    ratings = Ratings()
    days = [(day,list(rows)) for day,rows in groupby(matches,lambda m:m.day)]
    scores = defaultdict(Metrics)
    cursor = 0
    for day,rows in days:
        while cursor<len(days) and days[cursor][0]<=day-LAG:
            ratings.apply(*days[cursor])
            cursor += 1
        if day.year!=2025:
            continue
        for m in rows:
            if not m.odds_a or not m.odds_b or not ratings.eligible(m.a,m.b,day):
                continue
            e,s = ratings.predict(m.a,m.b,day)
            r = recent_predict(ratings,m.a,m.b,day)
            q = m.odds_b/(m.odds_a+m.odds_b)
            for name,p in dict(market=q,match_elo=e,set_elo=s,recent_sets=r,blend=(e+s)/2,
                               current=shadow(q,(e+s)/2,1.2,.05),
                               recent_candidate=shadow(q,(e+r)/2,1.2,.05)).items():
                scores[name].add(p,m.y)
    return {k:v.summary() for k,v in scores.items()}


if __name__=="__main__":
    results = {}
    for league,pattern in (("Czech Liga Pro","20??.csv"),("Setka Cup","setka-cup-*.csv"),
                           ("TT Elite Series","tt-elite-series-*.csv")):
        matches,source = read_history(sorted(Path("data").glob(pattern)),league)
        results[league] = {"files":source.files,"paired":compare(matches)}
    print(json.dumps(results,indent=2))
