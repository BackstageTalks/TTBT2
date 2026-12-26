"""Pilot: private TT Elite Series set points from API.SH (SofaScore match lists), one credit per UTC day.

The list holds the day's most followed tournaments, so other leagues are kept as received but never promised.

The first run proves the source on a day whose set points are already known. Only then missing
days are filled, newest first. Nothing here feeds a forecast: points wait in elite/apish/points.json
until their effect on the winner model is measured and approved.
"""
import datetime as dt
import gzip
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from ttbt import parse_time
from ttbt_ledger import load
from ttbt_pulse_daily import NoRedirect
from ttbt_rich import NAME, save
from ttbt_v3 import point_stats

URL = 'https://api.api.sh/sofascore/v1/matches?'
ODDS_URL = 'https://api.api.sh/sofascore/v1/event/odds?'
LEAGUES = {'elite':'elite series','czech':'liga pro','setka':'setka','ttcup':'tt cup'}
LIMIT = 1000        # free credits a month
WORKERS = 5         # the provider allows parallel calls
MAX_DAYS = 200      # one dispatch
AGREE = .98         # share of matched finals of the known day with identical set points
MATCHED = .80
COMPLETE = .80      # share of a day's official finals found; less is partial and read again later
TRIES = 3           # reads of one day, each in another dispatch
TRIAL_CREDITS = 10  # one price trial, the proof and the day lists included
TRIAL_DAY = '2026-11-01'    # the oldest day whose prices a ROI replay would need
TRIAL = (4,3)       # finals with an own Pulse price, finals of TRIAL_DAY
PRICED = .80        # share of the trial finals that need a price
BAD_DAYS = 3        # incomplete days in a row that stop a dispatch


class Stop(Exception):
    pass


def words(name):
    """Same person in both sources: Zrčál F. and Fiktos Zrcal share the surname and the initial."""
    plain = ''.join(c for c in unicodedata.normalize('NFKD',name) if not unicodedata.combining(c))
    return re.findall(r'[a-z]+',plain.replace('ł','l').replace('Ł','L').casefold())


def same(a,b):
    a,b = words(a),words(b)
    if len(a)<2 or len(b)<2:
        return False
    full = lambda rows:{w for w in rows if len(w)>1}
    if set(a)==set(b):
        return True
    for x,y in ((a,b),(b,a)):    # x carries the initial
        initials = [w for w in x if len(w)==1]
        rest = [w for w in y if w not in x]
        if len(initials)==1 and full(x) and full(x)<=set(y) and len(rest)==1 and rest[0][0]==initials[0]:
            return True
    return False


def compact(event):
    """[id, start, home, away, league, status, [home,away] sets, [[home,away] points per set]]"""
    raw = event.get('raw') or {}
    home,away = raw.get('homeScore') or {},raw.get('awayScore') or {}
    points = []
    for i in range(1,8):
        pair = home.get(f'period{i}'),away.get(f'period{i}')
        if not all(type(v) is int for v in pair):
            break
        points.append(list(pair))
    total = [event.get('home_score'),event.get('away_score')]
    if not all(type(v) is int for v in total):
        total = [home.get('current'),away.get('current')]
    names = event['home_team']['name'],event['away_team']['name']
    league = ' '.join(str((event.get(k) or {}).get('name') or '') for k in ('tournament','category'))
    ids = [(event.get(side) or {}).get('id') for side in ('home_team','away_team')]
    return [event['id'],parse_time(event['start_time']).isoformat(),*names,league,event.get('status'),total,points,ids]


def request(url,key,opener,missing=False):
    """(body, credits left). A used up balance or a refused key stops the run."""
    try:
        with opener.open(Request(url,headers={'x-api-key':key,'Accept':'application/json'}),timeout=120) as r:
            body = json.loads(r.read())
            left = r.headers.get('x-credits-remaining')
    except HTTPError as error:
        if missing and error.code==404:
            return None,None    # looked up and not found, charged like an answer
        raise Stop(f'HTTP {error.code}') from None
    except (URLError,TimeoutError,ConnectionError,ValueError) as error:
        raise Stop(type(error).__name__) from None
    if not isinstance(body,dict):
        raise Stop('unexpected answer')
    return body,int(left) if left and left.isdecimal() else None


def fetch(day,key,opener,fresh=False):
    query = urlencode(dict(sport='table-tennis',date=day,top=20,**(dict(fresh=1) if fresh else {})))
    body,left = request(URL+query,key,opener)
    if not isinstance(body.get('events'),list):
        raise Stop('no events list')
    return body['events'],left


def decimal(fraction):
    """2.8 from 9/5, or None."""
    m = re.fullmatch(r'(\d+)/([1-9]\d*)',str(fraction or ''))
    return round(1+int(m[1])/int(m[2]),3) if m else None


