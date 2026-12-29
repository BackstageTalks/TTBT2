"""Results of open TT picks agreed by two independent feeds; the official website decides everything else.

A result counts only when Matchstat and tabletennisdata.dev give the same final set score of the same
official match. It is kept in api-results.json and used only for the board and its KPI: the official
cards, their set points and the model history are never written here. The shown score is Matchstat's;
tabletennisdata.dev only confirms it and is not displayed, as its owner allowed on 29 December 2026.
"""
import json
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from sportsapi365_probe import NoRedirect, PLATFORMS, accounts, fetch
from ttbt import UTC, parse_time
from ttbt_sportsapi365 import LEAGUES, final_score

FILE = 'api-results.json'
TTD = 'https://api.tt-lossbeater.com/v1/matches'
NEAR = timedelta(minutes=20)       # a feed may move a start a little; a wider gap is not the same match
WEB_AFTER = timedelta(minutes=60)  # from the start: by then both feeds normally have the result
MATCHSTAT_REQUESTS = 3             # of one run, refused ones included
TTD_DAYS = 2
MAX_BYTES = 5_000_000
AGENT = 'BlinQ-TTBT/1.0'


def enabled(env):
    return env.get('TTBT_API_RESULTS') == 'on' and bool(env.get('TTD','').strip()) and bool(accounts('rapid',env))


def words(name):
    plain = unicodedata.normalize('NFKD',name.replace('ł','l').replace('Ł','L')).encode('ascii','ignore').decode().lower()
    return re.findall('[a-z]+',plain)


def same_name(a,b):
    """Equal full names in any order, or the full surname with matching initials."""
    a,b = words(a),words(b)
    if not a or not b:
        return False

    def short(x,y):
        full,rest = [t for t in x if len(t)>1],list(y)
        for t in full:
            if t not in rest:
                return False
            rest.remove(t)
        for i in (t for t in x if len(t)==1):
            fits = [u for u in rest if u.startswith(i)]
            if not fits:
                return False
            rest.remove(fits[0])       # one name cannot stand for two initials
        return bool(full) and len(x)>len(full)
    return sorted(a)==sorted(b) or short(a,b) or short(b,a)


def scores(rows,targets,cards):
    """{official id: sets in the official order}; anything ambiguous is left out.

    rows: (start, home, away, sets home, sets away). Every row competes for every official match of that
    time, not only for the open ones, so a namesake cannot take a result.
    """
    found,claims = {},{}
    for uid in targets:
        card = cards[uid]
        start = parse_time(card[1])
        hits = []
        for n,(t,home,away,x,y) in enumerate(rows):
            if abs(t-start)>NEAR:
                continue
            # A row that fits both ways round counts twice, so it cannot decide who is at home.
            if same_name(home,card[2]) and same_name(away,card[3]):
                hits.append((n,[x,y]))
            if same_name(home,card[3]) and same_name(away,card[2]):
                hits.append((n,[y,x]))
        if len(hits)==1:
            found[uid] = hits[0]
            claims.setdefault(hits[0][0],[]).append(uid)
    out = {}
    for uid,(n,score) in found.items():
        t,home,away = rows[n][:3]
        rivals = [k for k,c in cards.items() if k!=uid and abs(parse_time(c[1])-t)<=NEAR
                  and (same_name(home,c[2]) and same_name(away,c[3]) or same_name(home,c[3]) and same_name(away,c[2]))]
        if len(claims[n])==1 and not rivals:
            out[uid] = score
    return out


def valid(x,y):
    return type(x) is int and type(y) is int and sorted((x,y)) in ([0,3],[1,3],[2,3])


def ttd_rows(payload):
    rows = []
    for m in payload['data']['matches']:
        if (m.get('league')!='elite' or m.get('status')!='finished' or m.get('duplicate_of')
                or m.get('decided_by') in ('walkover','retirement','disqualification')):
            continue
        x,y = m.get('sets_home'),m.get('sets_away')
        if valid(x,y) and m.get('winner')==('home' if x>y else 'away'):
            rows.append((parse_time(m['kickoff']),m['home_name'],m['away_name'],x,y))
    return rows


def ttd_read(targets,cards,env,opener,pause):
    """One request for a whole trading day, 06:00 to 06:00 UTC. One key, no retry."""
    days = sorted({(parse_time(cards[u][1])-timedelta(hours=6)).date() for u in targets},reverse=True)[:TTD_DAYS]
    rows = []
    for n,day in enumerate(days):
        if n:
            pause(1.5)
        url = TTD+'?'+urlencode(dict(day=day.isoformat(),league='elite',status='finished',per_page=500))
        with opener.open(Request(url,headers={'X-API-Key':env['TTD'].strip(),'Accept':'application/json','User-Agent':AGENT}),timeout=20) as r:
            raw = r.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            raise ValueError('oversized response')
        rows += ttd_rows(json.loads(raw))
    return rows


