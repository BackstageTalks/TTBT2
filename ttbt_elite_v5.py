"""Elite V5, V6 and V7 shadows: one joint rating of all players from sets, refitted for every match day.

V6 adds the bookmaker price stored with the V5 forecast to the same four inputs, V7 also V3.

Private comparison with V3 on identical fixtures and prices. It never issues a pick,
changes a V3 forecast or calls Pulse. Inference needs only the standard library.
"""
import json
import sys
from collections import defaultdict
from datetime import datetime,time,timedelta
from math import log,sqrt
from pathlib import Path
from ttbt import UTC,Metrics,logistic,parse_time
from ttbt_elite_v4 import candidates,results
from ttbt_ledger import load
from ttbt_links import unlinked
from ttbt_pulse_daily import timestamp
from ttbt_rich import NAME,save
from ttbt_top5 import LOW,RULE,qualifies

VERSION = 'elite-v5-01'
MODEL = Path(__file__).with_name('reports')/(VERSION+'.json')
PRICED = MODEL.with_name('elite-v6-01.json')
JOINT = MODEL.with_name('elite-v7-01.json')
HALF_LIVES = (20,45,90)    # days
RIDGE = .03
REVIEW = 100       # settled V5 picks before any decision
REVIEW_PRICED = 2500   # settled V6 or V7 forecasts, their picks are too rare to judge


def midnight(day):
    return datetime.combine(day,time(),UTC)


def weights(played,day,half_life):
    """Decayed sets won by one player against another, as of the start of the match day."""
    won = defaultdict(float)
    end = midnight(day)
    for m,start in played:
        w = .5**((end-start).total_seconds()/86400/half_life)
        won[m.a,m.b] += m.sets_a*w
        won[m.b,m.a] += m.sets_b*w
    return won


def solve(A,g):
    """Cholesky solution for a symmetric positive definite matrix given by its lower rows."""
    L = []
    y = []
    for i,row in enumerate(A):
        r = []
        for j in range(i):
            r.append((row[j]-sum(map(float.__mul__,r,L[j])))/L[j][j])
        r.append(sqrt(row[i]-sum(v*v for v in r)))
        L.append(r)
        y.append((g[i]-sum(map(float.__mul__,r,y)))/r[i])
    for i in reversed(range(len(y))):
        y[i] /= L[i][i]
        for j in range(i):
            y[j] -= L[i][j]*y[i]
    return y


def ratings(won,ridge=RIDGE):
    """Ridge Bradley-Terry log strengths, by damped Newton steps."""
    names = sorted({p for pair in won for p in pair})
    index = {p:i for i,p in enumerate(names)}
    pairs = [(index[a],index[b],w,won.get((b,a),0.)) for (a,b),w in won.items() if index[a]>index[b]]
    r = [0.]*len(names)
    for _ in range(60):
        g = [-ridge*v for v in r]
        A = [[0.]*i+[ridge] for i in range(len(names))]
        for i,j,w,l in pairs:
            p = logistic(r[i]-r[j])
            d,h = w-(w+l)*p,(w+l)*p*(1-p)
            g[i] += d
            g[j] -= d
            A[i][i] += h
            A[j][j] += h
            A[i][j] -= h
        step = solve(A,g)
        size = max(map(abs,step),default=0.)
        r = [v+s*min(1.,1/max(size,1e-12)) for v,s in zip(r,step)]
        if size<1e-3:
            return dict(zip(names,r))
    raise ValueError('ratings did not converge')


def meetings(played):
    pairs = defaultdict(list)
    for m,_ in played:
        pairs[m.a,m.b].append(2*m.y-1)
        pairs[m.b,m.a].append(1-2*m.y)
    return pairs


def balance(pairs,a,b):
    h = pairs[a,b][-10:]
    return sum(h)/(5+len(h))


def features(tables,pairs,a,b):
    return [*[t.get(a,0.)-t.get(b,0.) for t in tables],balance(pairs,a,b)]


def infer(x,model):
    return logistic(sum(w*v for w,v in zip(model['weights'],x,strict=True)))


def history(root,now):
    matches,detail,received = results(root,now)
    return sorted([(m,detail[m.identity][0],received[m.identity]) for m in matches],key=lambda t:(t[1],t[0].identity))


def inputs(root,targets,now):
    """Four V5 inputs per fixture, from earlier UTC days received by now."""
    past = history(root,now)
    days = defaultdict(list)
    for i,p in targets.items():
        days[parse_time(p['start']).date()].append(i)
    out = {}
    for day,ids in days.items():
        played = [(m,t) for m,t,seen in past if m.day<day and seen<=now]
        tables = [ratings(weights(played,day,h)) for h in HALF_LIVES]
        pairs = meetings(played)
        for i in ids:
            out[i] = features(tables,pairs,*targets[i]['ids'])
    return out


