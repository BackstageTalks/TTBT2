"""Private, isolated Setka projection. No canonical player writes."""
import csv
import gzip
import json
import os
import re
import time
import unicodedata
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from ttbt import parse_time
from ttbt_keys import KEYS, GAP
from ttbt_pulse_daily import (TZ, NoRedirect, choose_key, plan, read_body,
                              timestamp, validated_shape)
from ttbt_pulsescore import number, odd, ufo
from ttbt_tipsport import on

LEAGUES = {
    'setka': ('fortuna', 'Setka Cup - muži'),
    'setka-ua': ('tipsport', 'Setka Cup - Ukrajina'),
    'setka-md': ('tipsport', 'Setka Cup - Moldavsko'),
}
HOUR = timedelta(hours=1)
THRESHOLD = .72
SIDES = ('home', 'away')


def norm(name):
    clean = unicodedata.normalize('NFKD', name.casefold())
    return ' '.join(''.join(c for c in clean if not unicodedata.combining(c)).split())


def score(pair):
    values = list(map(number, pair))
    if None not in values and sorted(values) in ([0, 3], [1, 3], [2, 3]):
        return values


def archive(rows, now):
    ids = defaultdict(set)
    games = []
    for r in rows:
        if r['league'] != 'Setka Cup':
            continue
        start = parse_time(r['scheduled_utc'])
        final = r['source_final_at_utc']
        if start + HOUR > now or (final and parse_time(final) > now):
            continue
        names = [norm(r[s+'_name']) for s in SIDES]
        for s, name in zip(SIDES, names):
            uid = r['source_'+s+'_id'].strip()
            if uid and name:
                ids[name].add(uid)
        result = score(r['sets_'+s] for s in SIDES)
        if result:
            games.append((start, names, result))
    return {n: next(iter(v)) for n, v in ids.items() if len(v) == 1}, games


def probability(ratings, a, b):
    return 1 / (1 + 10 ** ((ratings[b] - ratings[a]) / 400))


def model(index, games):
    ratings, counts = Counter(), Counter()
    unique = {}
    for start, names, result in games:
        a, b = [index.get(n) for n in names]
        if not a or not b or a == b:
            continue
        key = (start, min(a,b), max(a,b))
        ordered = result if a < b else result[::-1]
        if unique.setdefault(key, ordered) != ordered:
            unique[key] = None
    for (_, a, b), result in sorted(unique.items()):
        if result:
            change = 20 * (int(result[0] == 3) - probability(ratings, a, b))
            ratings[a] += change
            ratings[b] -= change
            counts.update([a,b])
    return ratings, counts


def prices(row):
    markets = [m for m in row['markets'] if on(m) and m.get('canonicalMarket') == 'MATCH_RESULT'
               and m.get('period') == 'FULL_TIME' and m.get('line') is None]
    if len(markets) != 1:
        return
    values = {}
    for option in markets[0]['selections']:
        side = option.get('canonicalOutcome')
        value = odd(option.get('odds'))
        if not on(option) or not value or side in values or side not in ('HOME','AWAY'):
            return
        values[side] = float(value)
    if len(values) == 2:
        return [values['HOME'], values['AWAY']]


def finished(row, start, seen):
    status = row.get('settlement') or {}
    if (status.get('state') == 'final' and status.get('final') is True
            and status.get('inPlay') is False and status.get('finalAt')
            and start < parse_time(status['finalAt']) <= parse_time(row['updatedAt']) <= seen):
        return score((row.get('score') or {}).get(s) for s in SIDES)


