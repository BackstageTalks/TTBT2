"""One separately reserved Fortuna read for imminent, frozen LOCKS only."""
import os
import sys
from datetime import timedelta
from pathlib import Path
from ttbt import parse_time
from ttbt_budget import RUN, ahead_of_pace, spent
from ttbt_elite_live import load_quarantine
from ttbt_fortuna import collect
from ttbt_pulse_daily import TZ, timestamp
from ttbt_rich import NAME, fresh_frozen_forecasts, load, save
from ttbt_winners import books, matching_forecast, receipt


def targets(root, now):
    folder = root/NAME
    if not (folder/'winners.json').exists():
        return set()
    picks = load(folder/'winners.json')
    forecasts = load(folder/'forecasts.json')
    cards = load(root/'official.json')
    blocked = load_quarantine(root)
    fresh = fresh_frozen_forecasts(cards, forecasts, now, book='fortuna')
    return {i for i in fresh & picks.keys()
            if i.split(':')[1] not in blocked and matching_forecast(picks[i], forecasts[i])
            and 'receipt' not in picks[i] and parse_time(picks[i]['frozen']) <= now
            and parse_time(picks[i]['start']) <= now + timedelta(minutes=25)
            and not any(b['book'] == 'Fortuna SK' for b in picks[i]['books'])}


def slot_at(now):
    local = now.astimezone(TZ)
    return f'{local:%Y-%m-%d}-locks-{local:%H}{local.minute//15*15:02d}'


def attach(root, scope, now):
    folder = root/NAME
    picks = load(folder/'winners.json')
    forecasts = load(folder/'forecasts.json')
    missing = set(scope)
    for i in scope:
        p, f = picks[i], forecasts[i]
        if matching_forecast(p, f) and 'receipt' not in p:
            qs = [q for q in f['quotes'] if q['bookmaker']=='Fortuna SK'
                  and parse_time(p['frozen']) <= parse_time(q['observed'])]
            books(p, qs, now)
            if receipt(p, qs, now):
                missing.remove(i)
    save(folder/'winners.json', picks)
    return missing


def main():
    state, temp = Path('state'), Path('capture/backup')
    root, claims = state/'elite', state/'claims'
    now = timestamp()
    scope = targets(root, now)
    if sys.argv[1] == 'plan':
        slot = slot_at(now)
        if scope and not (claims/slot).exists():
            if ahead_of_pace(spent(claims, slot[:7], 'fortuna') + RUN, slot):
                print('limited')
            else:
                print(slot)
        return
    slot = os.environ['BACKUP_SLOT']
    if (sys.argv[1] != 'read' or slot != slot_at(now)
            or (claims/slot).read_text().strip() != os.environ['GITHUB_RUN_ID']
            or load(claims/(slot+'.calls')) != dict(book='fortuna', calls=RUN, slot=slot)):
        raise ValueError('invalid reservation')
    temp.mkdir()
    if not scope:
        (temp/'spent').write_text('fortuna 0\n')
        return
    if not collect(root, temp, os.environ, scope=scope, locks_only=True):
        raise ValueError('backup unavailable')
    if attach(root, scope, timestamp()):
        (temp/'missing').touch()


if __name__ == '__main__':
    main()
