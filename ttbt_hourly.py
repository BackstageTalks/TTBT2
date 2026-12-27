"""One board, Niké or Tipsport by turns, per external cron dispatch for frozen TT Elite forecasts. One Pulse request."""
import os
import re
from pathlib import Path
import ttbt_tipsport
from ttbt_keys import TURNS,board
from ttbt_pulse_daily import timestamp,TZ
from ttbt_rich import NAME,quotes,load
from ttbt_issue_guard import prepare
from ttbt_settle_display import collect,upcoming


if __name__=='__main__':
    now = timestamp().astimezone(TZ)
    slot,book = os.environ['SLOT'],os.environ['BOOK']
    if book not in TURNS:
        raise ValueError('unknown bookmaker')
    claim = Path('state/claims')/slot
    if not re.fullmatch(re.escape(str(now.date()))+r'-h\d{4}',slot) or claim.read_text().strip()!=os.environ['GITHUB_RUN_ID']:
        raise ValueError('missing or expired reservation')
    elite = Path('state/elite')
    # Refresh first: a stale schedule would waste the request.
    winners = elite/NAME/'winners.json'
    targets = upcoming(load(elite/NAME/'forecasts.json'),load(elite/'official.json'),timestamp(),
                       winners=load(winners) if winners.exists() else ())
    print('Qualifying forecasts ahead',len(targets),'tournaments',len({t for t,_ in targets.values()}))
    if not targets:
        with Path('capture/spent').open('x') as spent:
            spent.write(f'{book} 0\n')
        raise SystemExit(0)
    refresh_start = timestamp()
    collect(elite,targets)
    fresh = prepare(elite,Path('capture'),timestamp(),refresh_start)
    if not set(targets) & fresh:
        with Path('capture/spent').open('x') as spent:
            spent.write(f'{book} 0\n')
        raise SystemExit(0)
    if book=='tipsport':
        if not ttbt_tipsport.collect(elite,Path('capture'),os.environ):
            raise ValueError('board unavailable')
        raise SystemExit(0)
    manifest,path,_ = board(Path('capture'),os.environ,'nike')
    print(manifest['status'],[a.get('http_status') for a in manifest['attempts']])
    if manifest['status']!='complete':
        raise ValueError('board unavailable')
    quotes(elite,timestamp(),receipt=load(path))