def predict(root,targets,now):
    """Probability of the first listed player."""
    model = load(MODEL)
    return {i:infer(x,model) for i,x in inputs(root,targets,now).items()}


def with_price(x,odds,model):
    return infer([*x,log(odds[1]/odds[0])],model)


def joint(v3,x,odds,model):
    v3 = min(max(v3,1e-6),1-1e-6)
    return with_price([log(v3/(1-v3)),*x],odds,model)


def choice(probability,odds):
    """Side of a pick at odds from 1.40, or None. The comparison of models keeps the floor it started with."""
    side = int(probability<.5)
    return side if qualifies(LOW,max(probability,1-probability),odds,side) else None


def score(prior,cards):
    names = ('v3','v5')
    metrics = {k:Metrics() for k in (*names,'market')}
    picks = {k:[] for k in (*names,'v3_unlinked','v5_unlinked')}
    for i,p in prior.items():
        r = cards.get(i)
        if not r or r[7]!='final' or r[1]!=p['start'] or r[8:10]!=p['ids']:
            continue
        y,odds = int(r[4]>r[5]),p['odds']
        for name,q in (('v3',p['v3_a']),('v5',p['v5_a']),('market',odds[1]/sum(odds))):
            metrics[name].add(q,y)
        for name in names:
            side = choice(p[name+'_a'],odds)
            if side is not None:
                profit = odds[side]-1 if (side==0)==bool(y) else -1
                picks[name].append(profit)
                if not p['linked']:
                    picks[name+'_unlinked'].append(profit)
    report = dict(version=VERSION,issued=len(prior),review_after=REVIEW,
                  paired={k:m.summary() for k,m in metrics.items()},
                  picks={k:dict(n=len(v),hit=sum(x>0 for x in v)/len(v) if v else None,
                                roi=sum(v)/len(v) if v else None) for k,v in picks.items()})
    v3,v5 = report['paired']['v3'],report['paired']['v5']
    a,b = report['picks']['v3'],report['picks']['v5']
    report['passed'] = (None if b['n']<REVIEW or not a['n'] else
                        v5['logloss']<v3['logloss'] and v5['brier']<v3['brier'] and b['roi']>=a['roi'])
    report['v6'] = score_priced(prior,cards,'v6','v5')
    report['v7'] = score_priced(prior,cards,'v7','v6')
    return report


def score_priced(prior,cards,own,rival):
    """A model with the price against the simpler one and the price itself. Beating the price is the point, by more than chance."""
    metrics = {k:Metrics() for k in (rival,own,'market')}
    picks,gain = [],[]
    for i,p in prior.items():
        r = cards.get(i)
        mine = p.get(own+'_a')
        if mine is None or not r or r[7]!='final' or r[1]!=p['start'] or r[8:10]!=p['ids']:
            continue
        y,odds = int(r[4]>r[5]),p['odds']
        q = odds[1]/sum(odds)
        for name,value in ((rival,p[rival+'_a']),(own,mine),('market',q)):
            metrics[name].add(value,y)
        gain.append(log(mine/q) if y else log((1-mine)/(1-q)))
        side = choice(mine,odds)
        if side is not None:
            picks.append(odds[side]-1 if (side==0)==bool(y) else -1)
    paired = {k:m.summary() for k,m in metrics.items()}
    n = len(gain)
    mean = sum(gain)/n if n else None
    error = sqrt(sum((g-mean)**2 for g in gain))/n if n else None
    return dict(version=f'elite-{own}-01',review_after=REVIEW_PRICED,paired=paired,
                gain_on_price=dict(mean=mean,standard_error=error),
                picks=dict(n=len(picks),hit=sum(x>0 for x in picks)/len(picks) if picks else None,
                           roi=sum(picks)/len(picks) if picks else None),
                passed=None if n<REVIEW_PRICED else mean>2*error and all(paired[own][m]<paired[k][m]
                       for k in (rival,'market') for m in ('logloss','brier')))


def shadow(root,now):
    folder = root/VERSION
    path = folder/'shadow.json'
    prior = load(path) if path.exists() else {}
    cards = load(root/'official.json')
    found = candidates(load(root/NAME/'forecasts.json'),cards,prior,now)
    rated = inputs(root,found,now) if found else {}
    model,priced,both = load(MODEL),load(PRICED),load(JOINT)
    apart = unlinked(root,found,cards,now)
    issued = timestamp()
    for i,x in rated.items():
        p = found[i]
        if parse_time(p['start'])<=issued:
            continue
        prior[i] = dict(start=p['start'],ids=p['ids'],players=p['players'],v3_a=p['match_a'],v5_a=infer(x,model),
                        v6_a=with_price(x,p['quote']['odds'],priced),
                        v7_a=joint(p['match_a'],x,p['quote']['odds'],both),
                        linked=i not in apart,odds=p['quote']['odds'],bookmaker=p['quote']['bookmaker'],
                        observed=p['quote']['observed'],issued=issued.isoformat())
    folder.mkdir(exist_ok=True)
    save(path,prior)
    report = score(prior,cards)
    save(folder/'score.json',report)
    print('V5, V6 and V7 shadow new',len(rated),report)


