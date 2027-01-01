"""Configured Fortuna leagues share one board slot and API.SH day lists.

A pick needs the model's probability, a price and the bookmaker's own favourite; the limits are private (leagues/model.json).
Forecasts use results that started an hour ago or earlier. Ambiguous archive IDs need a unique scheduled
fixture with an independently identified opponent. Results come from the API.SH day lists by the two player IDs and the start; nothing is guessed.
Private files: leagues/ledger.json (issued picks are never changed, only settled) and leagues/open-<day>.json.gz.
"""
import csv
import datetime as dt
import gzip
import hashlib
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
FIXTURE_LABELS = {'czech': 'Czech Liga Pro Czech Republic', 'ttcup': 'TT Cup Czech Republic'}
ARCHIVE = 'research/tdb-apish-other-three/v1/matches.csv.gz'
RECOVERED = 'research/allsports-history/v1/ids.json.gz'     # {event ID: player IDs} for archive rows stored without them
ARCHIVE_END = dt.date(2026, 12, 23)     # last day of the archive; later days are read one by one
HOUR = dt.timedelta(hours=1)
CUTOFF = dt.timedelta(minutes=2)        # as for every Fortuna pick
CATCH_UP = 10                           # missing past days read in one run
MONTH = LIMIT-100                       # API.SH credits left for other work
RESERVE = 20                            # stop when the provider itself reports fewer
DAY_LIMIT = 40                          # picks a day; the page takes 100 with TT Elite
LATE = dt.timedelta(days=3)             # no result by then: the pick is void
FIRST = dt.timedelta(minutes=75)         # with MoviOdds on, API.SH decides only picks still open this long after the start


CANDIDATES = {'setka': ('Setka Cup', 'Setka Cup - muži', 'Setka Cup Ukraine')}


def registry(model, ledger):
    """Legacy weights opt in only the original pair. New entries always need an explicit mode."""
    catalog = {**LEAGUES, **CANDIDATES}
    active, errors = {}, []
    entries = model.get('leagues', {})
    if not isinstance(entries, dict):
        entries = {}
        errors.append('invalid league registry')
    for code in dict.fromkeys([*LEAGUES, *entries]):
        try:
            item = entries.get(code, {})
            if code not in catalog:
                fields = tuple(item[k] for k in ('name', 'fortuna', 'api'))
                if not all(isinstance(v, str) and v.strip() for v in fields) or any(
                        a.casefold() == b.casefold() for old in catalog.values() for a, b in zip(fields, old)):
                    raise ValueError
                catalog[code] = fields
            legacy = code in LEAGUES and code not in entries
            if legacy and (not isinstance(model.get('weights'), dict) or code not in model['weights']):
                errors.append(f'missing weights for {code}')
                continue
            if not legacy and code in LEAGUES and 'mode' not in item:
                errors.append(f'missing mode for {code}')
                continue
            mode = 'on' if legacy else item.get('mode', 'off')
            if mode == 'off':
                continue
            if type(item.get('model_only', False)) is not bool or item.get('model_only') and mode != 'shadow':
                raise ValueError
            rule = model if legacy else item
            weights = model['weights'][code] if legacy else item['weights']
            if (mode not in ('shadow', 'on') or not isinstance(weights, list) or len(weights) != 5
                    or not all(type(w) in (float, int) and math.isfinite(w) for w in weights)
                    or not .5 <= rule['probability'] <= 1 or not 1 < rule['price'] < math.inf
                    or type(rule['games']) is not int or rule['games'] < 0):
                raise ValueError
            active[code] = dict(rule, mode=mode, weights={code: weights})
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            errors.append('invalid league configuration')
    # Preserve the result identity even if a private entry has since been deleted.
    for pick in ledger.values():
        if pick.get('api') and pick['score'] is None and not pick.get('excluded'):
            if not any(v[0] == pick['league'] for v in catalog.values()):
                catalog['retired:'+pick['league']] = (pick['league'], '', pick['api'])
    order = model.get('order', [])
    if not isinstance(order, list) or not all(isinstance(k, str) for k in order):
        errors.append('invalid order')
        order = []
    return catalog, {k: active[k] for k in dict.fromkeys(order + list(active)) if k in active}, errors


