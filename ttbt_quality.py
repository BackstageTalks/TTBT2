"""Private retrospective screen. Never issues picks or changes rules."""
from collections import defaultdict
from datetime import timedelta
from math import isfinite, log
from ttbt import parse_time
from ttbt_top5 import betting_day, verified_sk_quote


def summarize(rows, days):
    active = {r[0] for r in rows}
    n = len(rows)
    wins = sum(y for _, y, _, _ in rows)
    priced = [y * o - 1 for _, y, _, o in rows if o is not None]
    daily_profit = defaultdict(float)
    for day, y, _, odds in rows:
        if odds is not None:
            daily_profit[day] += y*odds-1
    best = max(daily_profit, key=daily_profit.get, default=None)
    other = [y*o-1 for day, y, _, o in rows if day != best and o is not None]
    return dict(n=n, wins=wins, hit=wins/n if n else None,
                roi_without_best_profit_day=sum(other)/len(other) if other else None,
                priced_days=len(daily_profit),
                profitable_days=sum(v > 1e-9 for v in daily_profit.values()),
                worst_day_units=min(daily_profit.values(), default=None),
                days=len(days), active_days=len(active), empty_days=len(days-active),
                winning_days=len({day for day, y, _, _ in rows if y}),
                priced=len(priced), roi=sum(priced)/len(priced) if priced else None,
                mean_probability=sum(p for _, _, p, _ in rows)/n if n else None)


def compare(shadow, cards, now, forecasts=None):
    """First stored price, same eligible finals, separate model and threshold effects."""
    days = set()
    samples = defaultdict(list)
    strict = defaultdict(list)
    verified = 0
    deltas = defaultdict(list)
    excluded = 0
    for key, p in shadow.items():
        r = cards.get(key)
        try:
            if not r or r[7] != "final" or parse_time(r[10]) > now:
                continue
            start = parse_time(p["start"])
            odds = p["odds"]
            if (r[1] != p["start"] or r[8:10] != p["ids"] or len(set(p["ids"])) != 2
                    or not parse_time(p["observed"]) <= parse_time(p["issued"]) < start <= now
                    or len(odds) != 2 or not all(isfinite(o) and o > 1 for o in odds)
                    or not all(0 < p[m] < 1 for m in ("v3_a", "v5_a"))
                    or max(r[4:6]) != 3 or min(r[4:6]) not in (0, 1, 2)):
                excluded += 1
                continue
        except (KeyError, ValueError, TypeError, IndexError):
            excluded += 1
            continue
        day = betting_day(start)
        days.add(day)
        f = (forecasts or {}).get(key, {})
        verified_quote = (f.get("ids") == p["ids"] and f.get("start") == p["start"]
                  and f.get("issued") and parse_time(f["issued"]) <= parse_time(p["observed"])
                  and betting_day(parse_time(p["issued"])) == day
                  and parse_time(p["issued"]) + timedelta(minutes=5) < start
                  and parse_time(p["issued"]) - parse_time(p["observed"]) <= timedelta(minutes=10)
                  and any(q.get("observed") == p["observed"] and q.get("odds") == odds
                          and q.get("bookmaker") == p.get("bookmaker") and verified_sk_quote(q)
                          for q in f.get("quotes", [])))
        verified += int(bool(verified_quote))
        winner = int(r[5] > r[4])
        fair = odds[1]/sum(odds)
        def loss(a, winner=winner):
            return -log(a if winner == 0 else 1-a)
        deltas[day].append(loss(p["v5_a"]) - loss(fair))
        for model in ("v3", "v5"):
            a = p[model+"_a"]
            side = int(a < .5)
            confidence = max(a, 1-a)
            if odds[side] < 1.5 or odds[1-side]/sum(odds) < .5:
                continue
            for floor in (60, 72):
                if confidence >= floor/100:
                    sample = (day, side == winner, confidence, odds[side])
                    samples[model+"_"+str(floor)].append(sample)
                    if verified_quote:
                        strict[model+"_"+str(floor)].append(sample)
                        if floor == 60 and confidence * odds[side] > 1:
                            strict[model+"_60_positive"].append(sample)
    return dict(excluded=excluded, paired=sum(map(len, deltas.values())), verified_quotes=verified,
                verified_rules={k:summarize(strict[k], days) for k in ("v3_60","v3_72","v5_60","v5_72","v3_60_positive","v5_60_positive")},
                v5_better_days=sum(sum(v)<0 for v in deltas.values()),
                rules={key:summarize(samples[key], days) for key in ("v3_60","v3_72","v5_60","v5_72")})


def frozen_offer(batches, cards, now, since):
    """Issued batches, not retrospective eligibility. Include zero days after switch."""
    from ttbt_top5 import summary
    start = betting_day(since)
    days = {start + timedelta(days=i) for i in range((betting_day(now)-start).days+1)}
    selected = [b for b in batches if since <= parse_time(b["frozen"]) <= now]
    rows = summary(selected, cards, now)["items"]
    done = []
    active = set()
    for p in rows:
        day = betting_day(parse_time(p["start"]))
        if day not in days or p["status"] == "excluded":
            continue
        if not (parse_time(p["issued"]) <= parse_time(p["quote"]["observed"])
                <= parse_time(p["frozen"]) < parse_time(p["start"])):
            raise ValueError("invalid frozen offer timeline")
        active.add(day)
        if p["status"] in ("won","lost"):
            done.append((day,p["status"]=="won",p["probability"],p["price"]))
    return dict(summarize(done, days), offer_days=len(active), no_offer_days=len(days-active))


def locks(items, stamp):
    from ttbt_display import yield_quote
    groups = defaultdict(list)
    days = set()
    for p in items:
        if p["status"] not in ("won", "lost"):
            continue
        day = betting_day(parse_time(p["start"]))
        days.add(day)
        q = yield_quote(p, stamp)
        if q and parse_time(q["observed"]) < parse_time(p["issued"]):
            q = None
        kind = ("missing" if not q else "at_freeze" if parse_time(q["observed"]) <=
                parse_time(p["frozen"]) else "later")
        row = (day, p["status"]=="won", p["probability"], q["price"] if q else None)
        groups[kind].append(row)
        groups["all"].append(row)
    return {k:summarize(groups[k], days) for k in ("all","at_freeze","later","missing")}


def check(board, now):
    stamp = parse_time(board["generated"])
    if not timedelta(0) <= now-stamp <= timedelta(hours=2):
        return "stale"
    yesterday = betting_day(now)-timedelta(days=1)
    def relevant(p):
        return betting_day(parse_time(p["start"])) == yesterday
    issued = board["daily150"]["all"]["items"] + board["winners"]["items"] + board["leagues"]
    if any(relevant(p) and p.get("status") != "excluded" for p in issued):
        return "ok"
    return "filtered_or_unpriced" if any(map(relevant,board["rows"])) else "empty_slate"


if __name__ == "__main__":
    import json
    from datetime import datetime, timezone
    from pathlib import Path
    status = check(json.loads(Path("state/TTBT.json").read_text(encoding="utf8")), datetime.now(timezone.utc))
    if status != "ok":
        raise SystemExit(2)
