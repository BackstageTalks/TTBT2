"""Private archive of AllSportsApi (SofaScore) table tennis day lists: event IDs, player IDs, sets and points.

One request is one category of one UTC day. The first use is the 140 days of 2026 whose stored lists lack the player IDs;
the event IDs are the same, so nothing is matched by name. Research archive only: no pick, model, display or TDB write.
Each key has its own free 100 requests a day. The planned requests are saved privately before the first one is sent.
"""
import argparse
import csv
import datetime as dt
import gzip
import json
import os
import time
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from sportsapi365_probe import NoRedirect

HOST = 'allsportsapi2.p.rapidapi.com'
KEYS = ('RAPIDAPI_KEY_TTTBT', 'RAPIDAPI_KEY', 'RAPIDAPI_KEY_B', 'RAPIDAPI_KEY_BT', 'RAPIDAPI_KEY_D', 'RAPIDAPI_KEY_HBTBT',
        'RAPIDAPI_KEY_K', 'RAPIDAPI_KEY_L', 'RAPIDAPI_KEY_M')
CATEGORIES = {'1369': 'Czech Republic', '1713': 'Ukraine', '1340': 'Poland'}
DAILY = 100         # free requests a key and UTC day
KEEP = 5            # left on every key
ARCHIVE = 'research/tdb-apish-other-three/v1/matches.csv.gz'
ROOT = 'research/allsports-history/v1'
MAX_BYTES = 20_000_000
FAILURES = 3        # in a row


def missing_days(state):
    """Days of the stored archive with matches without both player IDs, newest first."""
    with gzip.open(state/ARCHIVE, 'rt', encoding='utf8') as f:
        return sorted({r['scheduled_utc'][:10] for r in csv.DictReader(f)
                       if not (r['source_home_id'] and r['source_away_id'])}, reverse=True)


def between(first, last):
    first, last = dt.date.fromisoformat(first), dt.date.fromisoformat(last)
    if not first <= last or (last-first).days > 366:
        raise ValueError('invalid range')
    return [(last-dt.timedelta(days=i)).isoformat() for i in range((last-first).days+1)]


def target(state, day, category):
    return state/ROOT/'days'/category/f'{day}.json.gz'


def plan(state, days, categories, limit):
    """Lists not stored yet, day by day."""
    return [(d, c) for d in days for c in categories if not target(state, d, c).exists()][:limit]


def compact(event):
    """The row format of the API.SH day lists: [id, start, home, away, league, status, sets, points, player IDs]."""
    home, away, points = event.get('homeScore') or {}, event.get('awayScore') or {}, []
    for i in range(1, 8):
        pair = home.get(f'period{i}'), away.get(f'period{i}')
        if not all(type(v) is int for v in pair):
            break
        points.append(list(pair))
    tournament = event['tournament']
    league = ' '.join((tournament['name'], (tournament.get('category') or {}).get('name') or '')).strip()
    start = dt.datetime.fromtimestamp(event['startTimestamp'], dt.timezone.utc).isoformat()
    return [event['id'], start, event['homeTeam']['name'], event['awayTeam']['name'], league, (event.get('status') or {}).get('type'),
            [home.get('current'), away.get('current')], points, [event['homeTeam'].get('id'), event['awayTeam'].get('id')]]


def usage(state, today):
    path = state/ROOT/'usage.json'
    old = json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
    return old['calls'] if old.get('day') == today else {}


def save_usage(state, today, calls):
    path = state/ROOT/'usage.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(day=today, calls=calls)), encoding='utf8')


def accounts(env):
    found = {}
    for name in KEYS:
        key = (env.get(name) or '').strip()
        if key and key not in found.values():
            found[name] = key
    return found


def shares(names, used, wanted):
    """The wanted requests spread evenly, so one refused account costs little and a small run tests every key."""
    room, out = {n: DAILY-KEEP-used.get(n, 0) for n in names}, Counter()
    while wanted > 0 and any(room[n] > out[n] for n in names):
        for name in names:
            if wanted > 0 and room[name] > out[name]:
                out[name] += 1
                wanted -= 1
    return dict(out)


def fetch(opener, key, day, category):
    y, m, d = day.split('-')
    url = f'https://{HOST}/api/table-tennis/category/{category}/events/{int(d)}/{int(m)}/{y}'
    request = Request(url, headers={'x-rapidapi-key': key, 'x-rapidapi-host': HOST, 'Accept': 'application/json',
                                    'User-Agent': 'BlinQ-TTBT/1.0'})
    with opener.open(request, timeout=60) as reply:
        left = reply.headers.get('x-ratelimit-requests-remaining') or ''
        raw = reply.read(MAX_BYTES+1)
        if len(raw) > MAX_BYTES:
            raise ValueError('oversized')
        events = json.loads(raw).get('events') if reply.status == 200 else [] if reply.status == 204 else None
        if not isinstance(events, list):
            raise ValueError('unexpected answer')
        return [compact(e) for e in events], int(left) if left.isdecimal() else None


