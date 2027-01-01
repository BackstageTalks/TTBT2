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
from allsports_quota_client import AccountClient, Stop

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


def provider_state(state):
    """Private, durable per-alias observation; absent legacy use is not proof of capacity."""
    path = state/ROOT/'provider.json'
    if path.exists():
        records = json.loads(path.read_text(encoding='utf8'))
        if not isinstance(records, dict):
            raise ValueError('invalid provider ledger')
        return records
    legacy = state/ROOT/'usage.json'
    old = json.loads(legacy.read_text(encoding='utf8')) if legacy.exists() else {}
    return {n: {'status': 'unverified'} for n, count in old.get('calls', {}).items() if count}


def save_provider(state, records):
    path = state/ROOT/'provider.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, sort_keys=True), encoding='utf8')


def provider_room(record, now):
    if record is None:             # first meaningful request, not a separate probe
        return 1
    if not isinstance(record, dict):
        return 0
    status, reset = record.get('status'), record.get('reset_at')
    if status != 'observed' or type(reset) is not int or reset <= 0:
        return 0
    remaining = record.get('remaining')
    if type(remaining) is not int or not 0 <= remaining <= DAILY or record.get('limit') != DAILY:
        return 0
    if now >= reset:
        return 1                  # reset is only permission to re-observe once
    return max(0, remaining-KEEP)


def parse_quota(headers, now):
    values = []
    for field in ('limit', 'remaining', 'reset'):
        raw = headers.get('x-ratelimit-requests-' + field)
        if not isinstance(raw, str) or not raw.isascii() or not raw.isdecimal() or len(raw) > 10:
            raise ValueError('missing or malformed provider quota')
        values.append(int(raw))
    limit, remaining, reset = values
    if limit != DAILY or not 0 <= remaining <= limit or not 1 <= reset <= 86400:
        raise ValueError('unexpected provider quota')
    # RapidAPI requests-reset is a duration in seconds. Round up to avoid an early reset.
    return dict(status='observed', limit=limit, remaining=remaining, reset_at=int(now)+reset+1)


def shared_mode(env):
    enabled = env.get('ALLSPORTS_SHARED_CLIENT_ENABLED', '')
    ready = env.get('ALLSPORTS_SHARED_CLIENT_MIGRATION_READY', '')
    if enabled in ('', 'off') and ready in ('', 'off'):
        return False
    if enabled == ready == 'on':
        return True
    raise Stop('shared_cutover_incomplete')


def shared_credentials(env):
    pepper = (env.get('ALLSPORTS_SHARED_QUOTA_PEPPER') or '').encode()
    token = env.get('ALLSPORTS_QUOTA_TOKEN_TTBT2') or ''
    if len(pepper) < 32 or len(token) < 32:
        raise Stop('shared_credentials_missing')
    return pepper, token


def reserve(state, names, today, wanted, now, shared=False):
    if shared:
        # Local UTC cap remains conservative; central reserve precedes each GET.
        used = usage(state, today)
        planned = shares(names, used, wanted)
        save_usage(state, today, {n: used.get(n, 0)+planned.get(n, 0) for n in {*used, *planned}})
        (state/ROOT/'reservation.json').write_text(json.dumps(dict(day=today, shares=planned,
                    mode='shared')), encoding='utf8')
        return planned
    used = usage(state, today)
    records = provider_state(state)
    planned = shares(names, used, wanted, {n: provider_room(records.get(n), now) for n in names})
    before = {n: records.get(n) for n in planned}
    # Persist a pessimistic hold before the workflow saves the reservation remotely.
    # A missing response or interrupted run cannot restore an unknown balance.
    for n in planned:
        record = records.get(n)
        records[n] = (dict(record, status='pending') if record and record.get('reset_at', 0) > now
                      else {'status': 'pending'})
    save_usage(state, today, {n: used.get(n, 0)+planned.get(n, 0) for n in {*used, *planned}})
    save_provider(state, records)
    (state/ROOT/'reservation.json').write_text(json.dumps(dict(day=today, shares=planned, before=before)), encoding='utf8')
    return planned


def shares(names, used, wanted, provider_rooms=None):
    """The wanted requests spread evenly, so one refused account costs little and a small run tests every key."""
    room, out = {n: min(DAILY-KEEP-used.get(n, 0), provider_rooms[n]) if provider_rooms is not None else DAILY-KEEP-used.get(n, 0) for n in names}, Counter()
    while wanted > 0 and any(room[n] > out[n] for n in names):
        for name in names:
            if wanted > 0 and room[name] > out[name]:
                out[name] += 1
                wanted -= 1
    return dict(out)


def fetch(opener, key, day, category, clock):
    y, m, d = day.split('-')
    url = f'https://{HOST}/api/table-tennis/category/{category}/events/{int(d)}/{int(m)}/{y}'
    request = Request(url, headers={'x-rapidapi-key': key, 'x-rapidapi-host': HOST, 'Accept': 'application/json',
                                    'User-Agent': 'BlinQ-TTBT/1.0'})
    with opener.open(request, timeout=60) as reply:
        quota = parse_quota(reply.headers, clock().timestamp())
        raw = reply.read(MAX_BYTES+1)
        if len(raw) > MAX_BYTES:
            raise ValueError('oversized')
        events = json.loads(raw).get('events') if reply.status == 200 else [] if reply.status == 204 else None
        if not isinstance(events, list):
            raise ValueError('unexpected answer')
        return [compact(e) for e in events], quota


