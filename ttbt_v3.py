"""Elite winner research. Archive timestamps are starts, not completion times."""
import csv
import hashlib
import json
from collections import defaultdict, deque
from datetime import datetime, timedelta
from math import exp, log, pi, sqrt
from pathlib import Path
from ttbt import player, read_history, Metrics, logistic, LAG, parse_time
from ttbt_v2 import replay_v2, predict, finals

INIT = (0.,350/173.7178,.06)


def g(rd):
    return 1/sqrt(1+3*rd**2/pi**2)


def update(prior, games, tau=.5):
    """Glicko-2 in internal units. One simultaneous rating period per UTC day."""
    mu,rd,sigma = prior
    info = residual = 0.
    for opp,dev,y in games:
        weight = g(dev)
        p = logistic(weight*(mu-opp))
        info += weight**2*p*(1-p)
        residual += weight*(y-p)
    v = 1/info
    delta = v*residual
    a = log(sigma**2)
    def f(x):
        t = exp(x)
        return t*(delta**2-rd**2-v-t)/(2*(rd**2+v+t)**2)-(x-a)/tau**2
    lo,hi = a-1,a+1
    while f(lo)<0:
        lo -= 1
    while f(hi)>0:
        hi += 1
    for _ in range(35):
        mid = (lo+hi)/2
        if f(mid)>0:
            lo = mid
        else:
            hi = mid
    vol = exp(mid/2)
    dev = 1/sqrt(1/(rd**2+vol**2)+info)
    return mu+dev**2*residual,dev,vol


def point_stats(scores,a,b):
    if not scores or len(scores)!=a+b or sum(i>j for i,j in scores)!=a:
        return None
    if any(min(i,j)<0 or max(i,j)!=max(11,min(i,j)+2) for i,j in scores):
        return None
    if (scores[-1][0]>scores[-1][1])!=(a>b):
        return None
    diff = [i-j for i,j in scores]
    return (sum(diff)/sum(i+j for i,j in scores),diff[0],
            sum((1 if d>0 else -1) for d in diff if abs(d)==2),
            diff[-1] if len(diff)==5 else 0)


def archive(paths):
    matches,source = read_history(paths,'TT Elite Series')
    detail = {}
    for path in paths:
        with path.open(encoding='utf-8-sig') as file:
            for r in csv.DictReader(file,delimiter=';'):
                try:
                    t = datetime.strptime(r['Event date']+' '+r['Event time (UTC)'],'%d.%m.%Y %H:%M')
                except ValueError:
                    continue
                a,b = player(r['Player 1']),player(r['Player 2'])
                key = json.dumps([r['Tournament'],t.isoformat(),*sorted((a,b))],ensure_ascii=False)
                uid = 'betdone:'+hashlib.sha256(key.encode()).hexdigest()[:24]
                scores = []
                for i in range(1,6):
                    pair = r[f'Set {i}'].strip().split(':')
                    if len(pair)!=2 or not all(v.isdigit() for v in pair):
                        break
                    scores.append(tuple(map(int,pair if a<b else pair[::-1])))
                if uid in detail and detail[uid][1]!=scores:
                    scores = []
                detail[uid] = t,scores
    return matches,detail,source.files


def rows(matches,detail,delay=90,received=None):
    history = defaultdict(lambda:deque(maxlen=20))
    rating,last = {},{}
    def prior(p,day):
        if p not in last:
            return INIT
        mu,rd,s = rating[p]
        return mu,min(INIT[1],sqrt(rd**2+max(0,(day-last[p]).days-1)*s*s)),s
    def stats(p):
        return [sum(col)/n for n in (5,20) for col in
                zip(*list(history[p])[-n:])] if history[p] else [0]*8
    groups = defaultdict(list)
    points = {}
    for m in sorted(matches,key=lambda m:detail[m.identity][0]):
        groups[m.day].append(m)
        points[m.identity] = point_stats(detail[m.identity][1],m.sets_a,m.sets_b)
    pending = deque(groups)
    base = {m.identity:x for m,x,_ in replay_v2(matches)}
    for day,fixtures in groups.items():
        while pending and pending[0]<=day-LAG:
            d = pending.popleft()
            games = defaultdict(list)
            for m in groups[d]:
                for a,b,y in [(m.a,m.b,m.y),(m.b,m.a,1-m.y)]:
                    games[a].append((*prior(b,d)[:2],y))
                    if points[m.identity]:
                        history[a].append([v*(1 if a==m.a else -1) for v in points[m.identity]])
            for p,results in games.items():
                rating[p] = update(prior(p,d),results)
                last[p] = d
        today = defaultdict(list)
        for m in fixtures:
            t = detail[m.identity][0]
            def live(p):
                seen = [(time,w,s,v) for time,w,s,v,at in today[p] if at<=t-timedelta(minutes=5)]
                return [len(seen),sum(w for _,w,_,_ in seen),sum(s for _,_,s,_ in seen),
                        sum(v for _,_,_,v in seen), (t-seen[-1][0]).seconds/60 if seen else 0]
            if m.identity in base:
                u,r,_ = prior(m.a,day)
                v,s,_ = prior(m.b,day)
                x = base[m.identity]+[(u-v)*g(sqrt(r*r+s*s)),r-s]
                x += [a-b for a,b in zip(stats(m.a),stats(m.b))]
                a,b = live(m.a),live(m.b)
                yield m,x+[i-j for i,j in zip(a,b)],bool(a[0]+b[0]),points[m.identity] is not None
            available = received[m.identity] if received is not None else t+timedelta(minutes=delay)
            for p,sign in [(m.a,1),(m.b,-1)]:
                today[p].append((t,sign*(2*m.y-1),sign*(m.sets_a-m.sets_b),
                                 sign*(points[m.identity] or [0])[0],available))