def winner_price(body,flip):
    """Match winner before the start, for the official player order, or None when it is not unique."""
    found = []
    for m in (body or {}).get('markets') or []:
        choices = {str(c.get('name')):c for c in m.get('choices') or []}
        if (m.get('is_live') is not False or m.get('line') is not None or set(choices)!={'1','2'}
                or str(m.get('period')).casefold() not in ('full-time','full time','match')):
            continue
        sides = [choices[k] for k in ('21' if flip else '12')]
        last = [c.get('decimal') for c in sides]
        if all(type(v) in (int,float) and v>1 for v in last) and 1<=sum(1/v for v in last)<=1.25:
            found.append(dict(market=m.get('name'),last=last,first=[decimal(c.get('initial_fractional')) for c in sides],
                              won=[c.get('winning') for c in sides]))
    return found[0] if len(found)==1 else None


def fair(odds):
    return odds[1]/sum(odds)


def trial_report(rows):
    """What the trial proves. Prices are never used by a forecast or a pick."""
    priced = [r for r in rows if r['price']]
    flagged = [r for r in priced if sorted(map(str,r['price']['won']))==['False','True']]
    agree = sum(r['price']['won'][0]==r['won_a'] for r in flagged)
    def gap(name):
        v = [abs(fair(r['price'][name])-fair(r['pulse'])) for r in priced
             if r['pulse'] and all(x and x>1 for x in r['price'][name])]
        return dict(n=len(v),mean=round(sum(v)/len(v),4) if v else None)
    days = {day:sum(r['day']==day for r in priced) for day in sorted({r['day'] for r in rows})}
    return dict(asked=len(rows),priced=len(priced),priced_by_day=days,winner_flags=len(flagged),winner_agrees=agree,
                with_first_price=sum(all(r['price']['first']) for r in priced),
                gap_from_pulse=dict(first=gap('first'),last=gap('last')),
                passed=bool(rows) and len(priced)>=PRICED*len(rows) and len(flagged)==len(priced)==agree
                       and len(days)>1 and all(days.values()))


def pairs(events,cards):
    """{official uid: [[p1,p2] points]} for finals found once in both sources with the same result."""
    return {uid:points for uid,(points,_,_) in match(events,cards).items()}


def match(events,cards):
    """{official uid: (points, SofaScore id, sides swapped)}"""
    by_day = defaultdict(list)
    for uid,r in cards.items():
        if r[7]=='final':
            by_day[r[1][:10]].append((uid,r))
    found,uses = {},Counter()
    for e in events:
        if LEAGUES['elite'] not in e[4].casefold() or e[5]!='finished':
            continue
        start,hits = parse_time(e[1]),[]
        for shift in (-1,0,1):
            for uid,r in by_day[str((start+dt.timedelta(days=shift)).date())]:
                if abs(parse_time(r[1])-start)>dt.timedelta(hours=2):
                    continue
                for flip in (False,True):
                    if same(e[2],r[3 if flip else 2]) and same(e[3],r[2 if flip else 3]):
                        hits.append((abs(parse_time(r[1])-start),uid,r,flip))
        if not hits:
            continue
        hits.sort(key=lambda h:h[0])
        if len(hits)>1 and hits[1][0]-hits[0][0]<dt.timedelta(minutes=30):
            continue    # the same two players met twice and neither match is clearly nearer
        _,uid,r,flip = hits[0]
        points = [p[::-1] if flip else p for p in e[7]]
        result = e[6][::-1] if flip else e[6]
        if result==r[4:6] and point_stats([tuple(p) for p in points],*r[4:6]):
            uses[uid] += 1
            found[uid] = points,e[0],flip
    return {uid:p for uid,p in found.items() if uses[uid]==1}


