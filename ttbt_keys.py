"""One paid Pulse key, PULSE_PRO, for every bookmaker: 30,000 requests a month shared with BlinQ tennis.

The plan allows one request a minute per bookmaker. A busy minute (HTTP 429, the tennis collector may
have just asked the same bookmaker) or an outage gets one more try after a full minute. A refused key does not.
"""
import os
import time
from pathlib import Path
from ttbt_pulse_daily import TZ,capture,timestamp

FOLDER = dict(nike='elite-nike-sk-',tipsport='elite-tipsport-',fortuna='elite-fortuna-sk-')
KEY = 'PULSE_PRO'
GAP = 61
TURNS = ('nike','tipsport')    # unchanged automatic even and odd hours in Bratislava
BOOKMAKERS = (*TURNS,'fortuna')    # Fortuna is an explicit choice, not an extra request


def turn(now):
    """The one bookmaker of this dispatch. Fortuna lists matches only minutes before they start."""
    return TURNS[now.astimezone(TZ).hour%2]


def chosen(name,now):
    """The bookmaker named by the cron, otherwise the turn of the hour."""
    if name in ('','auto'):
        return turn(now)
    if name not in BOOKMAKERS:
        raise ValueError('unknown bookmaker')
    return name


def repeatable(manifest):
    last = (manifest['attempts'] or [{}])[-1].get('http_status')
    return (manifest['status']=='stopped_transport_or_storage'
            or manifest['status']=='stopped_http' and last is not None and (last==429 or last>=500))


def board(temp,env,book,opener=None,pause=time.sleep):
    """The TT Elite board of one bookmaker. Returns the manifest, its receipt path and the requests spent."""
    if book not in BOOKMAKERS:
        raise ValueError('unknown bookmaker')
    def read(folder):
        manifest = capture(folder,{KEY:env.get(KEY)},opener=opener,pages=0,league='TT Elite Series',nike=book=='nike',tipsport=book=='tipsport')
        return manifest,folder/(FOLDER[book]+manifest['local_day'])/'board.json'
    manifest,path = read(Path(temp))
    spent = len(manifest['attempts'])
    if manifest['status']!='complete' and repeatable(manifest):
        print(book,manifest['status'],'one more try in a minute')
        pause(GAP)
        again = Path(temp)/'again'
        again.mkdir(exist_ok=True)
        manifest,path = read(again)
        spent += len(manifest['attempts'])
    # One line per bookmaker for `ttbt_budget.py --record`; a crash before this keeps the full reservation.
    with (Path(temp)/'spent').open('a') as log:
        log.write(f'{book} {spent}\n')
    return manifest,path,spent


if __name__=='__main__':
    print(chosen(os.environ.get('READ_BOOK',''),timestamp()))    # decided once per run, before the reservation
