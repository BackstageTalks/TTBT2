"""Tipsport TT Elite winner prices from Pulse for already frozen forecasts. One request per read."""
import os
import re
from datetime import timedelta
from pathlib import Path
from ttbt import parse_time,plain
from ttbt_keys import board
from ttbt_ledger import load
from ttbt_pulse_daily import timestamp
from ttbt_pulsescore import odd
from ttbt_rich import quotes

BOOK = 'Tipsport'


def on(m):
    return isinstance(m,dict) and m.get('isActive') is True and m.get('suspended') is not True


def validate(r,seen):
    eid = str(r.get('eventId'))
    if (r.get('sport')!='table_tennis' or r.get('league')!='TT Elite Series' or r.get('live') is not False
            or not re.fullmatch(r'[1-9]\d+',eid) or not re.fullmatch(r'/kurzy/zapas/[a-z0-9-]+/'+eid,r['slug'])):
        return
    start,updated = map(parse_time,(r['startTime'],r['updatedAt']))
    if not seen-timedelta(hours=6)<=updated<=seen<start<=seen+timedelta(days=1):
        return
    markets = [m for m in r['markets'] if on(m) and m.get('canonicalMarket')=='MATCH_RESULT'
               and m.get('period')=='FULL_TIME' and m.get('line') is None]
    if len(markets)!=1 or not str(markets[0].get('marketId')).isdecimal():
        return
    values = {}
    for opt in markets[0]['selections']:
        side,price,oid = opt.get('canonicalOutcome'),odd(opt.get('odds')),str(opt.get('selectionId'))
        if not on(opt) or side not in ('HOME','AWAY') or side in values or not price or not oid.isdecimal():
            return
        # The label is a surname, sometimes with an initial: K.Xloveko.
        label = plain(opt['rawName']).casefold().split('.')[-1].strip()
        if not label or not plain(r[side.lower()]).casefold().startswith(label):
            return
        values[side] = (float(price),oid)
    if len(values)!=2 or values['HOME'][1]==values['AWAY'][1]:
        return
    return dict(event_id=eid,betradar_id=eid,market_id=str(markets[0]['marketId']),start=start.isoformat(),
                updated=updated.isoformat(),observed=seen.isoformat(),names=[plain(r['home']),plain(r['away'])],
                source='https://www.tipsport.cz'+r['slug'],odds=[values[k][0] for k in ('HOME','AWAY')],
                selections=[values[k][1] for k in ('HOME','AWAY')])


def collect(elite,temp,env,opener=None,scope=None):
    manifest,path,_ = board(temp,env,'tipsport',opener)
    print(BOOK,manifest['status'],[a.get('http_status') for a in manifest['attempts']])
    if manifest['status']!='complete':
        return False
    quotes(elite,timestamp(),receipt=load(path),validate=validate,book=BOOK,scope=scope)
    return True


if __name__=='__main__':
    from ttbt_issue_guard import daily_price_scope
    elite,temp = Path('state/elite'),Path('capture')
    scope = daily_price_scope(elite,temp,timestamp())
    if not scope:
        with (temp/'spent').open('x') as spent:
            spent.write('tipsport 0\n')
        raise SystemExit(0)
    raise SystemExit(0 if collect(elite,temp,os.environ,scope=scope) else 1)
