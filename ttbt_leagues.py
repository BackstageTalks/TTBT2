"""Czech Liga Pro and TT Cup on Fortuna: at most one Pulse board and one API.SH day list in a run.

A pick needs the model's probability, a price and the bookmaker's own favourite; the limits are private (leagues/model.json).
Forecasts use results that started an hour ago or earlier. A player is joined only when exactly one archive ID has the same
surname and initial. Results come from the API.SH day lists by the two player IDs and the start; nothing is guessed.
Private files: leagues/ledger.json (issued picks are never changed, only settled) and leagues/open-<day>.json.gz.
"""
import csv
import datetime as dt
import gzip
import heapq
import json
import math
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from ttbt import parse_time
from ttbt_apish import LIMIT, Stop, compact, fetch as day_list, words
from ttbt_keys import GAP, KEYS
from ttbt_ledger import load
from ttbt_pulse_daily import TZ, NoRedirect, choose_key, plan, read_body, timestamp, validated_shape
from ttbt_pulsescore import moneyline, ufo
from ttbt_top5 import betting_day

BOOK = 'Fortuna SK'
LEAGUES = {'czech': ('Czech Liga Pro', 'Czech Liga Pro - muži', 'czech liga pro'),
           'ttcup': ('TT Cup', 'TT Cup - muži', 'tt cup')}
ARCHIVE = 'research/tdb-apish-other-three/v1/matches.csv.gz'
ARCHIVE_END = dt.date(2026, 12, 23)     # last day of the archive; later days are read one by one
HOUR = dt.timedelta(hours=1)
CUTOFF = dt.timedelta(minutes=2)        # as for every Fortuna pick
CATCH_UP = 10                           # missing past days read in one run
MONTH = LIMIT-100                       # API.SH credits left for other work
RESERVE = 20                            # stop when the provider itself reports fewer
DAY_LIMIT = 40                          # picks a day; the page takes 100 with TT Elite
LATE = dt.timedelta(days=3)             # no result by then: the pick is void


def turn(now):
    """The league of this run: the two boards take turns by the hour."""
    return ('czech', 'ttcup')[now.astimezone(TZ).hour % 2]


# ---- results ----

def complete(sets, points):
    """A finished best of five whose set points agree with the result."""
    if sorted(sets) not in ([0, 3], [1, 3], [2, 3]) or len(points) != sum(sets):
        return False
    won = [0, 0]
    for a, b in points:
        high, low = max(a, b), min(a, b)
        if 3 in won or low < 0 or not (high == 11 and low <= 9 or high > 11 and high-low == 2):
            return False
        won[b > a] += 1
    return won == list(sets)


def read_archive(path):
    """{league: [(start, ids, names, sets, points)]}"""
    out = {k: [] for k in LEAGUES}
    codes = {v[0]: k for k, v in LEAGUES.items()}
    with gzip.open(path, 'rt', encoding='utf8') as f:
        for r in csv.DictReader(f):
            code = codes.get(r['league'])
            if not code:
                continue
            points = [tuple(map(int, p.split('-'))) for p in r['set_scores'].split()]
            sets = int(r['sets_home']), int(r['sets_away'])
            if complete(sets, points):
                out[code].append((parse_time(r['scheduled_utc']), (r['source_home_id'], r['source_away_id']),
                                  (r['home_name'], r['away_name']), sets, points))
    return out


def from_list(rows):
    out = {k: [] for k in LEAGUES}
    for r in rows:
        code = next((k for k, v in LEAGUES.items() if v[2] in r[4].casefold() and 'women' not in r[4].casefold()), None)
        ids = [str(i or '') for i in (r[8] if len(r) > 8 else ('', ''))]
        points = [tuple(p) for p in r[7]]
        if code and r[5] == 'finished' and all(type(v) is int for v in r[6]) and complete(r[6], points):
            out[code].append((parse_time(r[1]), tuple(ids), (r[2], r[3]), tuple(r[6]), points))
    return out


