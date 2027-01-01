"""Refresh only tournaments with open TT display picks. No odds API."""
from datetime import timedelta
import errno
from http.client import IncompleteRead
import os
import socket
from pathlib import Path
import re
import tempfile
import time
from urllib.error import HTTPError,URLError
from urllib.request import urlopen
from ttbt import parse_time
import ttbt_api_results as api
from ttbt_elite_live import ingest
from ttbt_official_elite import SOURCE,WARSAW,list_tournaments
from ttbt_rich import NAME,load
from ttbt_table import render,timestamp
from ttbt_winners import replay_receipts


def pending(batches,cards,now):
    targets={}
    for b in batches:
        for uid,p in b['picks'].items():
            r=cards.get(uid)
            start=parse_time(p['start'])
            if not r or r[7]!='scheduled' or r[1]!=p['start'] or set(r[8:10])!=set(p['ids']):
                continue
            if not timedelta(minutes=15)<=now-start<=timedelta(days=3):
                continue
            m=re.fullmatch(r'official-elite:(\d+):\d+',uid)
            if not m or r[11]!=SOURCE+m[1]:
                raise ValueError('unexpected tournament')
            targets[uid]=(m[1],start.astimezone(WARSAW).date())
    return targets


def independent_pending(elite,cards,now):
    """Match the independent Elo rows rendered by ttbt_table without issuing picks."""
    targets={}
    for path in sorted((elite/'independent').glob('*.json')):
        picks={}
        for uid,p in load(path).items():
            card=cards.get(uid)
            if not card or card[7]!='scheduled' or card[8:10]!=p['ids']:
                continue
            if card[1]!=p['start'] or card[11]!=p.get('source') or not p.get('issued'):
                continue
            if parse_time(p['issued'])<parse_time(p['start']):
                picks[uid]=p
        targets.update(pending([dict(picks=picks)],cards,now))
    return targets


def temporary_refusal(exc):
    """Only proven transient HTTP or transport failures allow schedule reuse."""
    if isinstance(exc,HTTPError):
        return exc.code in (408,429,500,502,503,504)
    if isinstance(exc,URLError):
        # A string reason or local/TLS/permission failure is not proof of outage.
        return isinstance(exc.reason,BaseException) and temporary_refusal(exc.reason)
    if isinstance(exc,(TimeoutError,ConnectionError,IncompleteRead)):
        return True
    if isinstance(exc,socket.gaierror):
        return exc.errno==socket.EAI_AGAIN
    return isinstance(exc,OSError) and exc.errno in (
        errno.ETIMEDOUT,errno.ECONNRESET,errno.ECONNREFUSED,errno.ECONNABORTED,
        errno.ENETUNREACH,errno.EHOSTUNREACH,errno.EPIPE)


def fetch(url,dest):
    for attempt in range(2):
        time.sleep(2+attempt*5)
        try:
            with urlopen(url,timeout=12) as res:
                raw=res.read(2000001)
        except (OSError,IncompleteRead) as exc:
            # Permanent response, unexpected local failure, or final retry.
            transient = temporary_refusal(exc)
            if attempt or not transient or isinstance(exc,HTTPError) and exc.code==429:
                # The origin matters: even a TimeoutError or errno from a
                # later local write is not a proven website refusal.
                if transient:
                    exc.official_schedule_refused = True
                raise
            continue
        if len(raw)>2000000:
            raise ValueError('oversized response')
        # Local writes are outside the network exception boundary.
        dest.write_bytes(raw)
        return raw.decode('utf-8-sig')


def upcoming(forecasts,cards,now,horizon=timedelta(hours=6),winners=()):
    """Tournaments of qualifying forecasts that an hourly board can still price.

    The bookmaker link needs an official schedule row at most two hours old.
    Winner predictions are rated by V5, so they count whatever V3 says.
    """
    targets={}
    for uid,p in forecasts.items():
        r=cards.get(uid)
        start=parse_time(p['start'])
        if (not r or r[7]!='scheduled' or r[1]!=p['start'] or set(r[8:10])!=set(p['ids'])
                or max(p['match_a'],1-p['match_a'])<.60 and uid not in winners or not now<start<=now+horizon):
            continue
        m=re.fullmatch(r'official-elite:(\d+):\d+',uid)
        if not m or r[11]!=SOURCE+m[1]:
            raise ValueError('unexpected tournament')
        targets[uid]=(m[1],start.astimezone(WARSAW).date())
    return targets


REUSE = timedelta(minutes=75)    # an official page is not asked for again within this time
CURRENT = timedelta(hours=2)     # the limit of every price and issue check, unchanged


