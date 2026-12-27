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
from urllib.request import Request, build_opener

KEY = 'PULSE_PRO'
SLOVAK = ('nike-sk','tipsport','fortuna-sk')    # the offer reads them too
BOOKS = dict.fromkeys(SLOVAK+('onexbet','betclic','betathome','tipwin-de','mozzart','ps3838','betfair-sb'))
BOOKS = {book:book for book in BOOKS}|{'bet365':'v3/bet365'}
FEEDS = dict(results='results?sport=table-tennis&',events='table-tennis/events?')
FAST,SLOW = 1.5,61       # live reserved jobs stop on the first failure; SLOW is legacy test behaviour
LIMIT = 60_000           # historical archive-local monthly safety cap, not provider proof
MINUTES = 100            # the rest of the job time is for saving


def fetch(book,feed,page,key):
    request = Request(f'https://api.pulsescore.net/api/{BOOKS[book]}/{FEEDS[feed]}limit=30&page={page}',
                      headers={'X-Secret':key,'Accept-Encoding':'gzip','User-Agent':'TTBT/1.0','Accept':'application/json'})
    from ttbt_pulse_recent import NoRedirect, validate_rate, MAX_BODY
    with build_opener(NoRedirect).open(request,timeout=40) as reply:
        validate_rate({k.lower(): v for k,v in reply.headers.items()})
        raw = reply.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise ValueError("large response")
    if raw[:2]==b'\x1f\x8b':
        from io import BytesIO
        with gzip.GzipFile(fileobj=BytesIO(raw)) as z:
            raw = z.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise ValueError("large response")
    return json.loads(raw)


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


def run(root,key,books,now,get=fetch,pause=time.sleep,tick=time.monotonic,minutes=MINUTES,reserved_cap=None,wall=lambda:dt.datetime.now(dt.timezone.utc)):
    if not key or not books or set(books)-set(BOOKS):
        raise ValueError('key and known bookmakers needed')
    root.mkdir(parents=True,exist_ok=True)
    path = root/'state.json'
    state = json.loads(path.read_text()) if path.exists() else dict(used={},books={})
    month,began,lock = now.strftime('%Y-%m'),tick(),threading.Lock()
    charged, aborted = 0, False
    if reserved_cap is not None:
        from ttbt_pulse_recent import MAX_CALLS, whole
        reserved_cap = whole(reserved_cap, 1, MAX_CALLS)

    def save():
        path.write_text(json.dumps(state,sort_keys=True))

    def charge():
        nonlocal charged, aborted
        with lock:
            if reserved_cap is not None:
                if wall().strftime('%Y-%m') != month:
                    aborted = True
                if aborted or charged >= reserved_cap:
                    return False
                charged += 1
                # Full batch already reserved durably; old historical baseline stays immutable.
                return True
            if state['used'].get(month,0)>=LIMIT:
                return False
            state['used'][month] = state['used'].get(month,0)+1
            return True

    def read(book):
        nonlocal aborted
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
                    status = 'reservation limit' if reserved_cap is not None else 'monthly limit'
                    break
                last = tick()
                try:
                    body = get(book,feed,page,key)
                    found = body[feed]
                    if not isinstance(found,list):
                        raise ValueError
                    if reserved_cap is not None:
                        if (type(body.get('hasNextPage')) is not bool or body.get('page') != page
                                or len(found) > 30 or (not found and body['hasNextPage'])
                                or any(not isinstance(r,dict) or r.get('sport') not in ('table-tennis','table_tennis')
                                       or type(r.get('eventId')) not in (str,int) or not str(r['eventId']).strip()
                                       for r in found)):
                            raise ValueError
                except Exception as error:
                    code = getattr(error,'code',None) if isinstance(error,HTTPError) else None
                    tries += 1
                    if reserved_cap is not None:
                        # One unknown/failed provider request stops the entire reserved legacy batch.
                        aborted = True
                        status = f'HTTP {code}' if code else 'unknown failure'
                        break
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
                payload = gzip.compress(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode(),mtime=0)
                if reserved_cap is None:
                    name.write_bytes(payload)
                else:
                    with name.open('xb') as f:
                        f.write(payload)
            with lock:
                if feed=='results':
                    # New finals push older ones back, so the next run repeats a few pages instead of skipping any.
                    state['books'][book+' '+feed] = dict(page=page if progress['done'] else max(1,page-2),done=progress['done'])
                save()
            report[feed] = dict(status=status,total=total,pages=page-1,seconds=gap,**summary(rows))
        return book,report

    if reserved_cap is not None:
        # A first error must prevent all future requests, so reserved runs are sequential.
        reports = {}
        for book in books:
            if aborted or charged >= reserved_cap:
                break
            b, report = read(book)
            reports[b] = report
    else:
        with ThreadPoolExecutor(len(books)) as pool:
            reports = dict(pool.map(read,books))
    save()
    return dict(used=state['used'].get(month,0),books=reports,actual_calls=charged,aborted=aborted)


if __name__=='__main__':
    from ttbt_pulse_recent import claim, encoded, valid_key, write_once
    try:
        now = dt.datetime.now(dt.timezone.utc)
        key = os.environ.get(KEY, '').strip()
        valid_key(key)
        directory, receipt = claim(Path('state'), os.environ['GITHUB_RUN_ID'], 'legacy', now)
        report = run(Path('state/pulse-archive'),key,receipt['books'],now,reserved_cap=receipt['max_calls'])
        write_once(directory/'report.json',encoded(report)+b'\n')
        rows = sum(feed['rows'] for book in report['books'].values() for feed in book.values())
        print('status=%s calls=%s count=%s' % ('stopped' if report['aborted'] else 'done', report['actual_calls'], rows))
        sys.exit(1 if report['aborted'] else 0)
    except Exception:
        print('status=legacy_archive_failed')
        sys.exit(1)