def unpack(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def pack(path, rows):
    path.write_bytes(gzip.compress(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode(), mtime=0))


def refresh(state, key, now, opener=None):
    """Read missing past days once and today's list again. Returns a problem or None. Every credit is written before the call."""
    opener = opener or build_opener(NoRedirect())
    folder, usage = state/'elite/apish/days', state/'elite/apish/state.json'
    book = load(usage)
    month, today = now.strftime('%Y-%m'), now.date()
    left = book.get('left') if book.get('left_month') == month else None     # the balance is renewed every month
    seen_path = state/'leagues/reads.json'
    seen = load(seen_path) if seen_path.exists() else {}      # open past day: the day of its last read
    past = [ARCHIVE_END+dt.timedelta(days=i) for i in range(1, (today-ARCHIVE_END).days)]
    todo = [d for d in past if not (folder/f'{d}.json.gz').exists() and seen.get(str(d)) != str(today)]
    if now.hour < 4:    # yesterday's last matches may still be missing from its list
        todo = [d for d in todo if d < today-dt.timedelta(days=1)]
    for day in [*todo[-CATCH_UP:], *([today-dt.timedelta(days=1)] if now.hour < 4 else []), today]:
        if book['used'].get(month, 0) >= MONTH or left is not None and left <= RESERVE:
            return 'API.SH month limit'
        book['used'][month] = book['used'].get(month, 0)+1
        usage.write_text(json.dumps(book))
        try:
            events, left = day_list(str(day), key, opener, fresh=day >= today-dt.timedelta(days=1))
        except Stop as error:
            return f'API.SH {error}'
        if left is not None:
            book['left'], book['left_month'] = left, month
            usage.write_text(json.dumps(book))
        rows = []
        for event in events:
            try:
                rows.append(compact(event))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        whole = day < today-dt.timedelta(days=now.hour < 4)
        found = from_list(rows)
        # A day without one of the leagues, or with a match still open, is used but read again on each of the next three days.
        still = any(r[5] in ('notstarted', 'inprogress', 'interrupted') and any(v[2] in r[4].casefold() for v in LEAGUES.values()) for r in rows)
        if whole:
            whole = all(found.values()) and not still or day < today-LATE
            if whole:
                seen.pop(str(day), None)
            else:
                seen[str(day)] = str(today)
            seen_path.write_text(json.dumps(seen))
        pack(folder/f'{day}.json.gz' if whole else state/f'leagues/open-{day}.json.gz', rows)
        if whole:
            (state/f'leagues/open-{day}.json.gz').unlink(missing_ok=True)
    return None


def history(state):
    out = read_archive(state/ARCHIVE)
    paths = [p for p in sorted((state/'elite/apish/days').glob('20??-??-??.json.gz')) if p.name[:10] > str(ARCHIVE_END)]
    known = {p.name[:10] for p in paths}
    paths += [p for p in sorted((state/'leagues').glob('open-*.json.gz')) if p.name[5:15] not in known]
    for path in paths:
        for code, rows in from_list(unpack(path)).items():
            out[code] += rows
    for code, rows in out.items():
        seen = {}
        for r in sorted(rows, key=lambda r: r[0]):
            seen.setdefault((r[0], frozenset(r[2])), r)
        out[code] = list(seen.values())
    return out


# ---- players and model ----

def tokens(name):
    return tuple(words(name))


def same(a, b):
    """The same surname and initial, or the same words; a and b are tokens()."""
    if len(a) < 2 or len(b) < 2:
        return False
    if set(a) == set(b):
        return True
    for x, y in ((a, b), (b, a)):
        initials, full = [w for w in x if len(w) == 1], {w for w in x if len(w) > 1}
        rest = [w for w in y if w not in x]
        if len(initials) == 1 and full and full <= set(y) and len(rest) == 1 and rest[0][0] == initials[0]:
            return True
    return False


class Players:
    def __init__(self, games):
        self.ids = defaultdict(set)
        for _, ids, names, _, _ in games:
            for uid, name in zip(ids, names):
                if uid:
                    self.ids[tokens(name)].add(uid)
        self.cache = {}

    def find(self, name):
        key = tokens(name)
        if key not in self.cache:
            found = {uid for other, ids in self.ids.items() if same(key, other) for uid in ids}
            self.cache[key] = found.pop() if len(found) == 1 else None
        return self.cache[key]


class Form:
    """Fast and slow Elo, share of points, meetings and the form of the day. The order of updates is the one of the study."""
    def __init__(self):
        self.fast, self.slow, self.share = defaultdict(float), defaultdict(float), defaultdict(float)
        self.games, self.meetings, self.last = Counter(), defaultdict(list), defaultdict(list)

    def add(self, start, a, b, sets, points):
        won = 1. if sets[0] > sets[1] else 0.
        for table, k in ((self.fast, .16), (self.slow, .05)):
            change = k*(won-1/(1+math.exp(table[b]-table[a])))
            table[a] += change
            table[b] -= change
        pa, pb = sum(p[0] for p in points), sum(p[1] for p in points)
        change = .8*((pa/(pa+pb)-.5)*8-(self.share[a]-self.share[b]))*.06
        self.share[a] += change
        self.share[b] -= change
        self.games.update((a, b))
        pair = min(a, b), max(a, b)
        self.meetings[pair].append(1 if (won == 1) == (a == pair[0]) else -1)
        for uid, value in ((a, won), (b, 1-won)):
            self.last[uid] = [*self.last[uid], (start, value-.5)][-30:]

    def features(self, start, a, b):
        pair = min(a, b), max(a, b)
        met = self.meetings[pair][-20:]
        today = lambda uid: sum(v for t, v in self.last[uid] if dt.timedelta(0) <= start-t < 8*HOUR)
        return (self.fast[a]-self.fast[b], self.slow[a]-self.slow[b], self.share[a]-self.share[b],
                sum(met)/(len(met)+6)*(1 if a == pair[0] else -1), today(a)-today(b))


def rate(games, players, now):
    form = Form()
    for start, ids, names, sets, points in sorted(games, key=lambda g: g[0]):
        a, b = [uid or players.find(name) for uid, name in zip(ids, names)]
        if a and b and a != b and start+HOUR <= now:
            form.add(start, a, b, sets, points)
    return form


def probability(weights, features):
    return 1/(1+math.exp(-sum(w*x for w, x in zip(weights, features))))


# ---- offer and settlement ----

def issue(ledger, code, rows, seen, form, players, rule, clock=timestamp, counts=None):
    """Add new picks. An issued pick is never replaced, also when the board repeats or moves the match."""
    name, board_name, _ = LEAGUES[code]
    counts = Counter() if counts is None else counts
    new = 0
    ids = Counter(r.get('eventId') for r in rows)
    for r in rows:
        try:
            key = str(r['eventId'])
            start, updated = parse_time(r['startTime']), parse_time(r['updatedAt'])
            names = [r['home'], r['away']]
            if (not ufo(key, 'mtch') or ids[r['eventId']] != 1 or r.get('league') != board_name or r.get('live') is not False
                    or not seen-6*HOUR <= updated <= seen or not seen < start <= seen+24*HOUR):
                counts['board_or_time'] += 1
                continue
            offer = moneyline(r, names)
            people = [players.find(n) for n in names]
        except (KeyError, TypeError, ValueError, AttributeError):
            counts['malformed'] += 1
            continue
        if not offer:
            counts['no_price'] += 1
            continue
        if None in people or people[0] == people[1]:
            counts['identity'] += 1
            continue
        if min(form.games[p] for p in people) < rule['games']:
            counts['history'] += 1
            continue
        # An issued event stays as it was, also when it moves. The same two players at the same hour are one match, also under a new ID.
        if 'fortuna:'+key in ledger or any(p['league'] == name and sorted(p['ids']) == sorted(people) and abs(parse_time(p['start'])-start) < HOUR for p in ledger.values()):
            counts['duplicate'] += 1
            continue
        if sum(betting_day(parse_time(p['start'])) == betting_day(start) for p in ledger.values()) >= DAY_LIMIT:
            counts['limit'] += 1
            continue
        p = probability(rule['weights'][code], form.features(start, *people))
        side = int(p < .5)
        prices = [float(offer[0]), float(offer[1])]
        now = clock()
        if max(p, 1-p) < rule['probability']:
            counts['model'] += 1
            continue
        if prices[side] < rule['price']:
            counts['floor'] += 1
            continue
        if prices[side] >= prices[1-side]:
            counts['market'] += 1
            continue
        if not 1 <= sum(1/v for v in prices) <= 1.25:
            counts['margin'] += 1
            continue
        if start <= now+CUTOFF:
            counts['late'] += 1
            continue
        counts['issued'] += 1
        ledger['fortuna:'+key] = dict(league=name, start=start.isoformat(), players=names, ids=people, side=side, probability=round(max(p, 1-p), 6),
                                      price=prices[side], observed=seen.isoformat(), issued=now.isoformat(), book=BOOK, score=None)
        new += 1
    return new


def settle(ledger, results, now):
    done = 0
    for p in ledger.values():
        if p['score'] is not None or p.get('excluded'):
            continue
        start, code = parse_time(p['start']), next(k for k, v in LEAGUES.items() if v[0] == p['league'])
        if now < start+HOUR/3:
            continue
        # One result belongs to one pick: the nearest of these two players, and only once.
        meetings = [q for q in ledger.values() if q is not p and q['league'] == p['league'] and set(q['ids']) == set(p['ids'])]
        used = {q.get('result_start') for q in meetings}
        found = [(abs(r[0]-start), r) for r in results[code] if abs(r[0]-start) <= HOUR and set(r[1]) == set(p['ids'])
                 and r[0] <= now and r[0].isoformat() not in used and all(abs(r[0]-start) < abs(r[0]-parse_time(q['start'])) for q in meetings)]
        found.sort(key=lambda f: f[0])
        if found and (len(found) == 1 or found[1][0]-found[0][0] >= HOUR/2):
            r = found[0][1]
            p['score'] = list(r[3]) if list(r[1]) == p['ids'] else list(r[3])[::-1]
            p['settled'], p['result_start'] = now.isoformat(), r[0].isoformat()
            done += 1
        elif now > start+LATE:
            p['excluded'] = True
    return done


def rows(root):
    """Picks for TTBT.json, no player IDs."""
    path = root/'leagues/ledger.json'
    keys = 'league', 'start', 'players', 'side', 'probability', 'price', 'observed', 'book', 'score'
    return [dict({k: p[k] for k in keys}, issued=p['issued'], **(dict(excluded=True) if p.get('excluded') else {}))
            for p in (load(path) if path.exists() else {}).values()]


def board(env, code, opener=None, pause=time.sleep, clock=timestamp):
    """One Fortuna board of the reserved slot, repeated once after a busy minute or an outage."""
    opener = opener or build_opener(NoRedirect())
    league = LEAGUES[code][1]
    _, key = choose_key({KEYS['fortuna']: env.get(KEYS['fortuna'])})
    if not env['SLOT'].startswith(clock().astimezone(TZ).date().isoformat()):
        raise ValueError('expired reservation')
    for attempt in (1, 2):
        Path('capture/spent').write_text(f'fortuna {attempt}\n')
        try:
            with opener.open(Request(plan(league)[0]['url'], headers={'X-Secret': key, 'Accept': 'application/json', 'Accept-Encoding': 'gzip'}), timeout=15) as r:
                body = read_body(r)
            validated_shape(body, 'events', league=league)
            return body['events'], clock()
        except (URLError, TimeoutError, ConnectionError) as error:
            if attempt == 2 or isinstance(error, HTTPError) and error.code != 429 and error.code < 500:
                raise
            pause(GAP)


def main(env=os.environ, state=Path('state')):
    """0 when everything was read. Results are saved and settled also when one of the two sources fails."""
    problems = []
    Path('capture/spent').write_text('fortuna 0\n')      # board() counts before each request
    folder = state/'leagues'
    rule = load(folder/'model.json')
    path = folder/'ledger.json'
    ledger = load(path) if path.exists() else {}
    now = timestamp()
    problem = refresh(state, env.get('ASH_L', '').strip(), now)
    if problem:
        problems.append(problem)
    results = history(state)
    settle(ledger, results, timestamp())
    code = turn(now)
    # Without fresh results the form of the day is unknown, so no pick is made.
    today = [r for r in results[code] if r[0].date() == now.date()]
    if not problem and not today and now.hour >= 10:
        problems.append('no result of the league today')
    elif not problem:
        try:
            events, seen = board(env, code)
            players = Players(results[code])
            counts = Counter()
            issue(ledger, code, events, seen, rate(results[code], players, seen), players, rule, counts=counts)
            if env.get("TTBT_GATE_COUNTS") == "true":
                print(json.dumps({"league": code, "rows": len(events), "first_gate": counts}, sort_keys=True))
        except Exception as error:      # the settled results below are kept
            problems.append(f'board {type(error).__name__}')
    path.write_text(json.dumps(ledger, ensure_ascii=False, indent=1))
    print(problems or 'ok')
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
