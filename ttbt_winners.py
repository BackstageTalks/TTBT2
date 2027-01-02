"""LOCKS, the winner predictions of the day: the surest V5 probabilities, without an odds condition. No Pulse request.

Every pick that meets the TOP rule except its odds floor of 1.50 is added on top of the daily limit.

Fixtures come from the V3 forecasts. V5 rates them at the freeze.
Frozen once, before kickoff, and never ranked by price. Prices are attached for information only:
the first one per bookmaker seen before kickoff. No units and no ROI are computed here. A pick keeps one
Slovak price as a receipt, the only price that BlinQ may count units from: the fresh one known at the
freeze, otherwise the first one seen before kickoff.
"""
from collections import Counter
from datetime import datetime,time,timedelta
from math import isfinite
from pathlib import Path
import ttbt_elite_v5 as v5
from ttbt_ledger import load,parse_time,timestamp
from ttbt_pulse_daily import TZ
from ttbt_links import unlinked
from ttbt_rich import NAME,save
from ttbt_top5 import FINAL_LOW,RESTORED,RESTORE_SWITCH,betting_day,outcome,valid_probability

MINIMUM = .72    # model probability
DAILY = 10       # surest predictions a day, picks below the TOP odds come on top
SLOVAK = ('Niké SK','Fortuna SK')
FRESH = timedelta(minutes=10)    # age of the receipt price at the freeze
LATEST = time(21,30)    # Bratislava start; the evening boards still price it and people are awake
PER_PLAYER = 2   # predictions a day with the same player, so one misrated player cannot spoil the day


def today_count(prior,today):
    return sum(betting_day(parse_time(p['frozen']))==today for p in prior.values())


def below_top_floor(p):
    """Only the selected side's first quote can earn the lower-floor exception."""
    try:
        side = p['side']
        odds = p['quote']['odds']
        if type(side) is not int or side not in (0,1) or not isinstance(odds,list) or len(odds)!=2:
            return False
        price = odds[side]
        return type(price) in (int,float) and FINAL_LOW['odds']<=price<RESTORED['odds']
    except (KeyError,TypeError):
        return False


def add_low(prior,low,top,cards,now):
    """Upcoming picks of the 1.40 rule that TOP did not take. They carry the model that chose them, before the final switch V3."""
    today = betting_day(now)
    for i,p in low.items():
        r,start = cards.get(i),parse_time(p['start'])
        if (i in prior or i in top or not r or r[7]!='scheduled' or r[1]!=p['start'] or r[8:10]!=p['ids']
                or start<=now+timedelta(minutes=5) or betting_day(start)!=today):
            continue
        # V3 TOP can reject an otherwise eligible V5 pick even at 1.50 or higher.
        if now>=RESTORE_SWITCH and not below_top_floor(p):
            continue
        prior[i] = dict({k:p[k] for k in ('start','players','ids','side','probability','issued')},model=p.get('model','elite-v3-01'),low=True,selection_policy=p.get('rule', 'low'),
                        rank=today_count(prior,today)+1,frozen=now.isoformat(),books=[])
    return prior


def freeze(prior,forecasts,cards,now,rate,apart=lambda rows:set(),top=()):
    """Fill the current betting day up to its limit with the surest upcoming forecasts.

    rate returns the probability of the first player for every fixture it is given.
    apart returns fixtures of players without common opponents. The public picks keep them, because
    there the bookmaker has to agree. Here nothing else checks the model, so they are left out.
    """
    today = betting_day(now)
    taken = sum(betting_day(parse_time(p['frozen']))==today and not p.get('low') for p in prior.values())
    rank = today_count(prior,today)
    if taken>=DAILY:
        return prior
    latest = datetime.combine(today,LATEST,TZ)
    ready = {}
    for i,p in forecasts.items():
        r,start = cards.get(i),parse_time(p['start'])
        if (i not in prior and i not in top and r and r[7]=='scheduled' and r[1]==p['start']
                and r[8:10]==p['ids'] and start>now+timedelta(minutes=5) and betting_day(start)==today and start<=latest):
            ready[i] = p
    chance = rate(ready) if ready else {}
    sure = {i:max(q,1-q) for i,q in chance.items() if i in ready and valid_probability(q) and max(q,1-q)>=MINIMUM}
    skipped = apart({i:ready[i] for i in sure}) if sure else set()
    ranked = sorted((i for i in sure if i not in skipped),key=lambda i:(-sure[i],i))
    seen = Counter(x for p in prior.values() if betting_day(parse_time(p['frozen']))==today for x in p['ids'])
    for i in ranked:
        p = ready[i]
        if taken==DAILY:
            break
        if any(seen[x]>=PER_PLAYER for x in p['ids']):
            continue
        seen.update(p['ids'])
        taken += 1
        rank += 1
        prior[i] = dict(start=p['start'],players=p['players'],ids=p['ids'],side=int(chance[i]<.5),
                        probability=sure[i],model=v5.VERSION,selection_policy="locks-v5",rank=rank,issued=p['issued'],frozen=now.isoformat(),books=[])
    return prior


