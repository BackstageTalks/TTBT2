"""Elite V8 shadow: trees retrained to December 2026, V5 ratings and the bookmaker price.

The trees see the 20 inputs of V3, the four inputs of V5 and joint ratings from the points of every set.
Private comparison on identical fixtures and prices. It never issues a pick, changes another
forecast or calls Pulse. Inference needs only the standard library; training is in ttbt_elite_v8_train.py.
"""
from collections import defaultdict
from datetime import timedelta
from math import log
from pathlib import Path
import ttbt_elite_v5 as v5
from ttbt import LAG,Match,logistic,parse_time
from ttbt_elite_v4 import NEVER,candidates,results
from ttbt_ledger import load
from ttbt_pulse_daily import timestamp
from ttbt_rich import NAME,save
from ttbt_v3 import rows

VERSION = 'elite-v8-01'
MODEL = Path(__file__).with_name('reports')/(VERSION+'.json')
POINT_RIDGE = .5
SLOW = 20      # V3 inputs without the same-day ones


def totals(scores,a,b):
    """Points of both players, or None unless the sets agree with the result."""
    if sum(x>y for x,y in scores)!=a or sum(y>x for x,y in scores)!=b:
        return None
    return sum(x for x,_ in scores),sum(y for _,y in scores)


def points_ready(start,end):
    return start+timedelta(hours=1)<=end


def point_weights(played,detail,day,half_life):
    won = defaultdict(float)
    end = v5.midnight(day)
    for m,start in played:
        if not points_ready(start,end):
            continue
        t = totals(detail[m.identity][1],m.sets_a,m.sets_b)
        if t:
            w = .5**((end-start).total_seconds()/86400/half_life)
            won[m.a,m.b] += t[0]*w
            won[m.b,m.a] += t[1]*w
    return won


def slow(history,detail,received,targets,now):
    """V3 inputs of the targets. Finals count from the second day after the match, as in V3."""
    detail,received = dict(detail),dict(received)
    query = []
    for i,p in targets.items():
        start = parse_time(p['start'])
        query.append(Match(i,start.date(),*p['ids'],0,0,None,None))
        detail[i],received[i] = (start,[]),NEVER
    sample = [m for m in history if m.day<=now.date()-LAG]+query
    return {m.identity:x[:SLOW] for m,x,_,_ in rows(sorted(sample,key=lambda m:m.day),detail,received=received)
            if m.identity in targets}


def inputs(root,targets,now):
    """27 inputs per fixture: V3, V5, then point ratings. Fixtures V3 cannot rate are left out."""
    history,detail,received = results(root,now)
    base = slow(history,detail,received,targets,now)
    rated = v5.inputs(root,targets,now)
    out,tables = {},{}
    for i,x in base.items():
        day = parse_time(targets[i]['start']).date()
        if day not in tables:
            played = [(m,detail[m.identity][0]) for m in history if m.day<day and received[m.identity]<=now]
            tables[day] = [v5.ratings(point_weights(played,detail,day,h),POINT_RIDGE) for h in v5.HALF_LIVES]
        a,b = targets[i]['ids']
        out[i] = [*x,*rated[i],*[t.get(a,0.)-t.get(b,0.) for t in tables[day]]]
    return out


def tree(x,trees):
    """Probability from the trees, averaged over both orders of the players."""
    def side(sign):
        total = 0.
        for nodes in trees:
            n = nodes[0]
            while len(n)==4:
                n = nodes[n[2] if sign*x[n[0]]<=n[1] else n[3]]
            total += n[0]
        return logistic(total)
    return (1+side(1)-side(-1))/2


def infer(x,odds,model):
    p = tree(x,model['trees'])
    z = [*x[SLOW:SLOW+4],log(p/(1-p)),log(odds[1]/odds[0])]
    return logistic(sum(w*v for w,v in zip(model['weights'],z,strict=True)))


def score(prior,others,cards):
    """V8 against V7 and the price, only where both models used the same price."""
    both = {i:dict(others[i],v8_a=p['v8_a']) for i,p in prior.items()
            if i in others and others[i].get('v7_a') is not None
            and all(others[i][k]==p[k] for k in ('start','ids','odds'))}
    return dict(v5.score_priced(both,cards,'v8','v7'),issued=len(prior))


def shadow(root,now):
    folder = root/VERSION
    path = folder/'shadow.json'
    prior = load(path) if path.exists() else {}
    cards = load(root/'official.json')
    found = candidates(load(root/NAME/'forecasts.json'),cards,prior,now)
    rated = inputs(root,found,now) if found else {}
    model = load(MODEL)
    issued = timestamp()
    for i,x in rated.items():
        p = found[i]
        if parse_time(p['start'])<=issued:
            continue
        q = p['quote']
        prior[i] = dict(start=p['start'],ids=p['ids'],players=p['players'],v8_a=infer(x,q['odds'],model),
                        odds=q['odds'],bookmaker=q['bookmaker'],observed=q['observed'],issued=issued.isoformat())
    folder.mkdir(exist_ok=True)
    save(path,prior)
    other = root/v5.VERSION/'shadow.json'
    report = score(prior,load(other) if other.exists() else {},cards)
    save(folder/'score.json',report)
    print('V8 shadow new',len(rated),report)


if __name__=='__main__':
    shadow(Path('state/elite'),timestamp())
