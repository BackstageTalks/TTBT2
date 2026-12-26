"""Train Elite V8: python ttbt_elite_v8_train.py ARCHIVE_CSV_FOLDER state/elite. Needs NumPy and scikit-learn.

The trees are judged on 2026, which they do not see, then refitted on everything. The six weights that join
them with V5 and the price come from the last 150 priced match days, with trees fitted on earlier months only.
"""
import json
import sys
from collections import defaultdict
from datetime import date,timedelta
from multiprocessing import Pool
from pathlib import Path
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
import ttbt_elite_v5 as v5
import ttbt_elite_v8 as v8
from ttbt import UTC
from ttbt_elite_v4 import results
from ttbt_pulse_daily import timestamp
from ttbt_v3 import archive,rows

START,WINDOW = date(2023,7,1),150
FOLDS = [date(2025,m,1) for m in range(6,13)]+[date(2026,1,1)]


def rate(job):
    """Difference in joint strength before every match, from matches over an hour before that day."""
    games,half_life,ridge = job          # identity, start, day, a, b, won by a, won by b
    names = {p:i for i,p in enumerate(sorted({p for g in games for p in g[3:5]}))}
    W,r,out,late,last = np.zeros((len(names),)*2),np.zeros(len(names)),{},[],None
    byday = defaultdict(list)
    for g in sorted(games,key=lambda g:g[1]):
        byday[g[2]].append(g)
    for day in sorted(byday):
        end = v5.midnight(day)
        W *= .5**((day-last).days/half_life) if last else 1
        last = day
        ready = [g for g in late if g[1]+timedelta(hours=1)<=end]
        late = [g for g in late if g[1]+timedelta(hours=1)>end]+byday[day]
        for _,t,_,a,b,x,y in ready:
            f = .5**((end-t).total_seconds()/86400/half_life)
            W[names[a],names[b]] += x*f
            W[names[b],names[a]] += y*f
        N = W+W.T
        act = np.flatnonzero(N.sum(1)>1e-3)
        if len(act):
            w,q = W[np.ix_(act,act)],r[act]
            M = w+w.T
            for _ in range(80):
                p = 1/(1+np.exp(q[None]-q[:,None]))
                H = -M*p*(1-p)
                H[np.diag_indices(len(q))] += ridge-H.sum(1)
                step = np.linalg.solve(H,(w-M*p).sum(1)-ridge*q)
                size = abs(step).max()
                q = q+step*min(1,1/max(size,1e-12))
                if size<1e-3:
                    break
            else:
                raise ValueError('ratings did not converge')
            r = np.zeros(len(names))
            r[act] = q
        for g in byday[day]:
            out[g[0]] = r[names[g[3]]]-r[names[g[4]]]
    return out


def table(pool,matches,detail,received=None):
    """Inputs, winner and price margin-free odds of every match both players of which have 15 earlier ones."""
    sets = [(m.identity,detail[m.identity][0],m.day,m.a,m.b,m.sets_a,m.sets_b) for m in matches]
    points = [(*g[:5],*(v8.totals(detail[g[0]][1],*g[5:]) or (0,0))) for g in sets]
    jobs = [(g,h,k) for g,k in ((sets,v5.RIDGE),(points,v8.POINT_RIDGE)) for h in v5.HALF_LIVES]
    rated = pool.map(rate,jobs,chunksize=1)
    base = {m.identity:x[:v8.SLOW] for m,x,_,_ in rows(matches,detail,received=received)}
    pairs,count,byday,out = defaultdict(list),defaultdict(int),defaultdict(list),{}
    late = []
    for m in sorted(matches,key=lambda m:detail[m.identity][0]):
        byday[m.day].append(m)
    for day in sorted(byday):
        # As in rate: a match counts from an hour after its start.
        soon = v5.midnight(day)-timedelta(hours=1)
        ready = [m for m in late if detail[m.identity][0]<=soon]
        late = [m for m in late if detail[m.identity][0]>soon]+byday[day]
        for k,v in v5.meetings([(m,None) for m in ready]).items():
            pairs[k] += v
        for m in byday[day]:
            i = m.identity
            if min(count[m.a],count[m.b])>=15 and i in base:
                ok = m.odds_a and m.odds_b and 1.03<1/m.odds_a+1/m.odds_b<1.15
                out[i] = (day.toordinal(),m.y,np.log(m.odds_b/m.odds_a) if ok else np.nan,
                          *base[i],*[r[i] for r in rated[:3]],v5.balance(pairs,m.a,m.b),*[r[i] for r in rated[3:]])
        for m in byday[day]:
            count[m.a] += 1
            count[m.b] += 1
    return out


