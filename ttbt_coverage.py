"""Private, chronological Czech coverage and paired evaluation."""
import json
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from statistics import mean

from ttbt import LAG, MIN_HISTORY, MAX_IDLE, Metrics, parse_time, player, best_of_five, elo
from ttbt_pulsescore import normalize


def counts(history, now):
    counts, last = Counter(), {}
    for r in history.values():
        day = parse_time(r[1]).date()
        if day > now.date()-LAG or parse_time(r[8]) > now:
            continue
        for name in map(player,r[2:4]):
            counts[name] += 1
            last[name] = max(last.get(name,day),day)
    return counts,last


def targets(history, path, now, previous):
    _, board, _ = normalize([path],"czech",now)
    n,last = counts(history,now)
    options = []
    for f in board:
        if not f[6] or parse_time(f[3]) < now+timedelta(minutes=10):
            continue
        odds = sorted(map(float,f[6:8]))
        missing = [v for v in f[4:6] if n[player(v)]<MIN_HISTORY or
                   parse_time(f[3]).date()-last[player(v)]>MAX_IDLE]
        if missing:
            # First cover likely TOP pairs, then reusable players. Rotate failed lookups.
            options.append((not (1.50<=odds[0]<=1.65), len(missing), f[3], missing))
    chosen = []
    for _,_,_,names in sorted(options):
        for v in names:
            if player(v) not in previous and v not in chosen:
                chosen.append(v)
        if len(chosen)>=2:
            break
    return chosen[:2]


def snapshots(fixtures, report, history, prior, now):
    n,_ = counts(history,now)
    models = {p["event_id"]:p for p in report["shadow"]}
    top = {p["event_id"] for p in report["top"]}
    out = []
    for f in fixtures:
        key = f[0]
        trial = models.get(key)
        price = bool(f[6])
        a,b = (float(f[6]),float(f[7])) if price else (None,None)
        reason = ("issued" if key in top else "previously_issued" if key in prior else
                  "unverified_market" if not price else "not_eligible" if not trial else
                  "below_threshold" if trial["probability"]<.60 or trial["odds"]<1.50 else "daily_cap")
        out.append(dict(event_id=key,league=f[1],start_utc=f[3],player_a=f[4],player_b=f[5],
                        match_name=f"{f[4]} – {f[5]}",odds_a=a,odds_b=b,source=f[9],bookmaker=f[10],
                        retrieved_at_utc=f[11],provider_updated_at_utc=f[12],betradar_id=f[13],
                        market_id=f[14],home_selection_id=f[15],away_selection_id=f[16],
                        history_a=n[player(f[4])],history_b=n[player(f[5])],
                        decision=reason,as_of_utc=now.isoformat(),model_version=report["model_version"],
                        market_a=b/(a+b) if price else None,forecast=trial))
    return out


def paired(trials, history):
    metrics = defaultdict(Metrics)
    for k,t in trials.items():
        if k not in history or "recent_sets" not in t:
            continue
        row = history[k]
        won = int(t["selection"]==row[2 if row[4]>row[5] else 3])
        for field in ("probability","market_probability","blend_probability","match_elo","set_elo","recent_sets"):
            metrics[field].add(t[field],won)
    return {k:v.summary() for k,v in metrics.items()}


def recent_predict(ratings,a,b,day):
    def score(p):
        return ratings.sets.get(p,0)*(.5**((day-ratings.last.get(p,day)).days/30))
    return best_of_five(elo(score(a)-score(b)))