def turn(now, order=tuple(LEAGUES)):
    return tuple(order)[now.astimezone(TZ).hour % len(order)] if order else None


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


def read_archive(path, catalog=LEAGUES, recovered=None):
    """{league: [(start, ids, names, sets, points)]}. `recovered` fills only rows without IDs, by the same event ID."""
    out = {k: [] for k in catalog}
    codes = {v[0]: k for k, v in catalog.items()}
    with gzip.open(path, 'rt', encoding='utf8') as f:
        for r in csv.DictReader(f):
            try:
                code = codes.get(r['league'])
                if not code:
                    continue
                points = [tuple(map(int, p.split('-'))) for p in r['set_scores'].split()]
                sets = int(r['sets_home']), int(r['sets_away'])
                if complete(sets, points):
                    ids = r['source_home_id'], r['source_away_id']
                    if not all(ids):
                        ids = tuple((recovered or {}).get(r['source_match_id']) or ids)
                    out[code].append((parse_time(r['scheduled_utc']), ids,
                                      (r['home_name'], r['away_name']), sets, points))
            except (TypeError, KeyError, ValueError, AttributeError):
                continue
    return out


def match_code(label, catalog):
    label = label.casefold()
    if 'women' not in label:
        for k, v in catalog.items():
            if (v[2] in label if k in LEAGUES else v[2].casefold() == label):
                return k


def from_list(rows, catalog=LEAGUES):
    out = {k: [] for k in catalog}
    for r in rows:
        try:
            code = match_code(r[4], catalog)
            if not code or r[5] != 'finished':
                continue
            ids = tuple(str(i or '') for i in (r[8] if len(r) > 8 else ('', '')))
            points = [tuple(p) for p in r[7]]
            if (len(ids) == 2 and all(isinstance(n, str) for n in r[2:4])
                    and all(type(v) is int for v in r[6]) and complete(r[6], points)):
                out[code].append((parse_time(r[1]), ids, (r[2], r[3]), tuple(r[6]), points))
        except (IndexError, TypeError, KeyError, ValueError, AttributeError):
            continue
    return out