def ready(elite,targets,clock=timestamp):
    """Targets with a current official row, those confirmed in this run, and the refusal if any.

    A tournament is asked for again when any of its rows is past REUSE. After an answer every requested target
    must be on the page: a withdrawn or moved match is left out, its old row proves nothing. Only a refusal or
    an outage lets rows inside CURRENT stand in. Any other problem of the page stops the run.
    """
    path,began=elite/'official.json',clock()
    seen=lambda uid,cards:parse_time(cards[uid][10])
    cards=load(path)
    before={uid:seen(uid,cards) for uid in targets}
    # The event page is keyed by tournament ID, not by the date used to find it.
    ask={t[0] for uid,t in targets.items() if not timedelta(0)<=began-before[uid]<=REUSE}
    asked,refused={uid:t for uid,t in targets.items() if t[0] in ask},None
    if asked:
        try:
            collect(elite,asked)
        except (OSError,IncompleteRead) as exc:
            if not (getattr(exc,'official_schedule_refused',False) and temporary_refusal(exc)):
                raise
            refused=exc
        cards=load(path)
    now=clock()
    # Ingest retains absent rows. Equal old and refresh-start timestamps do
    # not demonstrate re-observation; fail closed if the row did not advance.
    confirmed={uid for uid in asked if not refused and uid in cards
               and began<=seen(uid,cards)<=now and before[uid]<seen(uid,cards)}
    kept={uid:t for uid,t in targets.items() if uid in confirmed or (uid not in asked or refused)
          and uid in cards and now-CURRENT<=seen(uid,cards)<=now}
    if refused and not kept:
        raise refused
    return kept,confirmed,refused


def collect(elite,targets):
    with tempfile.TemporaryDirectory() as temp:
        folder=Path(temp)
        found=set()
        requested=set()
        for key,day in sorted(set(targets.values())):
            for d in (day,day-timedelta(days=1)):
                if key in found:
                    break
                if d in requested:
                    continue
                requested.add(d)
                raw=fetch(SOURCE.split('?')[0]+f'?ttes_mod_date={d}',folder/f'day-{d}-1.html')
                found.update(list_tournaments(raw))
            if key not in found:
                raise ValueError('missing tournament listing')
            if not (folder/f'event-{key}.html').exists():
                fetch(SOURCE+key,folder/f'event-{key}.html')
        return ingest(elite,folder)


def refresh(root):
    elite=root/'elite'
    batches=load(elite/NAME/'daily150.json')
    winners=elite/NAME/'winners.json'
    if winners.exists():
        batches=[*batches,dict(picks=load(winners))]
    cards=load(elite/'official.json')
    checked=timestamp()
    targets=pending(batches,cards,checked)
    issued_targets=set(targets)
    targets.update(independent_pending(elite,cards,checked))
    print('Eligible for settlement',len(targets))
    # Also reconcile already-imported official finals against the derived board.
    # This never freezes new picks or changes any issued forecast ledger.
    use_api=api.enabled(os.environ)
    if use_api:
        # The feed settles the board; the website gets the rest an hour after the start,
        # or at once when the feed does not answer.
        agreed,healthy=api.refresh(elite,targets,cards,checked,os.environ)
        print('Settled by the feed',sum(u in agreed for u in targets),'answered',healthy)
        targets={u:t for u,t in targets.items() if u not in agreed}
        issued_targets&=set(targets)
        if healthy:
            targets={u:t for u,t in targets.items() if checked-parse_time(cards[u][1])>=api.WEB_AFTER}
    blocked=None
    try:
        updated=collect(elite,targets) if targets else cards
    except OSError as exc:
        # The website refused or did not answer. With the feed on, that waits for the next run.
        if not use_api:
            raise
        blocked,updated=exc,cards
    now=timestamp()
    replay_receipts(elite,now)
    render(root,root/'TTBT.html',now,only_if_changed=True)
    # Also with the feed off: a kept result still decides the board and the check costs no request.
    if api.conflicts(elite,updated,now):
        # A recorded discrepancy is distinct from a missing result. Preserve
        # both receipts and the published settlement. Alert after readback.
        (root.parent/'tt-conflict').touch()
    late=blocked and any(now-parse_time(cards[u][1])>timedelta(hours=3) for u in issued_targets)
    if late:
        # The marker fails the run after the save step, so results found in this run are not lost.
        (root.parent/'tt-overdue').touch()
    overdue=[i for i in issued_targets if updated[i][7]!='final' and now-parse_time(updated[i][1])>timedelta(hours=6)]
    print('Overdue',len(overdue))
    if overdue:
        (root.parent/'tt-overdue').touch()
    return blocked if late else None


if __name__=='__main__':
    refresh(Path('state'))
