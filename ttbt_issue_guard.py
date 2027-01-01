"""Private current-run issuance proof; no provider requests or changes to pick rules."""
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from ttbt_pulse_daily import timestamp,write_once
from ttbt_ledger import load,parse_time
from ttbt_rich import NAME,fresh_frozen_forecasts,price_lead

MARKER = 'issue-ready.json'


def fingerprint(quote):
    return hashlib.sha256(json.dumps(quote,sort_keys=True,separators=(',',':'),
                                     ensure_ascii=False,allow_nan=False).encode('utf-8')).hexdigest()


def prepare(root,temp,now,refresh_started,scope=None,locks=None,book=None,*,cached_schedule=False):
    """Call after the official refresh and before asking for prices.

    `locks` names the fixtures confirmed by this run when others rest on an earlier, still current row.
    Those may get a price, whose bookmaker confirms players and kickoff, but no new LOCKS pick.
    """
    if type(cached_schedule) is not bool:raise ValueError('invalid cached schedule mode')
    if (scope is None)!=(locks is None) or scope is not None and not set(locks)<=set(scope):
        raise ValueError('incomplete issuance scope')
    if refresh_started>now:
        raise ValueError('official refresh is in the future')
    forecasts,cards = load(root/NAME/'forecasts.json'),load(root/'official.json')
    fresh = fresh_frozen_forecasts(cards,forecasts,now,observed_since=refresh_started,book=book)
    if scope is not None:
        fresh.intersection_update(scope)
    if fresh:
        # Fortuna's shorter price horizon must not create new odds-independent LOCKS.
        lock_fresh = set() if cached_schedule else fresh_frozen_forecasts(cards,forecasts,now,observed_since=refresh_started) & fresh
        prior = {i:sorted({fingerprint(q) for q in forecasts[i]['quotes']}) for i in sorted(fresh)}
        proof = dict(began=now.isoformat(),refresh_started=refresh_started.isoformat(),prior=prior,
                     locks=sorted(lock_fresh if locks is None else lock_fresh & set(locks)))
        if book is not None:
            proof['book'] = book
        write_once(temp/MARKER,proof)
    return fresh


def daily_price_scope(root,temp,now):
    """Recheck the daily proof before each price projection after a partial refresh.

    This is also the normal full-run scope. No omitted or stale official rows
    are granted a quote which would later qualify for a receipt replay.
    """
    proof = load(temp/MARKER)
    began,refresh_started = map(parse_time,(proof['began'],proof['refresh_started']))
    if not proof['prior'] or not refresh_started<=began<=now or now-began>timedelta(minutes=12):
        raise ValueError('missing or expired issuance proof')
    forecasts,cards = load(root/NAME/'forecasts.json'),load(root/'official.json')
    return fresh_frozen_forecasts(cards,forecasts,now,observed_since=refresh_started) & set(proof['prior'])


def issue(root,temp,now,price_failed=False):
    """New TOP needs new successful quotes. LOCKS only need current official fixtures."""
    if not (temp/MARKER).exists():
        return dict(official=0,priced=0)
    proof = load(temp/MARKER)
    began,refresh_started = map(parse_time,(proof['began'],proof['refresh_started']))
    if not refresh_started<=began<=now or now-began>timedelta(minutes=12):
        raise ValueError('expired or invalid issuance proof')
    forecasts,cards = load(root/NAME/'forecasts.json'),load(root/'official.json')
    book = proof.get('book')
    fresh = fresh_frozen_forecasts(cards,forecasts,now,observed_since=refresh_started,book=book)
    fresh.intersection_update(proof['prior'])
    lock_fresh = fresh_frozen_forecasts(cards,forecasts,now,observed_since=refresh_started) & fresh
    quotes = {}
    if not price_failed:
        for i in sorted(fresh):
            baseline = set(proof['prior'][i])
            actual = [q for q in forecasts[i]['quotes']
                      if began<=parse_time(q['observed'])<=now and fingerprint(q) not in baseline
                      and parse_time(forecasts[i]['start'])>now+price_lead(
                          'fortuna' if book=='fortuna' and q.get('bookmaker')=='Fortuna SK' else None)]
            if actual:
                quotes[i] = actual
    if quotes:
        from ttbt_top5 import update
        options = dict(fortuna_short=True) if book=='fortuna' else {}
        update(root,now,eligible_quotes=quotes,**options)
    if lock_fresh:
        from ttbt_winners import update
        try:
            update(root,now,eligible_ids=lock_fresh & set(proof['locks']))    # receipts of issued picks go on either way
        except Exception as exc:
            # Keep the existing odds-independent LOCKS failure isolation.
            print('::warning::Winner predictions unavailable',type(exc).__name__)
    return dict(official=len(fresh),priced=len(quotes))


if __name__=='__main__':
    temp = Path('capture')
    result = issue(Path('state/elite'),temp,timestamp(),
                   price_failed=Path('board-failed').exists() or (temp/'unhealthy').exists())
    print('Current-run issuance scope',result)
