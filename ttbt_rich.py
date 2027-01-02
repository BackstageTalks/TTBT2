"""Winner-only shadow. Never publishes a pick or calls Pulse."""
from datetime import timedelta
from pathlib import Path
import json
from ttbt import Match,Metrics,parse_time,LAG
from ttbt_v2 import finals
from ttbt_v3 import rows
from ttbt_elite_model import infer
from ttbt_rich_import import NAME,scores,key
from ttbt_ledger import load
from ttbt_pulse_daily import timestamp

ROOT = Path('state/elite')


def price_lead(book=None):
    """Minimum remaining seconds for a price; only the named Fortuna collector differs."""
    return timedelta(seconds=120 if book in ('fortuna', 'Fortuna SK') else 300)


def fresh_frozen_forecasts(cards, forecasts, now, observed_since=None, book=None):
    """IDs with a verified, current official schedule and immutable pre-match forecast.

    This is only a paid-request preflight, not a TOP or LOCKS selection rule.
    A blank or stale official schedule must not spend a bookmaker request.
    """
    ready = set()
    for uid, p in forecasts.items():
        r = cards.get(uid)
        if not r or r[0] != uid or r[7] != 'scheduled' or r[1] != p['start'] or r[8:10] != p['ids'] or r[8] == r[9]:
            continue
        start, seen, issued = map(parse_time, (r[1], r[10], p['issued']))
        if (now-timedelta(hours=2) <= seen <= now
                and (observed_since is None or observed_since <= seen)
                and issued <= now
                and now+price_lead(book) < start <= now+timedelta(days=1)):
            ready.add(uid)
    return ready


def predict(root,now,audit=False):
    folder = root/NAME
    archive = load(folder/'history.json')
    cards,t,d = [load(root/(n+'.json')) for n in ('official','points','margins')]
    owned = finals(cards,now)
    ids = {m.identity for m in owned}
    seen = {key(cards[i]) for i in ids}
    extra = [m for m in finals(archive['cards'],now) if key(archive['cards'][m.identity]) not in seen]
    detail = {i:(parse_time(cards[i][1]),scores(cards[i],t.get(i),d.get(i))) for i in ids}
    for m in extra:
        i = m.identity
        detail[i] = parse_time(archive['cards'][i][1]),archive['scores'].get(i,[])
    model = load(Path('reports/elite-v3-01.json'))
    history = sorted(owned+extra,key=lambda m:m.day)
    if audit:
        paired = set()
        for sample in (owned,history):
            common = Metrics()
            metric = Metrics()
            for m,x,_,_ in rows(sample,detail):
                if m.identity in ids:
                    prob = infer(x,model)
                    metric.add(prob,m.y)
                    if sample is owned:
                        paired.add(m.identity)
                    if m.identity in paired:
                        common.add(prob,m.y)
            print("paired",common.summary())
            print(metric.summary())
        return
    path = folder/'forecasts.json'
    prior = load(path) if path.exists() else {}
    upcoming = {}
    for i,r in cards.items():
        start,seen_at = parse_time(r[1]),parse_time(r[10])
        if (i not in prior and r[7]=='scheduled' and r[8]!=r[9] and
            now-timedelta(hours=2)<=seen_at<=now and now+timedelta(minutes=5)<start<=now+timedelta(days=1)):
            upcoming[i] = Match(i,start.date(),*r[8:10],0,0,None,None)
            detail[i] = start,[]
    # Query rows cannot enter D-2 history in a 24h horizon.
    sample = [m for m in history if m.day<=now.date()-LAG]+sorted(upcoming.values(),key=lambda m:m.day)
    batch = {}
    if upcoming:
        for m,x,_,_ in rows(sample,detail):
            i = m.identity
            if i in upcoming:
                r = cards[i]
                batch[i] = dict(start=r[1],ids=r[8:10],players=r[2:4],match_a=infer(x,model),
                                observed=r[10],quotes=[])
    issued = timestamp()
    for i,p in batch.items():
        if parse_time(p['start'])>issued+timedelta(minutes=5):
            prior[i] = dict(p,issued=issued.isoformat(),model="elite-v3-01")
    metric = Metrics()
    for i,p in prior.items():
        r = cards.get(i)
        if i in ids and p['start']==r[1] and p['ids']==r[8:10]:
            metric.add(p['match_a'],int(r[4]>r[5]))
    report = dict(issued=len(prior),priced=sum(bool(p['quotes']) for p in prior.values()),score=metric.summary())
    print(report)
    save(path,prior)
    save(folder/'score.json',report)


def save(path,data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding='utf8')
    temp.replace(path)


def quotes(root,now,receipt=None,fixtures=None,validate=None,book='Niké SK',scope=None):
    from ttbt_nike import pair
    from ttbt_elite_live import link
    path = root/NAME/'forecasts.json'
    if not path.exists():
        return
    prior,cards = load(path),load(root/'official.json')
    # Filter after matching, on the full index: a smaller one could hide an ambiguous pair.
    pricing_book = 'Fortuna SK' if fixtures is not None and receipt is None and book=='Fortuna SK' else None
    allowed = fresh_frozen_forecasts(cards,prior,now,book=pricing_book) & set(scope) if scope is not None else None
    def add(i,ids,start,odds,book,seen,url):
        p = prior.get(i)
        if (allowed is not None and i not in allowed or not p or set(ids)!=set(p['ids']) or start!=p['start'] or
            not parse_time(p['issued'])<=parse_time(seen)<=now<parse_time(start)):
            return
        q = dict(provider='Pulse',bookmaker=book,observed=seen,source=url,
                 odds=odds if ids==p['ids'] else odds[::-1])
        if q not in p['quotes']:
            p['quotes'].append(q)
    if receipt:
        extra = dict(validate=validate) if validate else {}
        found = pair(receipt,cards,prior,now,scope=allowed,book=book,coverage_root=root,**extra)
        print(book,found['counts'])
        for i,q in found['board'].items():
            add(i,q['ids'],q['start'],q['ordered_odds'],book,q['observed'],q['source'])
    if fixtures:
        links = link(cards,fixtures,now)
        for f in fixtures:
            ref = links.get(f[0])
            if ref and f[10]=='Fortuna SK':
                add(ref['official_event'],ref['ids'],f[3],list(map(float,f[6:8])),f[10],f[11],f[9])
    save(path,prior)
    report = load(path.parent/'score.json')
    report['priced'] = sum(bool(p['quotes']) for p in prior.values())
    save(path.parent/'score.json',report)


if __name__=='__main__':
    predict(ROOT,timestamp())


def capture_shadow(root,failures,**kwargs):
    for attempt in range(2):
        try:
            quotes(root,timestamp(),**kwargs)
            return
        except (OSError,ValueError,KeyError,TypeError) as error:
            print('Shadow quote error',type(error).__name__)
    failures.append('rich-shadow')
