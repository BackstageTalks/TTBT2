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
        w += np.linalg.solve(h, x.T @ (y-p) - penalty*w)
    return dict(weights=w.tolist())


def walk_forward(matches, detail, minimum_history, delay, fit):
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
    played, pending, samples = [], [], []
    counts = defaultdict(int)
    for day in sorted(days):
        waiting = []
        for m, t, features in pending:
            if t + delay > model.midnight(day):
                waiting.append((m, t, features))
                continue
            played.append((m, t))
            counts[m.a] += 1
            counts[m.b] += 1
            if features is not None:
                samples.append((features, m.y))
        pending = waiting
        tables = [model.ratings(model.weights(played, day, h)) for h in model.HALF_LIVES]
        pairs = model.meetings(played)
        frozen = fit(tuple(samples)) if samples else None
        for m, t in sorted(days[day], key=lambda z: (z[1], z[0].identity)):
            features = None
            if min(counts[m.a], counts[m.b]) >= minimum_history:
                features = model.features(tables, pairs, m.a, m.b)
                if frozen is not None:
                    yield m.identity, model.infer(features, frozen)
            pending.append((m, t, features))