def known(root,archive):
    """Set points already held from the official site."""
    out = {uid:[list(p) for p in v] for uid,v in archive['scores'].items() if v}
    points,margins = load(root/'points.json'),load(root/'margins.json')
    for uid in points.keys()&margins.keys():
        out[uid] = [[(a+b)//2,(a-b)//2] for a,b in zip(points[uid],margins[uid])]
    return out


def usable(rows):
    return any(LEAGUES['elite'] in r[4].casefold() and r[5]=='finished' and r[7] for r in rows)


def history(root,key,start,end,now,opener=None):
    """Store whole UTC days, newest first, WORKERS at a time. A stored day is never paid for again.

    Only raw lists are saved. Three days in a row without finished TT Elite matches stop the run.
    """
    opener = opener or build_opener(NoRedirect())
    folder = root/'apish'
    (folder/'days').mkdir(parents=True,exist_ok=True)
    state_path = folder/'state.json'
    state = load(state_path) if state_path.exists() else dict(used={},proof=None,days={})
    if not (state['proof'] or {}).get('passed'):
        print('Stopped: source not proven')
        return 'source not proven'
    if start>end or end>=now.date():
        raise ValueError('history needs past days, first day first')
    path = lambda day:folder/'days'/(day+'.json.gz')
    todo = [str(end-dt.timedelta(days=i)) for i in range((end-start).days+1)]
    todo = [day for day in todo if not path(day).exists()][:MAX_DAYS]
    month,status,saved,matches,lowest = now.strftime('%Y-%m'),'ok',0,0,float('inf')

    def gap(day):
        """Calendar days in a row without TT Elite that end the run at this day, stored days included."""
        day,count = dt.date.fromisoformat(day),0
        while day<=end and path(str(day)).exists() and not usable(json.loads(gzip.decompress(path(str(day)).read_bytes()))):
            day,count = day+dt.timedelta(days=1),count+1
        return count

    def one(day):
        try:
            return fetch(day,key,opener)
        except Stop as error:
            return error

    for i in range(0,len(todo),WORKERS):
        wanted = todo[i:i+WORKERS]
        chunk = wanted[:max(0,LIMIT-state['used'].get(month,0))]
        if len(chunk)<len(wanted):
            status = 'monthly limit'    # what still fits is read first
        if not chunk:
            break
        state['used'][month] = state['used'].get(month,0)+len(chunk)
        save(state_path,state)    # charged before the calls
        with ThreadPoolExecutor(WORKERS) as pool:
            answers = list(pool.map(one,chunk))
        for day,answer in zip(chunk,answers):
            if isinstance(answer,Stop):
                status = str(answer)
                continue
            events,left = answer
            if left is not None:
                state['left'] = lowest = min(left,lowest)
            rows = []
            for e in events:
                try:
                    rows.append(compact(e))
                except (KeyError,TypeError,ValueError,AttributeError):
                    continue
            path(day).write_bytes(gzip.compress(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode(),mtime=0))
            saved,matches,bad = saved+1,matches+len(rows),gap(day)
            print(day,'matches',len(rows),'with points',sum(bool(x[7]) for x in rows),'usable',usable(rows))
            if bad>=BAD_DAYS and status=='ok':
                status = 'three days in a row without TT Elite'
        save(state_path,state)
        if status!='ok':
            break
    print('History',status,'days saved',saved,'matches',matches,'credits left',state.get('left'))
    return status


def run(root,key,days,now,opener=None,pause=None,trial=False):
    opener = opener or build_opener(NoRedirect())
    folder = root/'apish'
    (folder/'days').mkdir(parents=True,exist_ok=True)
    state_path,points_path = folder/'state.json',folder/'points.json'
    state = load(state_path) if state_path.exists() else dict(used={},proof=None,days={})
    points = load(points_path) if points_path.exists() else {}
    archive = load(root/NAME/'history.json')
    cards = {**archive['cards'],**load(root/'official.json')}
    held = known(root,archive)
    month = now.strftime('%Y-%m')

    spent = 0

    def charge():
        nonlocal spent
        if state['used'].get(month,0)>=LIMIT:
            raise Stop('monthly limit')
        if trial and spent>=TRIAL_CREDITS:
            raise Stop('trial limit')
        spent += 1
        state['used'][month] = state['used'].get(month,0)+1
        save(state_path,state)    # charged before the call

    def read(day,again=False):
        stored = folder/'days'/(day+'.json.gz')
        if stored.exists() and not again:
            return json.loads(gzip.decompress(stored.read_bytes()))
        charge()
        events,left = fetch(day,key,opener,again)
        state['left'] = left
        rows = []
        for e in events:
            try:
                rows.append(compact(e))
            except (KeyError,TypeError,ValueError,AttributeError):
                continue
        stored.write_bytes(gzip.compress(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode(),mtime=0))
        leagues = Counter(next((k for k,v in LEAGUES.items() if v in r[4].casefold()),'other') for r in rows)
        print(day,'events',len(events),dict(leagues),'with points',sum(bool(r[7]) for r in rows),'credits left',left)
        return rows

    def try_odds():
        path = folder/'odds-trial.json'
        done = load(path) if path.exists() else dict(rows={},report=None)
        if (done['report'] or {}).get('finished'):
            print('Trial already finished',done['report'])
            return
        forecasts = load(root/NAME/'forecasts.json') if (root/NAME/'forecasts.json').exists() else {}
        own = {}
        for uid,p in forecasts.items():
            r = cards.get(uid)
            quotes = [q for q in p['quotes'] if q['provider']=='Pulse']
            if quotes and r and r[7]=='final' and r[8:10]==p['ids'] and r[1][:10]<str(now.date()):
                own[uid] = min(quotes,key=lambda q:(parse_time(q['observed']),q['bookmaker']))['odds']
        recent = Counter(cards[uid][1][:10] for uid in own)
        plan = [(max(recent,key=lambda d:(recent[d],d)),TRIAL[0],own)] if recent else []
        plan.append((TRIAL_DAY,TRIAL[1],None))
        for day,count,only in plan:
            got = {uid:v for uid,v in match(read(day),cards).items() if cards[uid][1][:10]==day and (only is None or uid in only)}
            order = sorted(got,key=lambda uid:(cards[uid][1],uid))
            # Spread over the day, not only its first tournaments.
            chosen = [order[i*len(order)//count] for i in range(count)] if len(order)>count else order
            print(day,'finals to ask',len(chosen),'of',len(order))
            for uid in chosen:
                if uid in done['rows']:
                    continue
                if pause:
                    pause(1)
                _,event,flip = got[uid]
                charge()
                body,left = request(ODDS_URL+urlencode(dict(event_id=event)),key,opener,missing=True)
                state['left'] = left if left is not None else state.get('left')
                r = cards[uid]
                done['rows'][uid] = dict(day=day,event=event,players=r[2:4],won_a=r[4]>r[5],pulse=own.get(uid),
                                         price=winner_price(body,flip),markets=(body or {}).get('markets'))
                save(path,done)
        done['report'] = dict(trial_report(list(done['rows'].values())),finished=bool(done['rows']))
        save(path,done)
        print('Odds trial',done['report'])

    finals = Counter(r[1][:10] for r in cards.values() if r[7]=='final')
    status = 'ok'
    try:
        if not (state['proof'] or {}).get('passed'):
            both = Counter(cards[uid][1][:10] for uid in held if uid in cards)
            day = max((d for d in both if d<str(now.date()-dt.timedelta(days=1))),key=lambda d:(both[d],d),default=None)
            if not day:
                raise Stop('no day with known points')
            truth = {uid:v for uid,v in held.items() if uid in cards and cards[uid][1][:10]==day}
            got = pairs(read(day),cards)
            common = got.keys()&truth.keys()
            agree = sum(got[u]==truth[u] for u in common)
            proof = dict(day=day,known=len(truth),matched=len(common),identical=agree)
            proof['passed'] = len(common)>=MATCHED*len(truth) and agree>=AGREE*len(common)>0
            state['proof'] = proof
            print('Proof',proof)
            if not proof['passed']:
                raise Stop('source not proven')
        if trial:
            try_odds()
            days = 0
        missing = Counter(r[1][:10] for uid,r in cards.items() if r[7]=='final' and uid not in held and uid not in points)
        def waiting(d):
            seen = state['days'].get(d,{})
            return seen.get('status')!='complete' and seen.get('tries',0)<TRIES
        # Unread days first, then another read of the incomplete ones.
        todo = sorted((d for d in missing if d<str(now.date()) and waiting(d)),reverse=True)
        todo.sort(key=lambda d:state['days'].get(d,{}).get('tries',0))
        bad = 0
        for day in todo[:min(days,MAX_DAYS)]:
            if pause:
                pause(1)
            tries = state['days'].get(day,{}).get('tries',0)
            got = pairs(read(day,again=tries>0),cards)
            found = sum(cards[uid][1][:10]==day for uid in got)
            new = {uid:p for uid,p in got.items() if uid not in held and uid not in points}
            points.update(new)    # never overwrites a point already stored
            kind = 'empty' if not found else 'complete' if found>=COMPLETE*finals[day] else 'partial'
            state['days'][day] = dict(status=kind,tries=tries+1,found=found,finals=finals[day])
            print(day,kind,'found',found,'of',finals[day],'filled',len(new))
            save(points_path,points)
            save(state_path,state)
            bad = 0 if kind=='complete' else bad+1
            if bad==BAD_DAYS:
                raise Stop('three incomplete days in a row')
    except Stop as error:
        status = str(error)
        print('Stopped:',status)
    save(points_path,points)
    save(state_path,state)
    left = sum(1 for uid,r in cards.items() if r[7]=='final' and uid not in held and uid not in points)
    print('Points from API.SH',len(points),'finals still without points',left,'credits this month',state['used'].get(month,0))
    return status


if __name__=='__main__':
    import time
    key = os.environ.get('ASH_L','').strip()
    if not key:
        raise SystemExit('::error::Secret ASH_L is missing in this repository')
    now = dt.datetime.now(dt.timezone.utc)
    if sys.argv[1]=='history':
        result = history(Path('state/elite'),key,*map(dt.date.fromisoformat,sys.argv[2:4]),now)
    else:
        result = run(Path('state/elite'),key,int(sys.argv[1]),now,pause=time.sleep,trial=sys.argv[2:]==['true'])
    raise SystemExit(0 if result=='ok' else 1)
