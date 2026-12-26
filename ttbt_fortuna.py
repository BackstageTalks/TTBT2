"""Fortuna TT Elite board on every dispatch between the full runs. One request.

Winner prices join the frozen forecasts like those of Niké and Tipsport. Sets, points and
handicaps are archived for ttbt_offer_totals.py, which scores them privately.
"""
import os
from pathlib import Path
from ttbt_keys import board
from ttbt_ledger import normalize,publish
from ttbt_pulse_daily import timestamp
from ttbt_rich import quotes


def collect(elite,temp,env,opener=None):
    manifest,path,_ = board(temp,env,'fortuna',opener)
    print('Fortuna',manifest['status'],[a.get('http_status') for a in manifest['attempts']])
    if manifest['status']!='complete':
        return False
    now = timestamp()
    _,fixtures,audit = normalize([path],'elite',now)
    print(audit['counts'])
    # Prices first: a problem of the market archive must not cost a pick.
    quotes(elite,timestamp(),fixtures=fixtures)
    # other_issued=5 uses up the old five-a-day ledger: picks come only from ttbt_top5.py.
    publish(elite,[path],now,(),'elite',5,board_only=True)
    return True


if __name__=='__main__':
    Path('capture').mkdir(exist_ok=True)
    raise SystemExit(0 if collect(Path('state/elite'),Path('capture'),os.environ) else 1)
