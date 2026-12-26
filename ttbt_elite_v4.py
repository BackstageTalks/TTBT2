"""Elite V4 shadow: refit on 2026 results plus same-day results.

Private comparison with V3 on identical fixtures and prices. It never issues a pick,
changes a V3 forecast or calls Pulse. Inference needs only the standard library.
"""
import json
import sys
from collections import defaultdict
from datetime import date,datetime,timedelta
from math import isfinite
from pathlib import Path
from ttbt import LAG,UTC,Match,Metrics,logistic,parse_time
from ttbt_ledger import load
from ttbt_pulse_daily import timestamp
from ttbt_rich_import import NAME,key,scores
from ttbt_top5 import OLD,qualifies
from ttbt_v2 import finals
from ttbt_v3 import rows
from ttbt_rich import save

VERSION = 'elite-v4-01'
MODEL = Path(__file__).with_name('reports')/(VERSION+'.json')
NEVER = datetime.max.replace(tzinfo=UTC)
CUTOFF = timedelta(minutes=5)
FRESH = timedelta(minutes=15)
REVIEW = 300       # settled picks shared by V3 and V4 before any decision


def results(root,now):
    """Official finals plus the verified archive, each match once."""
    cards,t,d = [load(root/(n+'.json')) for n in ('official','points','margins')]
    archive = load(root/NAME/'history.json')
    owned = finals(cards,now)
    seen = {key(cards[m.identity]) for m in owned}
    extra = [m for m in finals(archive['cards'],now) if key(archive['cards'][m.identity]) not in seen]
    detail,received = {},{}
    for m in owned:
        r = cards[m.identity]
        detail[m.identity] = parse_time(r[1]),scores(r,t.get(m.identity),d.get(m.identity))
        received[m.identity] = parse_time(r[10])
    for m in extra:
        r = archive['cards'][m.identity]
        detail[m.identity] = parse_time(r[1]),archive['scores'].get(m.identity,[])
        received[m.identity] = parse_time(r[10])
    return sorted(owned+extra,key=lambda m:m.day),detail,received


def features(matches,detail,received):
    """V3 fields 0-24. Same-day fields 20-24 use only results received before the match."""
    for m,x,_,_ in rows(matches,detail,received=received):
        yield m,x


def infer(x,model):
    return logistic(sum(w*x[i] for i,w in enumerate(model['weights'])))


def predict(root,targets,now):
    """Probability of the first listed player, from results received by now."""
    history,detail,received = results(root,now)
    query = []
    for i,p in targets.items():
        start = parse_time(p['start'])
        query.append(Match(i,start.date(),*p['ids'],0,0,None,None))
        detail[i] = start,[]
        received[i] = NEVER    # an unplayed fixture is never a result
    days = {m.day for m in query}
    # Same-day results count only in the same-day fields, slow fields keep the D-2 rule.
    sample = [m for m in history if m.day<=now.date()-LAG or m.day in days]
    model = load(MODEL)
    return {m.identity:infer(x,model)
            for m,x in features(sorted(sample+query,key=lambda m:m.day),detail,received)
            if m.identity in targets}


def candidates(forecasts,cards,prior,now):
    """Fixtures priced in this run. Both models are frozen once, at the same first price."""
    found = {}
    for i,p in forecasts.items():
        r = cards.get(i)
        if (i in prior or not r or r[7]!='scheduled' or r[1]!=p['start'] or r[8:10]!=p['ids']
                or parse_time(p['start'])<=now+CUTOFF):
            continue
        quotes = [q for q in p['quotes'] if q['provider']=='Pulse'
                  and timedelta(0)<=now-parse_time(q['observed'])<=FRESH
                  and len(q['odds'])==2 and all(isfinite(o) and o>1 for o in q['odds'])]
        if quotes:
            found[i] = dict(p,quote=min(quotes,key=lambda q:(parse_time(q['observed']),q['bookmaker'])))
    return found


def choice(probability,odds):
    """Side of a pick under the comparison filters: 60 % and 1.50, unchanged by the narrower offer, or None."""
    side = int(probability<.5)
    return side if qualifies(OLD,max(probability,1-probability),odds,side) else None


def score(prior,cards):
    metrics = {k:Metrics() for k in ('v3','v4','market')}
    picks = {k:[] for k in ('v3','v4')}
    shared = 0
    for i,p in prior.items():
        r = cards.get(i)
        if not r or r[7]!='final' or r[1]!=p['start'] or r[8:10]!=p['ids']:
            continue
        y,odds = int(r[4]>r[5]),p['odds']
        for name,q in (('v3',p['v3_a']),('v4',p['v4_a']),('market',odds[1]/sum(odds))):
            metrics[name].add(q,y)
        sides = {name:choice(p[name+'_a'],odds) for name in picks}
        for name,side in sides.items():
            if side is not None:
                picks[name].append(odds[side]-1 if (side==0)==bool(y) else -1)
        shared += sides['v3'] is not None and sides['v3']==sides['v4']
    report = dict(version=VERSION,issued=len(prior),shared_picks=shared,review_after=REVIEW,
                  paired={k:m.summary() for k,m in metrics.items()},
                  picks={k:dict(n=len(v),hit=sum(x>0 for x in v)/len(v) if v else None,
                                roi=sum(v)/len(v) if v else None) for k,v in picks.items()})
    v3,v4 = report['paired']['v3'],report['paired']['v4']
    report['passed'] = (None if shared<REVIEW else
                        v4['logloss']<v3['logloss'] and v4['brier']<v3['brier']
                        and report['picks']['v4']['hit']>=report['picks']['v3']['hit'])
    return report


