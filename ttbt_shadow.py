"""Freeze market/ratings weights on validation, compare identical paired rows in test."""
import json, math
from pathlib import Path
from collections import defaultdict
from ttbt import Metrics, replay, read_history, logistic

GRID = [(scale, weight) for scale in (.8, 1., 1.2) for weight in (.025, .05, .1, .2)]


def shadow(q, blend, scale, weight):
    return (1-weight)*logistic(scale*math.log(q/(1-q))) + weight*blend


def compare(matches):
    validation = defaultdict(Metrics)
    test = defaultdict(Metrics)
    profits = defaultdict(list)
    choice = None
    for m, (e, s), ready in replay(matches):
        if not ready or not m.odds_a or not m.odds_b or m.day.year not in (2024, 2025):
            continue
        q = m.odds_b/(m.odds_a+m.odds_b)
        blend = (e+s)/2
        if m.day.year == 2024:
            for params in GRID:
                validation[params].add(shadow(q, blend, *params), m.y)
            continue
        if choice is None:
            choice = min(validation, key=lambda k: validation[k].logloss)
        for name, p in {"blend": blend, "market": q, "shadow": shadow(q, blend, *choice)}.items():
            test[name].add(p, m.y)
            odd = m.odds_a if p > .5 else m.odds_b
            if abs(p-.5) >= 1e-12 and odd >= 1.5 and max(p,1-p)*odd > 1:
                profits[name].append(odd-1 if (p>.5)==m.y else -1)
    if not choice:
        raise ValueError("missing holdout")
    return {"validation_2024": validation[choice].summary(), "scale_weight": choice,
            "holdout_2025": {k: {**v.summary(), "filtered_n":len(profits[k]),
                                 "filtered_roi":sum(profits[k])/len(profits[k]) if profits[k] else None}
                             for k,v in test.items()}}


if __name__ == "__main__":
    matches, source = read_history([Path(f"data/{y}.csv") for y in range(2023,2026)], "Czech Liga Pro")
    result = compare(matches)
    result["files"] = source.files
    print(json.dumps(result, indent=2))