def unpack(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def pack(path, rows):
    path.write_bytes(gzip.compress(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode(), mtime=0))


def refresh(state, key, now, opener=None, catalog=LEAGUES, ledger=None):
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
        # Real observed timestamps from this existing provider request, not the
        # run start, a cached file mtime or a later settlement time.
        stamp = os.environ.get("TTBT_SOURCE_RUNNER_ENABLED") == "on"
        started = timestamp() if stamp else None
        try:
            events, left = day_list(str(day), key, opener, fresh=day >= today-dt.timedelta(days=1))
        except Stop as error:
            return f'API.SH {error}'
        if left is not None:
            book['left'], book['left_month'] = left, month
            usage.write_text(json.dumps(book))
        observed = timestamp() if stamp else None
        rows = []
        for event in events:
            try:
                rows.append(compact(event))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        # Save only fresh, fully decoded observations from the existing fetch,
        # before older vanished fixtures are merged into the list. A failed
        # witness must not interrupt the ordinary offer or result processing.
        if stamp and day >= today-dt.timedelta(days=1) and len(rows)==len(events):
            try:
                from ttbt_source_bindings import record_apish
                record_apish(state,os.environ.get("GITHUB_RUN_ID"),str(day),started,observed,rows,ledger or {})
            except (OSError,ValueError,TypeError):
                print("::warning::TT API.SH observation unavailable")
        # A partial later response must not erase a result already observed.
        previous = state/f'leagues/open-{day}.json.gz'
        empty = not rows
        if previous.exists():
            present = {r[0] for r in rows}
            # Keep vanished fixtures pending through the late window too.
            rows.extend(r for r in unpack(previous) if r[0] not in present and
                        r[5] in ('finished', 'notstarted', 'inprogress', 'interrupted'))
        whole = day < today-dt.timedelta(days=now.hour < 4)
        if whole:
            # Empty league schedules are normal. Retry incomplete feeds and outstanding fixtures.
            pending = any(len(r) > 5 and r[5] in ('notstarted', 'inprogress', 'interrupted')
                          and match_code(r[4], catalog) for r in rows)
            waiting = any(p['score'] is None and not p.get('excluded') and parse_time(p['start']).date() == day
                          for p in (ledger or {}).values())
            whole = day < today-LATE or (not empty and not pending and not waiting)
            if whole:
                seen.pop(str(day), None)
            else:
                seen[str(day)] = str(today)
            seen_path.write_text(json.dumps(seen))
        pack(folder/f'{day}.json.gz' if whole else state/f'leagues/open-{day}.json.gz', rows)
        if whole:
            previous.unlink(missing_ok=True)
        if empty and day == today:
            return 'empty API.SH day'
    return None


def history(state, catalog=LEAGUES):
    path = state/RECOVERED
    out = read_archive(state/ARCHIVE, catalog, unpack(path) if path.exists() else None)
    # Backfill additional competitions from existing full day lists, without provider requests.
    extra = {k: v for k, v in catalog.items() if not out[k] and k not in LEAGUES}
    if extra:
        for path in sorted((state/'elite/apish/days').glob('20??-??-??.json.gz')):
            if path.name[:10] <= str(ARCHIVE_END):
                for code, rows in from_list(unpack(path), extra).items():
                    out[code] += rows
    paths = [p for p in sorted((state/'elite/apish/days').glob('20??-??-??.json.gz')) if p.name[:10] > str(ARCHIVE_END)]
    known = {p.name[:10] for p in paths}
    paths += [p for p in sorted((state/'leagues').glob('open-*.json.gz')) if p.name[5:15] not in known]
    for path in paths:
        for code, rows in from_list(unpack(path), catalog).items():
            out[code] += rows
    for code, rows in out.items():
        seen = {}
        for r in sorted(rows, key=lambda r: r[0]):
            pair = r[1] if code not in LEAGUES and all(r[1]) else r[2]
            seen.setdefault((r[0], frozenset(pair)), r)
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
        self.unlinked = set()
        for _, ids, names, _, _ in games:
            for uid, name in zip(ids, names):
                if uid:
                    self.ids[tokens(name)].add(uid)
                elif isinstance(name, str):
                    self.unlinked.add(tokens(name))
        self.cache = {}

    def candidates(self, name):
        key = tokens(name)
        if key not in self.cache:
            self.cache[key] = frozenset(uid for other, ids in self.ids.items() if same(key, other) for uid in ids)
        return self.cache[key]

    def find(self, name):
        found = self.candidates(name)
        return next(iter(found)) if len(found) == 1 else None


def fixture_identity(code, row, start, players, board_rows, schedule):
    """No alias learning. Only disambiguate one side of this specific fixture."""
    names = [row['home'], row['away']]
    choices = [players.candidates(n) for n in names]
    evidence = dict(event=row['eventId'], start=start.isoformat(), names=names,
                    candidates=[sorted(c) for c in choices])

    def reject(reason):
        return None, dict(evidence, reason=reason)

    if not all(choices):
        # Distinguish a known spelling with no native ID from an absent spelling.
        evidence['missing'] = [
            'seen_without_id' if any(same(tokens(n), x) for x in players.unlinked) else 'unknown_spelling'
            for n, ids in zip(names, choices) if not ids]
        return reject('no_archive_match')
    if choices[0] & choices[1]:
        return reject('overlapping_ids')
    if min(map(len, choices)) != 1:
        return reject('both_ambiguous')
    if code not in FIXTURE_LABELS or not schedule:
        return reject('no_schedule')
    anchor = next(iter(min(choices, key=len)))
    # Never use the same participant twice on simultaneous board rows.
    possible = choices[0] | choices[1]
    for other in board_rows:
        if other is row or other.get('league') != row['league']:
            continue
        try:
            if parse_time(other['startTime']) == start and any(
                    possible & players.candidates(other[k]) for k in ('home', 'away')):
                return reject('board_conflict')
        except (ValueError, KeyError, TypeError, AttributeError):
            return reject('invalid_board_peer')

    matches = []
    appearances = Counter()
    event_counts = Counter(str(r[0]) for r in schedule if isinstance(r, list) and r)
    for r in schedule:
        try:
            if r[4] != FIXTURE_LABELS[code] or parse_time(r[1]) != start:
                continue
            ids = r[8] if len(r) > 8 else None
            valid = (isinstance(ids, list) and len(ids) == 2 and
                     all(type(i) in (str, int) and re.fullmatch(r'[1-9][0-9]*', str(i)) for i in ids))
            pair = list(map(str, ids)) if valid else []
            appearances.update(pair)
            if not valid and any(possible & players.candidates(n) for n in r[2:4]):
                return reject('unusable_fixture')
            if anchor not in pair and not any(anchor in players.candidates(n) for n in r[2:4]):
                continue
            if (not valid or len(set(pair)) != 2 or type(r[0]) is not int
                    or r[0] <= 0 or event_counts[str(r[0])] != 1
                    or r[5] != 'notstarted'):
                return reject('unusable_fixture')
            orders = [order for order in ((0, 1), (1, 0))
                      if all(pair[j] in choices[i] and same(tokens(names[i]), tokens(r[2+j]))
                             for i, j in enumerate(order))]
            if len(orders) != 1:
                return reject('fixture_conflict')
            matches.append((str(r[0]), [pair[j] for j in orders[0]]))
        except (IndexError, TypeError, KeyError, ValueError, AttributeError):
            return reject('invalid_schedule')
    if len(matches) != 1:
        return reject('multiple_fixtures' if matches else 'no_exact_fixture')
    event, pair = matches[0]
    if any(appearances[uid] != 1 for uid in pair):
        return reject('simultaneous_appearances')
    return pair, dict(evidence, reason='confirmed', fixture=event, ids=pair)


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

def issue(ledger, code, rows, seen, form, players, rule, clock=timestamp, *, catalog=LEAGUES, audit=None, elite=None,
          schedule=(), identities=None):
    """Add new picks. An issued pick is never replaced, also when the board repeats or moves the match."""
    name, board_name, api = catalog[code]
    audit = Counter() if audit is None else audit
    audit['offered'] = len(rows)
    shadow = rule.get('mode') == 'shadow'

    new = 0
    ids = Counter(r.get('eventId') for r in rows)
    for r in rows:
        try:
            key = str(r['eventId'])
            start, updated = parse_time(r['startTime']), parse_time(r['updatedAt'])
            names = [r['home'], r['away']]
            if (not ufo(key, 'mtch') or ids[r['eventId']] != 1 or r.get('league') != board_name):
                audit['invalid'] += 1
                continue
            if (r.get('live') is not False
                    or not seen-6*HOUR <= updated <= seen or not seen < start <= seen+24*HOUR):
                audit['time'] += 1
                continue
            offer = moneyline(r, names)
            people = [players.find(n) for n in names]
        except (KeyError, TypeError, ValueError, AttributeError):
            audit['invalid'] += 1
            continue
        fixture = None
        if None in people or people[0] == people[1]:
            people, evidence = fixture_identity(code, r, start, players, rows, schedule)
            if identities is not None:
                identities.append(evidence)
            if not people:
                audit['name'] += 1
                continue
            fixture = evidence['fixture']
        if min(form.games[p] for p in people) < rule['games']:
            audit['games'] += 1
            continue
        if not offer:
            audit['price'] += 1
            continue
        # An issued event stays as it was, also when it moves. The same two players at the same hour are one match, also under a new ID.
        if 'fortuna:'+key in ledger or any(p['league'] == name and sorted(p['ids']) == sorted(people) and abs(parse_time(p['start'])-start) < HOUR for p in ledger.values()):
            audit['duplicate'] += 1
            continue
        day = betting_day(start)
        issued = [p for p in ledger.values() if bool(p.get('shadow')) == shadow and betting_day(parse_time(p['start'])) == day]
        capacity = DAY_LIMIT if shadow else min(DAY_LIMIT, 100-(elite or {}).get(day, 0))
        if len(issued) >= capacity:
            audit['limit'] += 1
            continue
        p = probability(rule['weights'][code], form.features(start, *people))
        side = int(p < .5)
        prices = [float(offer[0]), float(offer[1])]
        now = clock()
        if max(p, 1-p) < rule['probability']:
            audit['probability'] += 1
            continue
        if prices[side] < rule['price'] or not 1 <= sum(1/v for v in prices) <= 1.25:
            audit['price'] += 1
            continue
        if prices[side] >= prices[1-side]:
            audit['favourite'] += 1
            continue
        if start <= now+CUTOFF:
            audit['time'] += 1
            continue
        ledger['fortuna:'+key] = dict(league=name, start=start.isoformat(), players=names, ids=people, side=side, probability=round(max(p, 1-p), 6),
                                      price=prices[side], observed=seen.isoformat(), issued=now.isoformat(), book=BOOK, score=None)
        if fixture:
            ledger['fortuna:'+key]['fixture'] = fixture
        if code not in LEAGUES:
            ledger['fortuna:'+key]['api'] = api
        if shadow:
            ledger['fortuna:'+key]['shadow'] = True
        audit['issued'] += 1
        new += 1
    return new


def settle(ledger, results, now, catalog=LEAGUES, state=None, moviodds=False):
    done, fixtures = 0, {}
    for p in ledger.values():
        if p['score'] is not None or p.get('excluded'):
            continue
        start, code = parse_time(p['start']), next((k for k, v in catalog.items() if v[0] == p['league']), None)
        if code is None or code not in results:
            continue
        if now < start+HOUR/3 or moviodds and not p.get('fixture') and now < start+FIRST:
            continue
        # One result belongs to one pick: the nearest of these two players, and only once.
        meetings = [q for q in ledger.values() if q is not p and q['league'] == p['league'] and set(q['ids']) == set(p['ids'])]
        used = {q.get('result_start') for q in meetings}
        # MoviOdds knows no start: near its result the owner of an API.SH row cannot be told, the pick stays open.
        if any(q.get('moviodds') and abs(parse_time(q['start'])-start) <= 2*HOUR for q in meetings):
            if now > start+LATE:
                p['excluded'] = True
            continue
        found = [(abs(r[0]-start), r) for r in results[code] if abs(r[0]-start) <= HOUR and set(r[1]) == set(p['ids'])
                 and r[0] <= now and r[0].isoformat() not in used and all(abs(r[0]-start) < abs(r[0]-parse_time(q['start'])) for q in meetings)]
        if p.get('fixture'):
            # Never substitute a later meeting, even if the player IDs are the same.
            source = start.date(), code
            if source not in fixtures:
                rows = study_day(state, start.date()) if state is not None else []
                fixtures[source] = day_events(rows, FIXTURE_LABELS[code])
            event = fixtures[source].get(p['fixture'])
            verified = from_list([event[2]], {code: catalog[code]})[code] if event else []
            found = [(delta, r) for delta, r in found if r in verified and r[0] > parse_time(p['issued'])]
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
            for p in (load(path) if path.exists() else {}).values() if not p.get('shadow')]