def shadow(root,now):
    folder = root/VERSION
    path = folder/'shadow.json'
    prior = load(path) if path.exists() else {}
    cards = load(root/'official.json')
    found = candidates(load(root/NAME/'forecasts.json'),cards,prior,now)
    probability = predict(root,found,now) if found else {}
    issued = timestamp()
    for i,q in probability.items():
        p = found[i]
        if parse_time(p['start'])<=issued:
            continue
        prior[i] = dict(start=p['start'],ids=p['ids'],players=p['players'],v3_a=p['match_a'],v4_a=q,
                        odds=p['quote']['odds'],bookmaker=p['quote']['bookmaker'],
                        observed=p['quote']['observed'],issued=issued.isoformat())
    folder.mkdir(exist_ok=True)
    save(path,prior)
    report = score(prior,cards)
    save(folder/'score.json',report)
    print('V4 shadow new',len(probability),report)


def train(root):
    """Choose fields on September, test once on October onwards, then refit on everything."""
    import numpy as np
    now = timestamp()
    history,detail,_ = results(root,now)

    def table(minutes):
        delay = timedelta(minutes=minutes)
        return {m.identity:(m,x) for m,x in features(history,detail,{i:t+delay for i,(t,_) in detail.items()})}

    def fit(sample,k):
        X = np.array([x[:k] for _,x in sample])
        y = np.array([m.y for m,_ in sample])
        X,y = np.vstack([X,-X]),np.r_[y,1-y]
        scale = X.std(0)+1e-9
        Z,w = X/scale,np.zeros(k)
        for _ in range(15):
            p = 1/(1+np.exp(-Z@w))
            w += np.linalg.solve((Z.T*(p*(1-p)))@Z+100*np.eye(k),Z.T@(y-p)-100*w)
        return dict(weights=(w/scale).tolist())

    v3_trees = load(Path('reports/elite-v3-01.json'))
    from ttbt_elite_model import infer as v3

    def evaluate(sample,models):
        out = {}
        for name,f in models.items():
            p = np.array([f(x) for _,x in sample])
            y = np.array([m.y for m,_ in sample])
            c,hit,met = np.maximum(p,1-p),(p>.5)==y,Metrics()
            for a,b in zip(p,y):
                met.add(float(a),int(b))
            bins = {}
            for lo,hi in ((.6,.65),(.65,.7),(.7,1)):
                b = (c>=lo)&(c<hi)
                bins[f'{lo}-{hi}'] = dict(n=int(b.sum()),forecast=float(c[b].mean()),hit=float(hit[b].mean()))
            out[name] = dict(met.summary(),bins=bins)
            out[name]['_p'] = p
        return out

    def between(data,lo,hi):
        return [v for v in data.values() if lo<=v[0].day<hi]
    base = table(90)
    A,B,C,END = date(2026,7,15),date(2026,9,1),date(2026,10,1),date(2027,1,1)
    early = {k:fit(between(base,A,B),k) for k in (20,25)}
    valid = evaluate(between(base,B,C),{str(k):(lambda x,m=m:infer(x,m)) for k,m in early.items()})
    k = int(min(valid,key=lambda n:valid[n]['logloss']))
    chosen = fit(between(base,A,C),k)
    report = dict(as_of=now.isoformat(),matches=len(history),choice=k,
                  validation={n:{a:b for a,b in v.items() if a!='_p'} for n,v in valid.items()})
    models = {'v3':lambda x:v3(x,v3_trees),'v4':lambda x:infer(x,chosen)}
    for minutes in (90,240):
        sample = between(base if minutes==90 else table(minutes),C,END)
        test = evaluate(sample,models)
        y = np.array([m.y for m,_ in sample])
        def loss(p):
            return -np.log(np.where(y==1,p,1-p))
        diff = loss(test['v4']['_p'])-loss(test['v3']['_p'])
        order = defaultdict(list)
        for i,(m,_) in enumerate(sample):
            order[m.day].append(i)
        sums = np.array([(diff[i].sum(),len(i)) for i in order.values()])
        rng = np.random.default_rng(1)
        draws = [(lambda s:s[0]/s[1])(sums[rng.integers(0,len(sums),len(sums))].sum(0)) for _ in range(2000)]
        c = {n:np.maximum(test[n]['_p'],1-test[n]['_p']) for n in models}
        n = int((c['v3']>=.6).sum())
        top = {name:float(((test[name]['_p']>.5)==y)[np.argsort(-c[name],kind='stable')[:n]].mean()) for name in models}
        months = {}
        for month in sorted({m.day.month for m,_ in sample}):
            b = np.array([m.day.month==month for m,_ in sample])
            months[str(month)] = {name:dict(
                n=int((b&(c[name]>=.6)).sum()),forecast=float(c[name][b&(c[name]>=.6)].mean()),
                hit=float(((test[name]['_p']>.5)==y)[b&(c[name]>=.6)].mean())) for name in models}
        report[f'test_delay_{minutes}'] = dict(
            {n:{a:b for a,b in v.items() if a!='_p'} for n,v in test.items()},
            logloss_delta=float(diff.mean()),ci95=[float(v) for v in np.percentile(draws,[2.5,97.5])],
            most_confident=dict(n=n,hit=top),at_least_60_by_month=months)
    final = fit(between(base,A,END),k)
    MODEL.write_text(json.dumps(dict(version=VERSION,trained=[str(A),str(max(m.day for m in history))],
                                     **final,report=report),indent=1),encoding='utf8')
    print(json.dumps(report,indent=1))


if __name__=='__main__':
    if '--train' in sys.argv:
        train(Path(sys.argv[-1]))
    else:
        shadow(Path('state/elite'),timestamp())