def collect(state, todo, env, today, opener=None, pause=time.sleep, clock=lambda: dt.datetime.now(dt.timezone.utc)):
    keys, used = accounts(env), usage(state, today)
    # The reservation put the planned share of every key into usage.json already.
    left = dict(json.loads((state/ROOT/'reservation.json').read_text(encoding='utf8'))['shares'])
    opener, names = opener or build_opener(NoRedirect()), [n for n in left if n in keys]
    report = dict(day=today, started=clock().isoformat(), missing_keys=[n for n in KEYS if n not in keys], refused={},
                  calls={}, stored=0, rows=0, empty=[], failed=[], used_up=[])
    bad = 0
    for day, category in todo:
        while names and left[names[0]] <= 0:
            names.pop(0)
        if not names or bad >= FAILURES or clock().date().isoformat() != today:
            break
        name = names[0]
        left[name] -= 1
        report['calls'][name] = report['calls'].get(name, 0)+1
        try:
            rows, remaining = fetch(opener, keys[name], day, category)
        except HTTPError as error:
            report['failed'].append([day, category, error.code])
            if error.code in (401, 403, 429):       # this account only; the list waits for another run
                report['refused'][name] = error.code
                names.pop(0)
            else:
                bad += 1
            continue
        except Exception as error:
            report['failed'].append([day, category, type(error).__name__])
            bad += 1
            continue
        bad = 0
        if remaining is not None and remaining <= KEEP:
            left[name] = 0
            report['used_up'].append(name)
        if not rows:
            report['empty'].append([day, category])     # stored as an empty list, so it is not asked again
        path = target(state, day, category)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(json.dumps(rows, ensure_ascii=False).encode(), mtime=0))
        report['stored'] += 1
        report['rows'] += len(rows)
        pause(1.1)
    # Unused reservations go back, requests that were sent never do.
    reserved = json.loads((state/ROOT/'reservation.json').read_text(encoding='utf8'))['shares']
    final = {n: used.get(n, 0)-reserved.get(n, 0)+report['calls'].get(n, 0) for n in {*used, *reserved}}
    # The provider's own balance wins over this count, for the rest of the day.
    save_usage(state, today, {**final, **{n: DAILY-KEEP for n in (*report['used_up'], *report['refused'])}})
    return report


def check(state):
    """Stored lists against the archive rows without IDs: same event ID, start, sets and points.

    The exact ones go to ids.json.gz, which ttbt_leagues.read_archive uses."""
    found, by, proven = {}, Counter(), {}
    for path in (state/ROOT/'days').glob('*/*.json.gz'):
        for r in json.loads(gzip.decompress(path.read_bytes())):
            found[str(r[0])] = r
    with gzip.open(state/ARCHIVE, 'rt', encoding='utf8') as f:
        for x in csv.DictReader(f):
            if x['source_home_id'] and x['source_away_id']:
                continue
            league = x['league']
            by[league, 'without_id'] += 1
            r = found.get(x['source_match_id'])
            if not r:
                continue
            by[league, 'found'] += 1
            points = ' '.join(f'{a}-{b}' for a, b in r[7])
            exact = (dt.datetime.fromisoformat(r[1]) == dt.datetime.fromisoformat(x['scheduled_utc']) and all(r[8]) and r[8][0] != r[8][1]
                     and [str(v) for v in r[6]] == [x['sets_home'], x['sets_away']] and points == x['set_scores'])
            by[league, 'exact' if exact else 'differs'] += 1
            if exact:
                proven[x['source_match_id']] = [str(v) for v in r[8]]
    if proven:
        (state/ROOT/'ids.json.gz').write_bytes(gzip.compress(json.dumps(proven, sort_keys=True, separators=(',', ':')).encode(), mtime=0))
    return {league: {k: n for (q, k), n in sorted(by.items()) if q == league} for league in sorted({q for q, _ in by})}


def main(argv=None, env=os.environ, state=Path('state')):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('step', choices=('reserve', 'collect'))
    parser.add_argument('--days', default='missing', help='missing, or FROM..TO')
    parser.add_argument('--categories', default='1369,1713')
    parser.add_argument('--max-calls', type=int, required=True)
    args = parser.parse_args(argv)
    categories = args.categories.split(',')
    if not 1 <= args.max_calls <= DAILY*len(KEYS) or not set(categories) <= set(CATEGORIES):
        raise ValueError('invalid request')
    days = missing_days(state) if args.days == 'missing' else between(*args.days.split('..'))
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    todo, folder = plan(state, days, categories, args.max_calls), state/ROOT
    if args.step == 'reserve':
        used = usage(state, today)
        planned = shares(accounts(env), used, len(todo))
        save_usage(state, today, {n: used.get(n, 0)+planned.get(n, 0) for n in {*used, *planned}})
        (folder/'reservation.json').write_text(json.dumps(dict(day=today, shares=planned)), encoding='utf8')
        return 0
    if json.loads((folder/'reservation.json').read_text(encoding='utf8'))['day'] != today:
        raise ValueError('old reservation')
    report = collect(state, todo, env, today)
    report['check'] = check(state)
    (folder/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf8')
    return int(not report['stored'] and bool(todo))


if __name__ == '__main__':
    raise SystemExit(main())
