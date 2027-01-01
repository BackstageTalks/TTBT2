"""Results of open league picks from moviodds.com, the first source; API.SH decides only what is still open later.

One request reads one UTC day of all leagues; without an open pick that should be over there is no request.
The feed has no start time, so a match is accepted only by league, both players, valid sets and the time it was
last seen live, and only when exactly one match fits. Everything else stays open for API.SH. Results only, no prices.
Off unless TTBT_MOVIODDS is `on`; then ttbt_leagues.settle also waits for this source first.
"""
import datetime as dt
import json
import os
from pathlib import Path

from moviodds_probe import probe
from ttbt import parse_time
from ttbt_leagues import LATE, load, same, timestamp, tokens

OVER = dt.timedelta(minutes=15)                                    # nothing ends sooner, so no request before
WINDOW = dt.timedelta(minutes=8), dt.timedelta(minutes=50)         # start to last seen live
LIMIT = 4500                                                       # requests a month of the plan's 5,000


def sets(row):
    """Final sets of a finished best-of-five from its points, None when anything is off."""
    try:
        points = [tuple(int(v) for v in p['score'].split('-')) for p in row['periods']]
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    if row.get('status') != 'finished' or not 3 <= len(points) <= 5 or any(len(p) != 2 for p in points):
        return None
    for a, b in points:
        if max(a, b) < 11 or abs(a-b) < 2 or max(a, b) > 11 and abs(a-b) != 2:
            return None
    score = [sum(a > b for a, b in points), sum(a < b for a, b in points)]
    # The last set decides: nobody plays on after the third won set.
    last = points[-1][0] > points[-1][1]
    return score if max(score) == 3 and score[0 if last else 1] == 3 else None


def open_picks(ledger, now):
    # A pick bound to one API.SH event (ambiguous name) needs that event; a name alone proves nothing there.
    return [p for p in ledger.values() if p['score'] is None and not p.get('excluded') and not p.get('fixture')
            and OVER <= now-parse_time(p['start']) <= LATE]


def dates(pick, now):
    """UTC days in which this match may have ended so far."""
    return {min(parse_time(pick['start'])+d, now).date().isoformat() for d in WINDOW}


def crowded(ledger, pick):
    """Another pick of the same two players within the hour: whose match it was cannot be told by names and time."""
    return any(p is not pick and p['league'] == pick['league'] and set(p['ids']) == set(pick['ids'])
               and abs(parse_time(p['start'])-parse_time(pick['start'])) <= WINDOW[1] for p in ledger.values())


def match(pick, found, now):
    start, names, fits = parse_time(pick['start']), [tokens(n) for n in pick['players']], []
    for row in found:
        try:
            if row['league'] != pick['league'] or not WINDOW[0] <= parse_time(row['finished_at'])-start <= WINDOW[1]:
                continue
            pair = [tokens(row['home']), tokens(row['away'])]
            if parse_time(row['finished_at']) > now:
                continue
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        ways = [way for way in ((0, 1), (1, 0)) if all(same(names[i], pair[j]) for i, j in enumerate(way))]
        if ways:
            fits.append((row, ways))
    if len(fits) != 1 or len(fits[0][1]) != 1:
        return None
    # Two people of the league behind one short name: the short name proves nothing.
    people = {tokens(r[side]) for r in found if r.get('league') == pick['league'] for side in ('home', 'away')
              if isinstance(r.get(side), str)}
    if any(len({frozenset(full) for full in people if same(name, full)}) != 1 for name in names):
        return None
    row, ((first, second),) = fits[0]
    score = sets(row)
    return score and ([score[first], score[second]], str(row['fixture_id']), row['finished_at'])


def settle(ledger, found, now, read=None):
    """`read`: the days fetched completely; a pick that needs another day waits."""
    done, used = 0, {p.get('moviodds') for p in ledger.values()}-{None}
    results = [(p, match(p, found, now)) for p in open_picks(ledger, now)
               if not crowded(ledger, p) and (read is None or dates(p, now) <= set(read))]
    ids = [r[1] for _, r in results if r]
    for pick, result in results:
        # One match belongs to one pick.
        if result and ids.count(result[1]) == 1 and result[1] not in used:
            # The feed knows no start, so `result_start` is not written; the last time seen live is kept instead.
            pick.update(score=result[0], settled=now.isoformat(), moviodds=result[1], last_live=result[2])
            done += 1
    return done


