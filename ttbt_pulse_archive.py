"""One private job with all table tennis PulseScore holds: finished matches of 30 days and today's prices, all leagues.

Rows stay raw in pulse-archive of ttbt-state. Nothing here feeds a forecast, a pick or BlinQ, and nothing is linked
to official players. The log shows counts and field names only.
"""
import datetime as dt
import gzip
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

KEY = 'PULSE_PRO'
SLOVAK = ('nike-sk','tipsport','fortuna-sk')    # the offer reads them too
BOOKS = dict.fromkeys(SLOVAK+('onexbet','betclic','betathome','tipwin-de','mozzart','ps3838','betfair-sb'))
BOOKS = {book:book for book in BOOKS}|{'bet365':'v3/bet365'}
FEEDS = dict(results='results?sport=table-tennis&',events='table-tennis/events?')
FAST,SLOW = 1.5,61       # seconds between calls to one bookmaker; the first HTTP 429 means the slow plan
LIMIT = 60_000           # calls a month of this job, of about 500,000 the owner reports
MINUTES = 100            # the rest of the job time is for saving


def fetch(book,feed,page,key):
    request = Request(f'https://api.pulsescore.net/api/{BOOKS[book]}/{FEEDS[feed]}limit=30&page={page}',
                      headers={'X-Secret':key,'Accept-Encoding':'gzip','User-Agent':'TTBT/1.0','Accept':'application/json'})
    with urlopen(request,timeout=40) as reply:
        raw = reply.read()
    return json.loads(gzip.decompress(raw) if raw[:2]==b'\x1f\x8b' else raw)


def fields(row,prefix='',depth=0):
    out = set()
    for name,value in row.items():
        if name=='markets' or not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,39}',name) or value in (None,'',[],{}):
            continue
        out.add(prefix+name)
        if isinstance(value,dict) and depth<3:
            out |= fields(value,prefix+name+'.',depth+1)
    return out


def summary(rows):
    leagues = Counter(str(r.get('league')) for r in rows)
    starts = sorted(str(r.get('startTime') or r.get('createdAt') or '')[:10] for r in rows)
    return dict(rows=len(rows),first=next((s for s in starts if s),None),last=starts[-1] if starts else None,
                leagues=dict(leagues.most_common(12)),
                fields=dict(Counter(f for r in rows for f in fields(r)).most_common(45)))


def run(root,key,books,now,get=fetch,pause=time.sleep,tick=time.monotonic,minutes=MINUTES):
    if not key or not books or set(books)-set(BOOKS):
        raise ValueError('key and known bookmakers needed')
    root.mkdir(parents=True,exist_ok=True)
    path = root/'state.json'
    state = json.loads(path.read_text()) if path.exists() else dict(used={},books={})
    month,began,lock = now.strftime('%Y-%m'),tick(),threading.Lock()

    def save():
        path.write_text(json.dumps(state,sort_keys=True))

    def charge():
        with lock:
            if state['used'].get(month,0)>=LIMIT:
                return False
            state['used'][month] = state['used'].get(month,0)+1
            return True

    def read(book):
        gap,last,report = FAST,None,{}
        for feed in FEEDS:
            progress = state['books'].get(book+' '+feed) or dict(page=1,done=False)
            if feed=='results' and progress['done']:
                continue
            page,rows,seen,status,total = progress['page'] if feed=='results' else 1,[],set(),'ok',None
            tries = 0
            while True:
                if tick()-began>minutes*60:
                    status = 'time'
                    break
                if last is not None and (wait:=gap-(tick()-last))>0:
                    pause(wait)
                if not charge():
                    status = 'monthly limit'
                    break
                last = tick()
                try:
                    body = get(book,feed,page,key)
                    found = body[feed]
                    if not isinstance(found,list):
                        raise ValueError
                except Exception as error:
                    code = getattr(error,'code',None) if isinstance(error,HTTPError) else None
                    tries += 1
                    if code==429:
                        gap = SLOW
                    if tries<3 and (code is None or code==429 or code>=500):
                        continue
                    status = f'HTTP {code}' if code else type(error).__name__
                    break
                tries,total = 0,body.get('total',total)
                for row in found:
                    if row.get('eventId') not in seen:
                        seen.add(row.get('eventId'))
                        rows.append({k:v for k,v in row.items() if k!='markets' or feed=='events'})
                page += 1
                if not found or not body.get('hasNextPage'):
                    progress['done'] = True
                    break
                if gap==SLOW and book in SLOVAK:
                    status = 'left to the offer'
                    break
            if rows:
                name = root/feed/f'{now:%Y-%m-%d-%H%M%S}-{book}.json.gz'
                name.parent.mkdir(exist_ok=True)
                name.write_bytes(gzip.compress(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode(),mtime=0))
            with lock:
                if feed=='results':
                    # New finals push older ones back, so the next run repeats a few pages instead of skipping any.
                    state['books'][book+' '+feed] = dict(page=page if progress['done'] else max(1,page-2),done=progress['done'])
                save()
            report[feed] = dict(status=status,total=total,pages=page-1,seconds=gap,**summary(rows))
        return book,report

    with ThreadPoolExecutor(len(books)) as pool:
        reports = dict(pool.map(read,books))
    save()
    return dict(used=state['used'].get(month,0),books=reports)


if __name__=='__main__':
    wanted = [b for b in sys.argv[1].split(',') if b] if len(sys.argv)>1 and sys.argv[1] else list(BOOKS)
    print(json.dumps(run(Path('state/pulse-archive'),os.environ.get(KEY,'').strip(),wanted,dt.datetime.now(dt.timezone.utc)),
                     ensure_ascii=False,indent=1))