def run():
    import numpy as np
    import catboost as cb
    from ttbt_ledger import load
    from ttbt_pulse_daily import timestamp
    matches,detail,files = archive(sorted(Path('data').glob('tt-elite-series-202[2-5].csv')))
    records = list(rows(matches,detail))
    train = [(m,x) for m,x,_,_ in records if m.day.year<=2023]
    X = np.array([x for m,x in train])
    y = np.array([m.y for m,x in train])
    models = {}
    for k in (10,12,20,25):
        model = cb.CatBoostClassifier(iterations=140,depth=5,learning_rate=.055,
            random_seed=42,thread_count=4,verbose=False,allow_writing_files=False)
        model.fit(np.vstack([X[:,:k],-X[:,:k]]),np.r_[y,1-y])
        models[k] = model
    w = json.loads(Path('reports/v2.json').read_text())['weights']
    def evaluate(sample,market=True):
        metrics = defaultdict(Metrics)
        data = np.array([x for m,x,_,_ in sample])
        probs = {}
        for k,model in models.items():
            a,b = model.predict_proba(data[:,:k])[:,1],model.predict_proba(-data[:,:k])[:,1]
            probs[k] = (1+a-b)/2
        for i,(m,x,live,_) in enumerate(sample):
            for name,p in [('v1',(logistic(x[0])+logistic(x[1]))/2),
                           ('v2',predict(x[:10],w)),('glicko2',logistic(x[10]))]:
                metrics[name].add(p,m.y)
            if market:
                metrics['market'].add(m.odds_b/(m.odds_a+m.odds_b),m.y)
            for k,ps in probs.items():
                metrics[str(k)].add(float(ps[i]),m.y)
                if live:
                    metrics[f'live_subset_{k}'].add(float(ps[i]),m.y)
        return {k:v.summary() for k,v in metrics.items()}
    report = dict(files=files,catboost=cb.__version__,train=len(train),archive=len(matches),
                  valid_points=sum(point_stats(detail[m.identity][1],m.sets_a,m.sets_b) is not None for m in matches))
    for year in (2024,2025):
        report[str(year)] = evaluate([r for r in records if r[0].day.year==year and r[0].odds_a and r[0].odds_b])
        if year==2024:
            report['choice'] = min(['10','12','20','25'],key=lambda k:report['2024'][k]['logloss'])
    root = Path('data/check/elite')
    cards,totals,margins = [load(root/file) for file in ('official.json','points.json','margins.json')]
    now = timestamp()
    owned = finals(cards,now)
    detail,seen = {},{}
    for m in owned:
        uid = m.identity
        seen[uid] = parse_time(cards[uid][10])
        detail[uid] = parse_time(cards[uid][1]),[((t+d)//2,(t-d)//2) for t,d in
            zip(totals.get(uid,[]),margins.get(uid,[])) if (t+d)%2==0]
    report['as_of'] = now.isoformat()
    report['tdb_reconstructed'] = evaluate(list(rows(owned,detail,received=seen)),False)
    Path('reports/v3.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(report['valid_points'],report['choice'])
    for key in ['2025','tdb_reconstructed']:
        print(key,[(k,v['n'],round(v['accuracy'],5),round(v['logloss'],6)) for k,v in report[key].items()])


if __name__=='__main__':
    run()