def collect_shared(state, todo, env, today, opener, pause, clock):
    pepper, token = shared_credentials(env)
    reservation = json.loads((state/ROOT/'reservation.json').read_text(encoding='utf8'))
    keys, used = accounts(env), usage(state, today)
    left = reservation.get('shares')
    if (reservation.get('mode') != 'shared' or reservation.get('day') != today
            or not isinstance(left, dict) or any(k not in keys or type(n) is not int
            or not 1 <= n <= DAILY-KEEP or not n <= used.get(k, 0) <= DAILY-KEEP
            for k, n in left.items())):
        raise Stop('invalid_shared_plan')
    left = dict(left)
    # Consume the plan before any transport. Existing workflow persists the
    # pessimistic usage before collection; retain uncertainty after a crash.
    (state/ROOT/'reservation.json').write_text(json.dumps(dict(day=today, shares={},
                mode='shared')), encoding='utf8')
    report = dict(day=today, started=clock().isoformat(), mode='shared',
                  attempts={}, stored=0, rows=0, empty=[], failed=[], stopped=False)
    clients = {n: AccountClient('TTBT2', n, keys[n], pepper, token, enabled=True,
                               opener=opener) for n in left}
    names = list(left)
    for day, category in todo:
        while names and left[names[0]] <= 0:
            names.pop(0)
        if not names or clock().date().isoformat() != today:
            break
        name = names[0]
        left[name] -= 1
        report['attempts'][name] = report['attempts'].get(name, 0)+1
        y, m, d = day.split('-')
        try:
            status, raw = clients[name].get(
                f'/api/table-tennis/category/{category}/events/{int(d)}/{int(m)}/{y}')
            events = [] if status == 204 else json.loads(raw).get('events')
            if not isinstance(events, list):
                raise ValueError('invalid_response')
            rows = [compact(e) for e in events]
        except Exception:
            report['stopped'] = True
            report['failed'].append([day, category, 'shared_attempt_stopped'])
            break
        if not rows:
            report['empty'].append([day, category])
        path = target(state, day, category)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(json.dumps(rows, ensure_ascii=False).encode(), mtime=0))
        report['stored'] += 1
        report['rows'] += len(rows)
        pause(1.1)
    return report


def collect(state, todo, env, today, opener=None, pause=time.sleep, clock=lambda: dt.datetime.now(dt.timezone.utc)):
    if shared_mode(env):
        return collect_shared(state, todo, env, today, opener, pause, clock)
    if json.loads((state/ROOT/'reservation.json').read_text(encoding='utf8')).get('mode') == 'shared':
        raise Stop('shared_reservation_requires_cutover')
    keys, used = accounts(env), usage(state, today)
    # The reservation put the planned share of every key into usage.json already.
    reservation = json.loads((state/ROOT/'reservation.json').read_text(encoding='utf8'))
    left = dict(reservation['shares'])
    before = reservation['before']
    records = provider_state(state)
    if reservation.get('day') != today or set(left) != set(before) or any(
            type(n) is not int or n <= 0 or n > DAILY-KEEP or n > provider_room(before[k], clock().timestamp())
            or used.get(k, 0) < n or records.get(k, {}).get('status') != 'pending'
            for k, n in left.items()):
        raise ValueError('missing or invalid provider reservation')
    opener, names = opener or build_opener(NoRedirect()), [n for n in left if n in keys]
    report = dict(day=today, started=clock().isoformat(), missing_keys=[n for n in KEYS if n not in keys],
                  quota_held=[n for n in keys if n not in left and not provider_room(records.get(n), clock().timestamp())], refused={},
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
            rows, quota = fetch(opener, keys[name], day, category, clock)
        except HTTPError as error:
            report['failed'].append([day, category, error.code])
            records[name] = {'status': 'unverified'}
            names.pop(0)
            if error.code in (401, 403, 429):
                report['refused'][name] = error.code
            else:
                bad += 1
            continue
        except Exception as error:
            report['failed'].append([day, category, type(error).__name__])
            records[name] = {'status': 'unverified'}
            names.pop(0)
            bad += 1
            continue
        bad = 0
        previous = before[name] if report['calls'][name] == 1 else records[name]
        if (previous and previous.get('status') == 'observed' and
                clock().timestamp() < previous.get('reset_at', 0) and
                quota['remaining'] >= previous['remaining']):
            records[name] = {'status': 'unverified'}
            names.pop(0)
            report['failed'].append([day, category, 'contradictory quota'])
            continue
        records[name] = quota
        if quota['remaining'] <= KEEP:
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
    # A planned but unused alias can safely recover its original observation.
    for name in left:
        if not report['calls'].get(name):
            if before[name] is None:
                records.pop(name, None)
            else:
                records[name] = before[name]
    save_provider(state, records)
    # Consume the local reservation; the workflow persists this with the data.
    (state/ROOT/'reservation.json').write_text(json.dumps(dict(day=today, shares={}, before={})), encoding='utf8')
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
        shared = shared_mode(env)
        if shared:
            shared_credentials(env)
        elif (folder/'reservation.json').exists() and json.loads(
                (folder/'reservation.json').read_text(encoding='utf8')).get('mode') == 'shared':
            raise Stop('shared_cutover_requires_manual_rollback')
        reserve(state, accounts(env), today, len(todo), dt.datetime.now(dt.timezone.utc).timestamp(), shared=shared)
        return 0
    if json.loads((folder/'reservation.json').read_text(encoding='utf8'))['day'] != today:
        raise ValueError('old reservation')
    report = collect(state, todo, env, today)
    report['check'] = check(state)
    (folder/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf8')
    return int(report.get('stopped', False) or (not report['stored'] and bool(todo)))


if __name__ == '__main__':
    raise SystemExit(main())
