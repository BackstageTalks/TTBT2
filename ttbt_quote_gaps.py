"""Private per-fixture diagnostics for the last seven days. No provider payloads."""
from collections import Counter, defaultdict
from datetime import timedelta
from ttbt import parse_time, plain, player
from ttbt_elite_live import build_index
from ttbt_rich import load, save


def trace(root, book, events, now, cards, fixtures, links, scope, accepted):
    if root is None or scope is None:
        return
    index, _ = build_index(cards, now)
    raw, slots, valid, linked = (Counter() for _ in range(4))
    samples = defaultdict(list)
    for event in events:
        try:
            start = parse_time(event['startTime']).isoformat()
            names = tuple(player(plain(event[k])) for k in ('home','away'))
            slots[start] += 1
            if len(samples[start]) < 8:
                markets = [m for m in event.get('markets') or [] if isinstance(m,dict)
                           and m.get('canonicalMarket') == 'MATCH_RESULT' and m.get('period') == 'FULL_TIME']
                samples[start].append(dict(names=[n[:64] for n in names], live=event.get('live') is True,
                    markets=len(markets), active=sum(m.get('isActive') is True and m.get('suspended') is not True
                                                     for m in markets)))
            for row, _ in index[start, *names]:
                raw[row[0]] += 1
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    for f in fixtures:
        for row, _ in index[f[3], player(plain(f[4])), player(plain(f[5]))]:
            valid[row[0]] += 1
        if f[0] in links:
            linked[links[f[0]]['official_event']] += 1
    missing = {}
    for uid in sorted(set(scope) - set(accepted)):
        if uid not in cards:
            continue
        if linked[uid] > 1 or raw[uid] > 1:
            reason = 'duplicate'
        elif linked[uid]:
            reason = 'price_or_forecast_rejected'
        elif valid[uid]:
            reason = 'ambiguous_or_stale'
        elif raw[uid]:
            reason = 'market_or_identity_rejected'
        elif slots[cards[uid][1]]:
            reason = 'same_time_no_name_match'
        else:
            reason = 'start_absent_from_page'
        missing[uid] = dict(reason=reason, candidates=samples[cards[uid][1]],
                            raw_matches=raw[uid], validated=valid[uid], linked=linked[uid])
    path = root/'quote-gaps.json'
    data = load(path) if path.exists() else {}
    cutoff = now - timedelta(days=7)
    data = {k:v for k,v in data.items() if parse_time(k) > cutoff}
    data.setdefault(now.isoformat(), {})[book] = missing
    save(path, data)