def project(data, history, book, league, rows, results, seen, clock=timestamp):
    picks = data.setdefault('picks', {})
    finals = data.setdefault('finals', {})
    players = data.setdefault('players', {})
    index, games = archive(history, seen)
    for game in finals.values():
        start = parse_time(game['start'])
        if start + HOUR <= seen and parse_time(game['seen']) <= seen:
            games.append((start, game['names'], game['score']))
    ratings, counts = model(index, games)
    if not results:
        offered = {norm(r[s]) for r in rows if r.get('league') == league for s in SIDES}
        data.setdefault('coverage', {})[league] = dict(
            seen=seen.isoformat(), offered=len(offered), unique=len(offered & index.keys()))
    ids = Counter(str(r.get('eventId')) for r in rows)
    for r in rows:
        eid = str(r.get('eventId'))
        valid = ufo(eid, 'mtch') if book == 'fortuna' else re.fullmatch(r'[1-9][0-9]*', eid)
        if (not valid or ids[eid] != 1 or
                r.get('league') != league or r.get('sport') != 'table_tennis'):
            continue
        key = book + ':' + eid
        names = [norm(r[s]) for s in SIDES]
        start = parse_time(r['startTime'])
        old = picks.get(key)
        if key in finals:
            continue
        if old and (old['start'] != start.isoformat() or old['league'] != league
                    or sorted(old['names']) != sorted(names)):
            old['withdrawn'] = True
            continue
        status = str(r.get('status', '')).casefold()
        if (r.get('cancelled') or r.get('canceled') or r.get('postponed')
                or status in ('cancelled', 'canceled', 'postponed')):
            if old:
                old['withdrawn'] = True
            continue
        if results:
            result = finished(r, start, seen)
            if result:
                finals[key] = dict(start=start.isoformat(), names=names, score=result, seen=seen.isoformat())
                if old and not old.get('withdrawn'):
                    old['score'] = result if names == old['names'] else result[::-1]
            continue
        if old or r.get('live') is not False:
            continue
        people = [index.get(n) for n in names]
        if len(set(people)) < 2 or min(counts[i] for i in people) < 30:
            continue
        p = probability(ratings, *people)
        if max(p, 1-p) < THRESHOLD:
            continue
        odds = prices(r)
        now = clock()
        if (not odds or not seen - 6*HOUR <= parse_time(r['updatedAt']) <= seen <= now
                or start <= now + timedelta(minutes=2 if book == 'fortuna' else 5)):
            continue
        for uid, side in zip(people, SIDES):
            players[uid] = dict(name=r[side], image=None, country=None)
        picks[key] = dict(league=league, start=start.isoformat(), people=people, names=names,
                          probability=p, issued=now.isoformat(), top=False, score=None,
                          model='Setka Elo', odds=odds, totals=[], observed=seen.isoformat(),
                          source=book, label=' - '.join(r[s] for s in SIDES))


def page(data, now):
    rows = [dict({k:v for k,v in pick.items() if k != 'names'}, event_id=key.split(':', 1)[1])
            for key, pick in data['picks'].items() if not pick.get('withdrawn')]
    return dict(schema='ttbt.offline.v1', generated=now.isoformat(), players=data['players'],
                rows=sorted(rows, key=lambda r:r['start']))


def fetch(env, opener, pause=time.sleep, clock=timestamp):
    choice = env['READ_BOOK']
    book, league = LEAGUES[choice.removesuffix('-results')]
    results = choice.endswith('-results')
    _, secret = choose_key({KEYS[book]:env.get(KEYS[book])})
    url = plan(league)[int(results)]['url']
    if book == 'tipsport':
        url = url.replace('/fortuna-sk/', '/tipsport/')
    slot = env['SLOT']
    claim = Path('state/claims') / slot
    reservation = json.loads(claim.with_suffix('.calls').read_text())
    if (env['BOOK'] != book or claim.read_text().strip() != env['GITHUB_RUN_ID']
            or reservation != dict(slot=slot, book=book, calls=2)):
        raise ValueError('missing reservation')
    for attempt in (1, 2):
        if not slot.startswith(clock().astimezone(TZ).date().isoformat()+'-h'):
            raise ValueError('expired reservation')
        Path('capture/spent').write_text(f'{book} {attempt}\n')
        try:
            with opener.open(Request(url, headers={'X-Secret':secret}), timeout=15) as response:
                if response.status != 200:
                    raise ValueError('unexpected status')
                body = read_body(response)
            kind = 'results' if results else 'events'
            validated_shape(body, kind, league=league)
            return book, league, body[kind], results, clock()
        except (URLError, TimeoutError) as exc:
            if attempt == 2 or isinstance(exc, HTTPError) and exc.code != 429 and exc.code < 500:
                raise
            pause(GAP)


def run(env):
    if env.get('TTBT_SETKA') != 'on':
        return
    root = Path('state/setka')
    path = root/'ledger.json'
    data = json.loads(path.read_text()) if path.exists() else {}
    with gzip.open('state/research/tdb-apish-other-three/v1/matches.csv.gz','rt',encoding='utf8') as f:
        args = fetch(env, build_opener(NoRedirect()))
        project(data, csv.DictReader(f), *args)
    root.mkdir(exist_ok=True)
    view = page(data, timestamp())
    for name, value in [('ledger', data), ('TTBT', view)]:
        (root/(name+'.json')).write_text(json.dumps(value, allow_nan=False))
    yesterday = timestamp().astimezone(TZ).date() - timedelta(days=1)
    if not any(parse_time(r['issued']).astimezone(TZ).date() == yesterday for r in view['rows']):
        Path('capture/setka-empty').touch()


if __name__ == '__main__':
    run(os.environ)