def board(env, code, opener=None, pause=time.sleep, clock=timestamp, catalog=LEAGUES):
    """One Fortuna board of the reserved slot, repeated once after a busy minute or an outage."""
    opener = opener or build_opener(NoRedirect())
    league = catalog[code][1]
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


def day_events(rows, api):
    """Only unambiguous API event and player IDs. No name fallback or price inference."""
    events = {}
    counts = Counter(str(r[0]) for r in rows if isinstance(r, list) and r)
    for r in rows:
        try:
            key = str(r[0])
            if (not r[0] or counts[key] != 1 or r[4] != api or not isinstance(r[8], list)
                    or not all(type(uid) in (str, int) for uid in r[8])):
                continue
            ids = [str(i or '') for i in r[8]]
            if len(ids) == 2 and all(ids) and ids[0] != ids[1]:
                events[key] = (parse_time(r[1]), ids, r)
        except (IndexError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return events


def study_day(state, day):
    path = state/f'elite/apish/days/{day}.json.gz'
    if not path.exists():
        path = state/f'leagues/open-{day}.json.gz'
    return unpack(path) if path.exists() else []


def resolve_study(state, records, now):
    by_source = {}
    for key, p in records.items():
        if p['score'] is not None or p.get('excluded'):
            continue
        start = parse_time(p['start'])
        if now < start+HOUR:
            continue
        source = start.date(), p['api']
        if source not in by_source:
            by_source[source] = day_events(study_day(state, source[0]), source[1])
        event = by_source[source].get(key)
        if event:
            actual, ids, row = event
            if (actual+HOUR <= now and parse_time(p['issued'])+CUTOFF < actual
                    and abs(actual-start) <= HOUR and set(ids) == set(p['ids'])
                    and row[5] == 'finished' and from_list([row], {'study': ('', '', p['api'])})['study']):
                p.update(score=row[6] if ids == p['ids'] else row[6][::-1], settled=now.isoformat())
                continue
        if now > start+LATE:
            p['excluded'] = True


def forecast_study(records, code, rule, catalog, games, rows, observed, clock):
    api = catalog[code][2]
    # Match the offline ID-only population. Freeze once, before the match.
    form = Form()
    for start, ids, _, sets, points in games:
        if start+HOUR <= observed and all(ids) and ids[0] != ids[1]:
            form.add(start, *ids, sets, points)
    audit = Counter()
    weights = rule['weights'][code]
    version = hashlib.sha256(json.dumps(weights, separators=(',', ':')).encode()).hexdigest()
    pairs = {(parse_time(p['start']), frozenset(p['ids'])) for p in records.values()}
    for key, (start, ids, row) in sorted(day_events(rows, api).items(), key=lambda item: item[1][0]):
        pair = start, frozenset(ids)
        if row[5] != 'notstarted' or start <= observed+CUTOFF or start.date() != observed.date():
            continue
        audit['scheduled'] += 1
        if key in records or pair in pairs or min(form.games[i] for i in ids) < rule['games']:
            continue
        features = list(form.features(start, *ids))
        prob = probability(weights, features)
        issued = clock()
        if start <= issued+CUTOFF or issued < observed:
            continue
        confidence = max(prob, 1-prob)
        # Calibration sample includes below-threshold matches. Never a betting pick.
        records[key] = dict(code=code, api=api, ids=ids, start=start.isoformat(), issued=issued.isoformat(),
                            side=int(prob < .5), probability=round(confidence, 6), score=None,
                            features=features, weights_version=version,
                            qualified=confidence >= rule['probability'])
        pairs.add(pair)
        audit['frozen'] += 1
        audit['qualified'] += int(records[key]['qualified'])
    return audit


def run_studies(state, catalog, studies, observed, problems):
    """Runs after live issuance. No calls, no writes to the priced ledger, no display projection."""
    folder = state/'leagues'
    path = folder/'model-shadow.json'
    if not studies and not path.exists():
        return
    try:
        records = load(path) if path.exists() else {}
        now = timestamp()
        resolve_study(state, records, now)
        report = {}
        for code, rule in studies.items():
            try:
                games = history(state, {code: catalog[code]})[code]
                report[code] = forecast_study(records, code, rule, catalog, games,
                                              study_day(state, observed.date()), observed, timestamp)
            except Exception as error:
                problems.append(f'study {type(error).__name__}')
        if records:
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps(records), encoding='utf8')
            tmp.replace(path)
        if studies:
            day = now.date()
            yesterday = day-dt.timedelta(days=1)
            health = folder/'model-health.json'
            old = load(health) if health.exists() else {}
            if old.get('day') == str(yesterday):
                for code in studies.keys() & old['counts'].keys():
                    if not any(p['code'] == code and p['qualified'] and parse_time(p['issued']).date() == yesterday
                               for p in records.values()):
                        Path('capture/league-zero').touch()
            health.write_text(json.dumps(dict(day=str(day), checked=now.isoformat(), counts=report)))
    except Exception as error:
        problems.append(f'study {type(error).__name__}')


