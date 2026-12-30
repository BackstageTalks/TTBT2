"""Offline evaluation of binary forecasts. No state or production imports."""
import math
import random
from collections import defaultdict
from statistics import mean


def losses(p, y):
    if not 0 < p < 1 or y not in (0, 1):
        raise ValueError("invalid binary forecast")
    return -math.log(p if y else 1-p), (p-y)**2, .5 if abs(p-.5) < 1e-12 else int((p > .5) == y)


def metrics(rows):
    """Rows are pairs of probability for side A and binary outcome for A."""
    bins = [[] for _ in range(6)]
    scores = []
    for p, y in rows:
        scores.append(losses(p, y))
        confidence = max(p, 1-p)
        index = sum(confidence >= x for x in (.55, .60, .65, .70, .75))
        bins[index].append((confidence, scores[-1][-1]))
    calibration = [(len(b), *map(mean, zip(*b))) if b else (0, None, None) for b in bins]
    if not scores:
        raise ValueError("empty sample")
    ece = sum(n*abs(p-h) for n, p, h in calibration if n)/len(scores)
    return (*map(mean, zip(*scores)), ece), calibration


def interval(rows, repeats=4000, seed=0):
    """Percentile CI for a match-weighted mean. Supply (day, paired delta)."""
    blocks = defaultdict(list)
    for day, delta in rows:
        if not math.isfinite(delta):
            raise ValueError("nonfinite delta")
        blocks[day].append(delta)
    if len(blocks) < 2:
        return None
    data = [(sum(b), len(b)) for _, b in sorted(blocks.items())]
    rng = random.Random(seed)
    values = []
    for _ in range(repeats):
        sums, counts = zip(*rng.choices(data, k=len(data)))
        values.append(sum(sums)/sum(counts))
    values.sort()
    return values[repeats//40], values[-1-repeats//40]


def portfolio(rows, days):
    """Chronological (day, confidence, win, decimal price). Missing prices excluded."""
    priced = [(day, p, win, price) for day, p, win, price in rows if price is not None]
    if not priced:
        return None
    profit = peak = drawdown = 0
    returns = []
    for day, p, win, price in priced:
        losses(p, win)
        if not math.isfinite(price) or price <= 1:
            raise ValueError("invalid price")
        change = price*win-1
        returns.append((day, change))
        profit += change
        peak = max(peak, profit)
        drawdown = max(drawdown, peak-profit)
    n = len(priced)
    return (n, n/days, *map(mean, list(zip(*priced))[1:]), profit/n,
            interval(returns), drawdown)


def refit(samples, penalty, iterations):
    """Fit the symmetric V5 logistic layer. Optional NumPy, offline only."""
    import numpy as np
    x = np.asarray([v for v, _ in samples], dtype=float)
    y = np.asarray([y for _, y in samples])
    w = np.zeros(x.shape[1])
    for _ in range(iterations):
        p = 1/(1+np.exp(-x @ w))
        h = (x.T*(p*(1-p))) @ x + penalty*np.eye(len(w))
        step = np.linalg.solve(h, x.T @ (y-p) - penalty*w)
        w += step
        if abs(step).max() < 1e-12:
            break
    return dict(weights=w.tolist())


def walk_forward(matches, detail, minimum_history, delay, fit, dense=False):
    """Use archive() output. fit receives only available past (features, label) pairs.

    Archive starts are naive UTC. Delay estimates completion. Emit probabilities
    by identity without using either closing price. No saved weights are read.
    """
    from datetime import timezone
    import ttbt_elite_v5 as model
    days = defaultdict(list)
    unique = set()
    for match in matches:
        start = detail[match.identity][0]
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        start = start.astimezone(timezone.utc)
        key = start, tuple(sorted((match.a, match.b)))
        if start.date() != match.day or key in unique or match.a == match.b:
            raise ValueError("ambiguous archive fixture")
        unique.add(key)
        days[match.day].append((match, start))
    pending, samples = [], []
    counts = defaultdict(int)
    previous = None
    won = {h: defaultdict(float) for h in model.HALF_LIVES}
    pairs = defaultdict(list)
    for day in sorted(days):
        ready = []
        waiting = []
        for m, t, features in pending:
            if t + delay > model.midnight(day):
                waiting.append((m, t, features))
                continue
            ready.append((m, t))
            counts[m.a] += 1
            counts[m.b] += 1
            if features is not None:
                samples.append((features, m.y))
        pending = waiting
        tables = []
        for h, weights in won.items():
            if previous:
                decay = .5**((day-previous).days/h)
                for key in weights:
                    weights[key] *= decay
            for key, value in model.weights(ready, day, h).items():
                weights[key] += value
            tables.append(dense_ratings(weights, model.RIDGE) if dense else model.ratings(weights))
        previous = day
        for key, values in model.meetings(ready).items():
            pairs[key].extend(values)
        frozen = fit(tuple(samples)) if samples else None
        for m, t in sorted(days[day], key=lambda z: (z[1], z[0].identity)):
            features = None
            if min(counts[m.a], counts[m.b]) >= minimum_history:
                features = model.features(tables, pairs, m.a, m.b)
                if frozen is not None:
                    yield m.identity, model.infer(features, frozen)
            pending.append((m, t, features))


def archive_rows(rows, excluded, league):
    """Translate private archive facts into the original archive() CSV schema."""
    from datetime import datetime, timedelta
    for r in rows:
        if r['source_row'] in excluded:
            continue
        t = datetime.fromisoformat(r['scheduled_utc'])
        if t.utcoffset() != timedelta() or t.second or t.microsecond or r['league'] != league:
            raise ValueError('unexpected source time or competition')
        scores = r['set_scores'].split()
        if len(scores) != int(r['sets_home']) + int(r['sets_away']) or len(scores) > 5:
            raise ValueError('incomplete sets')
        yield [t.strftime('%d.%m.%Y'), t.strftime('%H:%M'), league, r['home_name'],
               r['away_name'], r['sets_home'] + ':' + r['sets_away'],
               r['home_close_source'], r['away_close_source'],
               *[s.replace('-', ':') for s in scores], *['']*(5-len(scores))]


def dense_ratings(won, ridge):
    """Vectorized equivalent of the offline Bradley-Terry solver."""
    import numpy as np
    names = sorted({a for pair in won for a in pair})
    index = {a: i for i, a in enumerate(names)}
    w = np.zeros((len(names), len(names)))
    for (a, b), v in won.items():
        w[index[a], index[b]] = v
    n = w+w.T
    r = np.zeros(len(names))
    for _ in range(60):
        p = 1/(1+np.exp(r[None]-r[:, None]))
        h = -n*p*(1-p)
        h[np.diag_indices(len(r))] += ridge-h.sum(1)
        step = np.linalg.solve(h, (w-n*p).sum(1)-ridge*r)
        size = abs(step).max(initial=0.)
        r += step*min(1., 1/max(size, 1e-12))
        if size < 1e-3:
            return dict(zip(names, r.tolist()))
    raise ValueError('no convergence')