def fit(job):
    X,y = job
    g = HistGradientBoostingClassifier(max_iter=200,learning_rate=.03,max_leaf_nodes=12,min_samples_leaf=300,
                                       l2_regularization=20,random_state=1,early_stopping=False)
    g.fit(np.r_[X,-X],np.r_[y,1-y])
    return g


def predict(g,X):
    return (g.predict_proba(X)[:,1]+1-g.predict_proba(-X)[:,1])/2


def export(g):
    first = float(g._baseline_prediction.ravel()[0])
    trees = [[[float(n['value'])] if n['is_leaf'] else [int(n['feature_idx']),float(n['num_threshold']),int(n['left']),int(n['right'])]
              for n in stage[0].nodes] for stage in g._predictors]
    return [[[first]],*trees]


def loss(p,y):
    return float(-np.log(np.where(y==1,p,1-p)).mean())


def train(folder,root):
    now = timestamp()
    matches,detail,files = archive(sorted(Path(folder).glob('tt-elite-series-202[2-5].csv')))
    detail = {i:(t.replace(tzinfo=UTC),s) for i,(t,s) in detail.items()}
    recent,known,seen = results(root,now)
    with Pool(6) as pool:
        old = table(pool,matches,detail)
        new = table(pool,recent,known,seen)
        A,B = [np.array(list(t.values()),float) for t in (old,new)]
        A = A[A[:,0]>=START.toordinal()]
        cut = [d.toordinal() for d in FOLDS]
        jobs = [A[A[:,0]<lo-1] for lo in cut[:-1]]+[A,np.r_[A,B]]
        models = pool.map(fit,[(J[:,3:],J[:,1]) for J in jobs],chunksize=1)
    P = np.full(len(A),np.nan)
    for g,lo,hi in zip(models,cut,cut[1:]):
        k = (A[:,0]>=lo)&(A[:,0]<hi)
        P[k] = predict(g,A[k,3:])
    use = np.isfinite(P)&np.isfinite(A[:,2])
    days = np.unique(A[use,0])[-WINDOW:]
    use &= A[:,0]>=days[0]
    Z,y = np.c_[A[use][:,3+v8.SLOW:7+v8.SLOW],np.log(P[use]/(1-P[use])),A[use,2]],A[use,1]
    w = np.zeros(Z.shape[1])
    for _ in range(15):
        q = 1/(1+np.exp(-Z@w))
        w += np.linalg.solve((Z.T*(q*(1-q)))@Z+10*np.eye(len(w)),Z.T@(y-q)-10*w)
    unseen = predict(models[-2],B[:,3:])
    five = json.loads(v5.MODEL.read_text())['weights']
    report = dict(unseen_2026=dict(n=len(B),trees=loss(unseen,B[:,1]),
                                   v5_seen_2026=loss(1/(1+np.exp(-B[:,3+v8.SLOW:7+v8.SLOW]@np.array(five))),B[:,1])))
    model = dict(version=v8.VERSION,half_lives=v5.HALF_LIVES,ridge=[v5.RIDGE,v8.POINT_RIDGE],
                 inputs=['V3 inputs 1-20','rating from sets 20, 45, 90 days','last ten meetings','rating from points 20, 45, 90 days'],
                 weights_of=['rating 20 days','rating 45 days','rating 90 days','last ten meetings','log odds of the trees','log odds of the price'],
                 weights=w.tolist(),trained=dict(trees=len(A)+len(B),until=date.fromordinal(int(B[:,0].max())).isoformat(),
                                                 weights=[date.fromordinal(int(d)).isoformat() for d in (days[0],days[-1])],files=files),
                 report=report,trees=export(models[-1]))
    v8.MODEL.write_text(json.dumps(model,separators=(',',':')))
    k = np.arange(0,len(B),max(1,len(B)//200))
    assert max(abs(v8.tree(x,model['trees'])-p) for x,p in zip(B[k,3:].tolist(),predict(models[-1],B[k,3:])))<1e-9
    print({k:v for k,v in model.items() if k!='trees'},v8.MODEL.stat().st_size)
    return old,new


if __name__=='__main__':
    train(Path(sys.argv[1]),Path(sys.argv[2]))