def stale_schedule(code, schedule, events, seen):
    """Compare same-day starts only. Never fetch, infer results or change issuance."""
    if code not in FIXTURE_LABELS:
        return False
    last = None
    for row in schedule:
        try:
            if row[4] != FIXTURE_LABELS[code]:
                continue
            start = parse_time(row[1])
            if start.date() == seen.date() and (last is None or start > last):
                last = start
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            continue
    if last is None or seen - last <= 3 * HOUR:
        return False
    for event in events:
        try:
            start = parse_time(event['startTime'])
            if (event['league'] == LEAGUES[code][1] and event['live'] is False
                    and seen < start and start.date() == seen.date()):
                return True
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    return False


def record_run(folder, now, code, active, audit, problems, identities=()):
    with (folder/'runs.jsonl').open('a', encoding='utf8') as log:
        print(json.dumps(dict(time=now.isoformat(), code=code, mode=active[code]['mode'] if code else 'off',
                              counts=audit, errors=problems, identities=identities)), file=log)
    print(problems or 'ok')
    return int(bool(problems))


def main(env=os.environ, state=Path('state')):
    """0 when everything was read. Results are saved and settled also when one of the two sources fails."""
    Path('capture/spent').write_text('fortuna 0\n')      # board() counts before each request
    folder = state/'leagues'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder/'ledger.json'
    ledger = load(path) if path.exists() else {}
    try:
        model = load(folder/'model.json')
        if not isinstance(model, dict):
            raise ValueError
        catalog, active, problems = registry(model, ledger)
    except (OSError, ValueError, TypeError):
        catalog, active, problems = registry({}, ledger)
        problems.append('unreadable configuration')
    now = timestamp()
    # A model-only entry may consume cached files, never a turn or an API credit.
    studies = {k: v for k, v in active.items() if v.get('model_only')}
    active = {k: v for k, v in active.items() if k not in studies}
    code = turn(now, active)
    audit = Counter()
    pending = any(p['score'] is None and not p.get('excluded') for p in ledger.values())
    known_names = {v[0] for v in catalog.values()}
    if any(p['league'] not in known_names and p['score'] is None
           and not p.get('excluded') for p in ledger.values()):
        problems.append('missing settlement mapping')
    if not active and not pending:
        # Without a live feed there can be no fresh model-only issues.
        run_studies(state, catalog, {}, now, problems)
        if studies:
            problems.append('missing live day feed')
        return record_run(folder, now, code, active, audit, problems)
    relevant = {k: v for k, v in catalog.items() if k in active or any(
        p['league'] == v[0] and p['score'] is None and not p.get('excluded') for p in ledger.values())}
    try:
        problem = refresh(state, env.get('ASH_L', '').strip(), now, catalog=relevant, ledger=ledger)
    except Exception as error:
        problem = f'refresh {type(error).__name__}'
    if problem:
        problems.append(problem)
    results = history(state, relevant)
    identities = []
    audit['settled'] = settle(ledger, results, timestamp(), catalog, state, env.get('TTBT_MOVIODDS') == 'on')
    if code and not problem:
        try:
            rule = active[code]
            if now.hour >= 10 and not any(r[0].date() == now.date() for r in results[code]):
                audit['no_today'] += 1
                if code in LEAGUES:
                    problems.append('no result of the league today')
            else:
                events, seen = board(env, code, catalog=catalog)
                players = Players(results[code])
                elite = Counter()
                if (state/'TTBT.json').exists():
                    daily = load(state/'TTBT.json')['daily150']
                    elite.update(betting_day(parse_time(p['start'])) for p in (daily.get('all') or daily['5'])['items'])
                schedule = study_day(state, now.date()) if code in FIXTURE_LABELS else ()
                issue(ledger, code, events, seen, rate(results[code], players, seen), players, rule,
                      catalog=catalog, audit=audit, elite=elite, identities=identities,
                      schedule=schedule)
                if stale_schedule(code, schedule, events, seen):
                    audit['stale_schedule'] += 1
                    Path('capture/league-stale').touch()
        except Exception as error:
            problems.append(f'board {type(error).__name__}')
    path.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding='utf8')
    run_studies(state, catalog, studies if not problem else {}, now, problems)
    local_day = now.astimezone(TZ).date()
    previous = local_day-dt.timedelta(days=1)
    check = folder/'checked.json'
    if not check.exists() or load(check).get('day') != str(previous):
        # Only check leagues that actually had a slot. One generic alert, no private counts in Actions.
        report = folder/'runs.jsonl'
        totals = Counter()
        if report.exists():
            for line in report.read_text(encoding='utf8').splitlines():
                run = json.loads(line)
                if run['code'] in active and parse_time(run['time']).astimezone(TZ).date() == previous:
                    totals[run['code']] += run['counts'].get('issued', 0)
        empty = [k for k in totals if not totals[k]]
        check.write_text(json.dumps(dict(day=str(previous), zero=empty)))
        if empty:
            Path('capture/league-zero').touch()
    return record_run(folder, now, code, active, audit, problems, identities)


if __name__ == '__main__':
    raise SystemExit(main())