def matchstat_rows(payload):
    name,ident = LEAGUES['elite']
    rows = []
    for m in payload['items']:
        if m.get('competitionName')!=name or m.get('tournamentId')!=ident or m.get('status')!='finished':
            continue
        score = final_score(m)
        if score:
            rows.append((datetime.fromtimestamp(m['startTimestamp'],UTC),m['homeTeam']['name'],m['awayTeam']['name'],*score))
    return rows


class Capped:
    """Counts every attempt, also a refused one that moves on to the next approved account."""
    def __init__(self,opener,limit):
        self.opener,self.left = opener,limit

    def open(self,*args,**kwargs):
        if not self.left:
            raise ValueError('own request cap')
        self.left -= 1
        return self.opener.open(*args,**kwargs)


def matchstat_read(targets,cards,env,opener,pause):
    """Pages hold 100 matches, the oldest first, so the page of a match is estimated from the official schedule."""
    base,header,_,extra = PLATFORMS['rapid']
    # The provider allowed the owner to use these accounts together for table tennis (29 December 2026).
    keys,opener = accounts('rapid',env),Capped(opener,MATCHSTAT_REQUESTS)
    report = dict(requests_attempted=0,requests_by_key={},remaining_by_key={},refused_keys={})
    wanted = {}
    for uid in targets:
        day = parse_time(cards[uid][1]).date()
        before = sum(c[1][:10]==day.isoformat() and c[1]<cards[uid][1] for c in cards.values())
        wanted[day,before//100+1] = wanted.get((day,before//100+1),0)+1
    rows = []
    for n,(day,page) in enumerate(sorted(wanted,key=lambda k:(-wanted[k],k))[:MATCHSTAT_REQUESTS]):
        if n:
            pause(1.5)
        url = base+'?'+urlencode(dict(page=page,limit=100,fromDate=day,toDate=day,tournamentId=LEAGUES['elite'][1],status='finished'))
        rows += matchstat_rows(json.loads(fetch(opener,url,keys,header,dict(extra,**{'User-Agent':AGENT}),report)))
    return rows


def load(elite):
    path = elite/FILE
    return json.loads(path.read_bytes()) if path.exists() else {}


def save(elite,data):
    (elite/FILE).write_text(json.dumps(data,sort_keys=True,ensure_ascii=False),encoding='utf8')


def receipt(a,card,now):
    """Whether a stored result belongs to exactly this official match (same start, same ordered players) and is known by now."""
    try:
        return (a['start'],a['ids'])==(card[1],card[8:10]) and valid(*a['score']) and parse_time(a['start'])<parse_time(a['agreed'])<=now
    except (KeyError,TypeError,ValueError,AttributeError):
        return False


def refresh(elite,targets,cards,now,env,opener=None,pause=time.sleep):
    """Adds agreed results and returns (results valid for the current cards, whether both feeds answered).

    Never raises for a feed. A stored result of a match that has changed since is kept, but the website decides.
    """
    data = load(elite)
    open_ = [u for u in targets if u not in data]
    healthy = True
    if open_:
        opener = opener or build_opener(NoRedirect())
        got = []
        for read in (ttd_read,matchstat_read):
            try:
                # The second feed is asked only about matches the first one has finished.
                ask = [u for u in open_ if not got or u in got[0]]
                got.append(scores(read(ask,cards,env,opener,pause),ask,cards) if ask else {})
            except (HTTPException,OSError,OverflowError,ValueError,KeyError,TypeError,AttributeError,IndexError):
                healthy = False
                break
        if healthy:
            for uid in open_:
                if got[0].get(uid) and got[0][uid]==got[1].get(uid):
                    c = cards[uid]
                    data[uid] = dict(start=c[1],ids=c[8:10],score=got[1][uid],agreed=now.isoformat(),
                                     sources=['matchstat'],confirmed_by='tabletennisdata')
    save(elite,data)
    return {u:a for u,a in data.items() if u in cards and receipt(a,cards[u],now)},healthy


def overlay(cards,agreed,now):
    """Official cards with agreed results filled in for the board. A settled pick keeps its first result.

    This does not depend on the switch: turning the feeds off stops new requests, it never takes back a
    result that was already published.
    """
    out = dict(cards)
    for uid,a in agreed.items():
        c = cards.get(uid)
        if not c or not receipt(a,c,now):
            continue
        if c[7]!='final' or c[4:6]!=a['score']:
            out[uid] = [*c[:4],*a['score'],c[6],'final',c[8],c[9],a['agreed'],*c[11:]]
    return out


def conflicts(elite,cards,now):
    """Agreed results that the official website contradicts, each reported once."""
    data = load(elite)
    new = [u for u,a in data.items() if u in cards and receipt(a,cards[u],now) and 'conflict' not in a
           and cards[u][7]=='final' and cards[u][4:6]!=a['score']]
    for u in new:
        data[u]['conflict'] = dict(official=cards[u][4:6],seen=now.isoformat())
    if new:
        save(elite,data)
    return new