def elite_open(state, now):
    """Use the same issued picks and accepted result overlay as the Elite board."""
    from ttbt_settle_display import NAME, pending, independent_pending
    import ttbt_api_results as api
    elite = state / "elite"
    if not (elite / "official.json").exists():
        return {}
    cards = api.overlay(load(elite / "official.json"), api.load(elite), now)
    daily, winners = elite / NAME / "daily150.json", elite / NAME / "winners.json"
    batches = load(daily) if daily.exists() else []
    if winners.exists():
        batches.append(dict(picks=load(winners)))
    issued = [dict(picks={uid:p for uid,p in b["picks"].items()
                          if not p.get("excluded") and p.get("score") is None})
              for b in batches]
    targets = pending(issued, cards, now)
    targets.update(independent_pending(elite, cards, now))
    return {uid:dict(league="TT Elite Series", start=c[1], players=c[2:4], ids=c[8:10], score=None)
            for uid in targets for c in [cards[uid]]
            if c[0]==uid and c[6]=="TT Elite Series" and c[8]!=c[9] and all(c[8:10])}


def main(state=Path('state'), key=None, read=probe, clock=timestamp):
    folder = state/'leagues'
    path, usage = folder/'ledger.json', folder/'moviodds.json'
    enabled = os.environ.get("TTBT_SOURCE_RUNNER_ENABLED")=="on"
    if not path.exists() and not enabled:
        return 0
    ledger, now = load(path) if path.exists() else {}, clock()
    # The supplement must not spend any additional MOV day on Elite,
    # whose official/TTD settlement remains independent.
    waiting = open_picks(ledger, now)
    # A match just before midnight UTC may end on the next day. Two newest days are enough for one run.
    days = sorted({day for p in waiting for day in dates(p, now)}, reverse=True)[:2]
    if not days:
        return 0
    folder.mkdir(exist_ok=True)
    month = now.strftime('%Y-%m')
    old = load(usage) if usage.exists() else {}
    calls = old['calls'] if old.get('month') == month else 0
    found, failed = [], False

    def count(**more):
        usage.write_text(json.dumps(dict(month=month, calls=calls, checked=now.isoformat(), waiting=len(waiting), **more)), encoding='utf8')
    for day in days:
        if calls >= LIMIT:
            failed = True
            break
        calls += 1
        count(settled=0, failed=True)       # counted before the request, also when this process is stopped
        report = read(day, key)
        if report['state'] != 'complete':
            failed = True
            break
        found += report['results']
    # An unread day could hold a second match of the two players, so nothing is settled from a part.
    done = 0 if failed else settle(ledger, found, now, days)
    if done:
        path.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding='utf8')
    count(settled=done, failed=failed)
    if not failed and enabled:
        covered={k:{field:p[field] for field in ("league","start","ids")}
                 for k,p in ledger.items() if p["score"] is None and p in waiting and dates(p,now)<=set(days)}
        from ttbt_source_bindings import LABELS,record_mov,issuance_proof
        pinned={}
        for uid,p in covered.items():
            if p["league"] not in LABELS:continue
            try:pinned[uid]=dict(p,issuance_sha256=issuance_proof(ledger[uid]))
            except (KeyError,ValueError,TypeError):continue
        covered=pinned
        marker=Path(os.environ["RUNNER_TEMP"])/"mov-covered.json"
        completed=clock()
        snapshot=dict(schema=2,run=os.environ["GITHUB_RUN_ID"],
            league=covered,elite={},days=sorted(days),started=now.isoformat(),
            at=completed.isoformat())
        # Preserve the exact completed MOV read, durably in the same ordinary
        # private-state commit as the result and count. No later timestamp
        # may stand in for it. If this fails, the supplement stays closed.
        try:
            if covered and record_mov(state,snapshot):
                marker.write_text(json.dumps(snapshot),encoding="utf8")
        except (OSError,ValueError,TypeError):
            print("::warning::TT MOV observation unavailable")
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main(key=os.environ.get('MOV')) if os.environ.get('TTBT_MOVIODDS') == 'on' else 0)