def books(p,quotes,now):
    """First price of every bookmaker between the forecast and kickoff. It never changes later."""
    for q in sorted(quotes,key=lambda q:(parse_time(q['observed']),q['bookmaker'])):
        seen = parse_time(q['observed'])
        if (q['provider']=='Pulse' and parse_time(p['issued'])<=seen<=now and seen<parse_time(p['start'])
                and len(q['odds'])==2 and all(isfinite(x) and x>1 for x in q['odds'])
                and all(b['book']!=q['bookmaker'] for b in p['books'])):
            p['books'].append(dict(book=q['bookmaker'],price=q['odds'][p['side']]))


def matching_forecast(p,forecast):
    """The dictionary key supplies the fixture ID; ordered IDs and UTC start must agree."""
    try:
        ids = p['ids']
        return (isinstance(ids,list) and len(ids)==2 and all(isinstance(x,str) and x for x in ids)
                and ids[0]!=ids[1] and forecast['ids']==ids
                and parse_time(forecast['start'])==parse_time(p['start']))
    except (KeyError,TypeError,ValueError,AttributeError):
        return False


def receipt(p,quotes,now):
    """Keep once the first saved Slovak price; never bind a future observation."""
    if 'receipt' in p:
        return False
    try:
        issued,frozen,start = (parse_time(p[k]) for k in ('issued','frozen','start'))
        side = p['side']
        if not issued<=frozen<start or frozen>now or type(side) is not int or side not in (0,1):
            return False
        candidates = []
        for q in quotes:
            try:
                seen = parse_time(q['observed'])
                if (q['provider']=='Pulse' and q['bookmaker'] in SLOVAK
                        and issued<=seen<=now and seen<start and frozen<=seen+FRESH
                        and len(q['odds'])==2 and all(type(x) in (int,float) and isfinite(x) and x>1 for x in q['odds'])
                        and dict(book=q['bookmaker'],price=q['odds'][side]) in p['books']):
                    candidates.append((seen,q['bookmaker'],q))
            except (KeyError,TypeError,ValueError,AttributeError,OverflowError):
                continue
        if candidates:
            _,_,q = min(candidates,key=lambda x:x[:2])
            p['receipt'] = dict(book=q['bookmaker'],price=q['odds'][side],observed=q['observed'])
            return True
    except (KeyError,TypeError,ValueError,AttributeError,OverflowError):
        pass
    return False


def replay_receipts(root,now):
    """Receipt-only replay from existing private state; never freeze, reprice or collect."""
    folder = root/NAME
    path, source = folder/'winners.json',folder/'forecasts.json'
    if not path.exists() or not source.exists():
        return 0
    picks,forecasts = load(path),load(source)
    if not isinstance(picks,dict) or not isinstance(forecasts,dict):
        raise ValueError('invalid receipt ledger')
    added = 0
    for i,p in picks.items():
        forecast = forecasts.get(i)
        if isinstance(forecast,dict) and matching_forecast(p,forecast):
            added += receipt(p,forecast.get('quotes',[]),now)
    if added:
        save(path,picks)
    return added


def report(picks,cards,now):
    """Rows for the board, with verified results, and the hit rate."""
    items = []
    for i,p in picks.items():
        status,score = outcome(i,p,cards,now)
        items.append(dict(p,status=status,score=score))
    n = sum(p['status'] in ('won','lost') for p in items)
    wins = sum(p['status']=='won' for p in items)
    return dict(n=n,wins=wins,pending=sum(p['status']=='pending' for p in items),hit=wins/n if n else None,
                items=sorted(items,key=lambda p:p['start'],reverse=True))


def update(root,now,eligible_ids=None):
    folder = root/NAME
    path = folder/'winners.json'
    forecasts,cards = load(folder/'forecasts.json'),load(root/'official.json')
    # LOCKS keep their odds-independent model; only the official schedule
    # coverage of the current production refresh limits new issuance.
    available = forecasts if eligible_ids is None else {i:p for i,p in forecasts.items() if i in eligible_ids}
    issued = lambda name:{i:p for b in (load(folder/name) if (folder/name).exists() else []) for i,p in b['picks'].items()}
    top = issued('daily150.json')
    picks = freeze(load(path) if path.exists() else {},available,cards,now,
                   lambda rows:v5.predict(root,rows,now),lambda rows:unlinked(root,rows,cards,now),top)
    low = issued('rule-140.json')
    if eligible_ids is not None:
        low = {i:p for i,p in low.items() if i in eligible_ids}
    add_low(picks,low,top,cards,now)
    for i,p in picks.items():
        if i in forecasts and matching_forecast(p,forecasts[i]):
            books(p,forecasts[i]['quotes'],now)
            receipt(p,forecasts[i]['quotes'],now)
    save(path,picks)
    # The first picks, before the switch, were made by V3 and carry no model.
    for name in ('elite-v3-01',v5.VERSION):
        part = {i:p for i,p in picks.items() if p.get('model','elite-v3-01')==name}
        print('Winner predictions',name,{k:v for k,v in report(part,cards,now).items() if k!='items'})


if __name__=='__main__':
    update(Path('state/elite'),timestamp())
