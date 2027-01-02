"""Offline-only TT source allocation and queue policy; no provider or state writes."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import argparse
import json
import os

ALIASES = ('RAPIDAPI_KEY', 'RAPIDAPI_KEY_B', 'RAPIDAPI_KEY_BT', 'RAPIDAPI_KEY_D',
           'RAPIDAPI_KEY_HBTBT', 'RAPIDAPI_KEY_K', 'RAPIDAPI_KEY_L', 'RAPIDAPI_KEY_M',
           'RAPIDAPI_KEY_TTTBT')
# Fixed proposal, not emergency failover. Activate only after owner approves allocation.
LIVE = dict(zip(('elite', 'czech', 'ukraine'), ALIASES[:3]))
HISTORY = ALIASES[3:]
CATEGORIES = {'elite': 1340, 'czech': 1369, 'ttcup': 1369, 'setka': 1713}
CATEGORY_ROLE = {'elite': 'elite', 'czech': 'czech', 'ttcup': 'czech', 'setka': 'ukraine'}
MOV_INTERVAL = timedelta(minutes=30)
APISH_DELAY = timedelta(minutes=75)
MIN_MOV_AGE = timedelta(minutes=15)
LATE = timedelta(days=3)
PRINCIPAL_LIMIT = 50

def utc(value):
    if not isinstance(value, str):
        raise ValueError('timestamp must be UTC ISO string')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.utcoffset() != timedelta(0):
        raise ValueError('timestamp must have UTC offset')
    return stamp

@dataclass(frozen=True)
class Proof:
    alias: str
    account: str
    provider: str
    remaining: int
    reset: datetime
    observed: datetime
    independent_free_hard50: bool
    no_other_billed_quota: bool

def role_allowed(provider, purpose, alias, league=None):
    if provider == 'matchstat':
        return purpose in ('history', 'detail') and alias in ALIASES
    if provider != 'recodex':
        return False
    if purpose == 'history':
        return alias in HISTORY
    return purpose == 'live' and LIVE.get(CATEGORY_ROLE.get(league)) == alias and alias in LIVE.values()

def capacity(proofs, claims, now, provider, purpose, alias, league=None):
    """Pure conservative lower bound. Claims must come from persisted shared account ledger.
    Proof and claim trust are integration prerequisites, not established by this function.
    No unverified account, cross-role borrowing, or UTC-midnight quota renewal.
    """
    if not role_allowed(provider, purpose, alias, league):
        return 0
    eligible = [p for p in proofs if p.provider == provider and p.alias == alias]
    if len(eligible) != 1:
        return 0
    p = eligible[0]
    if (not p.account or not p.independent_free_hard50 or not p.no_other_billed_quota
        or type(p.remaining) is not int or not 0 <= p.remaining <= PRINCIPAL_LIMIT
        or not timedelta(0) <= now-p.observed <= timedelta(minutes=3) or now >= p.reset):
        return 0
    # Another alias on the same account is not an independent entitlement.
    if any(x.provider == provider and x.account == p.account and x.alias != alias for x in proofs):
        return 0
    used = after = 0
    for claim in claims:
        if claim['provider'] != provider or claim['account'] != p.account:
            continue
        if claim['state'] not in ('complete', 'failed'):
            return 0
        if claim['alias'] != alias:
            return 0
        if claim['reset'] == p.reset:
            used += 1
            if claim['reserved'] >= p.observed:
                after += 1
        elif claim['reset'] > now:
            return 0
    return max(0, min(PRINCIPAL_LIMIT-used, p.remaining-after))

def _plan(picks, receipts, now, include_targets=False):
    """Return candidate requests for the next orchestration cycle, never execute.
    Input must be a complete authenticated snapshot of issued unresolved picks AND receipts.
    Receipts are per event, including unresolved/failed outcomes; a category receipt can
    be expanded only by an adapter proving its exact event coverage (never guessed).
    """
    if now.utcoffset() != timedelta(0):
        raise ValueError('UTC now required')
    waiting = {}
    seen = set()
    for p in picks:
        k = p['id']
        if not isinstance(k, str) or not k or k in seen:
            raise ValueError('duplicate or invalid pick identity')
        seen.add(k)
        if p['league'] not in CATEGORIES:
            raise ValueError('unknown league')
        start = utc(p['start'])
        if p.get('score') is None and not p.get('excluded') and MIN_MOV_AGE <= now-start <= LATE:
            waiting[k] = (p['league'], start)
    # Strict receipt contract. Missing/partial/unverified means no escalation.
    grouped = {}
    for r in receipts:
        stamp = utc(r['observed'])
        if stamp > now or r['source'] not in ('mov', 'apish', 'recodex', 'control'):
            raise ValueError('invalid receipt')
        if r['status'] not in ('final', 'unresolved', 'failed', 'pending', 'conflict'):
            raise ValueError('invalid receipt status')
        if r['id'] not in waiting:
            continue
        if r['league'] != waiting[r['id']][0]:
            raise ValueError('receipt league mismatch')
        grouped.setdefault(r['id'], []).append((stamp, r['source'], r['status']))
    # MOV reads one UTC day per request; near midnight may require two UTC dates.
    # This is deliberately a plan, not a claim that the feed includes exact start times.
    requests = {}
    held = 0
    def add(source, day, category, alias, k):
        requests.setdefault((source, day, category, alias), set()).add(k)
    for k, (league, start) in waiting.items():
        rows = grouped.get(k, [])
        if any(s in ('final', 'conflict', 'pending') for _, _, s in rows):
            held += 1
            continue
        mov = sorted((t, s) for t, src, s in rows if src == 'mov' and t >= start)
        ash = sorted((t, s) for t, src, s in rows if src == 'apish' and t >= start+APISH_DELAY)
        rec = sorted((t, s) for t, src, s in rows if src == 'recodex' and t >= start)
        if rec: # no automatic reattempt/fallback; independent official control only
            add('control', start.date().isoformat(), None, None, k)
            continue
        if ash:
            # Only unresolved after both authenticated attempts. Failed auth/transport => hold.
            if mov and mov[-1][1] == ash[-1][1] == 'unresolved' and any(
                    s == 'unresolved' and t <= ash[-1][0] for t,s in mov):
                add('recodex', start.date().isoformat(), CATEGORIES[league], LIVE[CATEGORY_ROLE[league]], k)
            else:
                held += 1
            continue
        if mov and mov[-1][1] == 'failed':
            held += 1
            continue
        if mov and mov[-1][1] == 'unresolved' and now-start >= APISH_DELAY:
            add('apish', start.date().isoformat(), None, None, k)
        elif not mov or now-mov[-1][0] >= MOV_INTERVAL:
            days = {min(start+timedelta(minutes=m), now).date().isoformat() for m in (8,50)}
            for day in days:
                add('mov', day, None, None, k)
    return {'waiting': len(waiting), 'held': held, 'actions': [
        dict(source=s, day=d, category=c, alias=a, events=len(ids), **({'targets': sorted(ids)} if include_targets else {}))
        for (s,d,c,a), ids in sorted(requests.items(), key=lambda item: str(item[0]))
    ]}

def plan(picks, receipts, now):
    return _plan(picks, receipts, now)

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--snapshot', required=True)
    p.add_argument('--now', required=True)
    args = p.parse_args(argv)
    if os.environ.get('TTBT_SOURCE_PLAN_ENABLED') != 'on':
        print(json.dumps({'status': 'disabled', 'provider_calls': 0}))
        return 0
    with open(args.snapshot, encoding='utf8') as stream:
        snapshot = json.load(stream)
    print(json.dumps(dict(plan(snapshot['picks'], snapshot['receipts'], utc(args.now)), provider_calls=0)))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