def train(root):
    """Fit four weights to October, test once on November onwards, then refit on everything."""
    import numpy as np
    from datetime import date
    now = timestamp()
    past = history(root,now)
    names = sorted({p for m,_,_ in past for p in (m.a,m.b)})
    index = {p:i for i,p in enumerate(names)}
    counts = defaultdict(int)
    byday = defaultdict(list)
    for m,t,_ in past:
        byday[m.day].append((m,t))

    def fast(won,r):
        W = np.zeros((len(names),len(names)))
        for (a,b),w in won.items():
            W[index[a],index[b]] = w
        N = W+W.T
        for _ in range(60):
            p = 1/(1+np.exp(r[None]-r[:,None]))
            H = -N*p*(1-p)
            H[np.diag_indices(len(r))] += RIDGE-H.sum(1)
            step = np.linalg.solve(H,(W-N*p).sum(1)-RIDGE*r)
            size = abs(step).max()
            r = r+step*min(1,1/max(size,1e-12))
            if size<1e-3:
                return r
        raise ValueError('ratings did not converge')

    A,B,END = date(2026,7,8),date(2026,11,1),date(2027,1,1)
    decayed = {h:defaultdict(float) for h in HALF_LIVES}
    start = {h:np.zeros(len(names)) for h in HALF_LIVES}
    pairs,late,sample,previous = defaultdict(list),[],[],None
    for day in sorted(byday):
        # Archive receipt times are later than the matches: assume start plus one hour.
        end = midnight(day)
        ready = [(m,t) for m,t in late if t+timedelta(hours=1)<=end]
        late = [(m,t) for m,t in late if t+timedelta(hours=1)>end]
        for h,won in decayed.items():
            if previous:
                f = .5**((day-previous).days/h)
                for k in won:
                    won[k] *= f
            for k,w in weights(ready,day,h).items():
                won[k] += w
        previous = day
        for k,v in meetings(ready).items():
            pairs[k] += v
        for m,_ in ready:
            counts[m.a] += 1
            counts[m.b] += 1
        if day>=A:
            tables = []
            for h,won in decayed.items():
                start[h] = fast(won,start[h])
                tables.append(dict(zip(names,start[h].tolist())))
            for m,_ in byday[day]:
                if min(counts[m.a],counts[m.b])>=15:
                    sample.append((m,features(tables,pairs,m.a,m.b)))
        late += byday[day]
    # The deployed solver must agree with the one used here.
    exact = ratings(decayed[45])
    r = fast(decayed[45],np.zeros(len(names)))
    assert max(abs(v-r[index[p]]) for p,v in exact.items())<1e-3

    def fit(rows):
        X = np.array([x for _,x in rows])
        y = np.array([m.y for m,_ in rows])
        w = np.zeros(X.shape[1])
        for _ in range(15):
            p = 1/(1+np.exp(-X@w))
            w += np.linalg.solve((X.T*(p*(1-p)))@X+10*np.eye(len(w)),X.T@(y-p)-10*w)
        return dict(weights=w.tolist())

    chosen = fit([v for v in sample if v[0].day<B-timedelta(days=1)])
    test = {}
    for label,lo,hi in (('2026-11',B,date(2026,12,1)),('2026-12',date(2026,12,1),END)):
        met,sure = Metrics(),[]
        for m,x in sample:
            if lo<=m.day<hi:
                p = infer(x,chosen)
                met.add(p,m.y)
                if max(p,1-p)>=RULE['probability']:
                    sure.append((max(p,1-p),(p>.5)==bool(m.y)))
        test[label] = dict(met.summary(),sure=dict(n=len(sure),forecast=sum(p for p,_ in sure)/len(sure),
                                                   hit=sum(h for _,h in sure)/len(sure)))
    MODEL.write_text(json.dumps(dict(version=VERSION,trained=[str(A),str(max(byday))],
        half_lives=HALF_LIVES,ridge=RIDGE,**fit(sample),
        report=dict(as_of=now.isoformat(),matches=len(past),tested_weights=chosen['weights'],test=test)),indent=1),encoding='utf8')
    print(MODEL.read_text())


if __name__=='__main__':
    if '--train' in sys.argv:
        train(Path(sys.argv[-1]))
    else:
        shadow(Path('state/elite'),timestamp())
