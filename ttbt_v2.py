"""Independent Elite V2. Only completed UTC days through D-2."""
from collections import defaultdict, deque
from itertools import groupby
from math import log, exp
from pathlib import Path
import json
from ttbt import Ratings, LAG, Metrics, Match, parse_time

WINDOWS = (3,5,10,20)
MODEL = Path(__file__).with_name('reports')/'v2.json'
FIELDS = ['elo','sets',*[f'form{n}' for n in WINDOWS],'margin20','h2h','load','rest']


class State:
    def __init__(self):
        self.rating = Ratings()
        self.form = defaultdict(lambda: deque(maxlen=20))
        self.pairs = defaultdict(lambda: deque(maxlen=10))
        self.load = defaultdict(int)

    def apply(self, day, rows):
        self.rating.apply(day, rows)
        for m in rows:
            for a,b,sign in [(m.a,m.b,1),(m.b,m.a,-1)]:
                win = sign*(2*m.y-1)
                self.form[a].append((win,sign*(m.sets_a-m.sets_b)))
                self.pairs[a,b].append(win)
                self.load[a,day] += m.sets_a+m.sets_b

    def features(self, a,b,day):
        def stats(p):
            history = list(self.form[p])
            return [*[sum(w for w,_ in history[-n:])/n for n in WINDOWS],
                    sum(s for _,s in history)/60]
        e,s = self.rating.predict(a,b,day)
        h = self.pairs[a,b]
        return [log(e/(1-e)), log(s/(1-s)),
                *[x-y for x,y in zip(stats(a),stats(b))],sum(h)/(5+len(h)),
                (self.load[a,day-LAG]-self.load[b,day-LAG])/20,
                (self.rating.last[b]-self.rating.last[a]).days/90]


def replay_v2(matches):
    state = State()
    queue = deque()
    for day,group in groupby(matches,lambda m:m.day):
        while queue and queue[0][0]<=day-LAG:
            state.apply(*queue.popleft())
        rows = sorted(group,key=lambda m:m.identity)
        for m in rows:
            if state.rating.eligible(m.a,m.b,day):
                yield m,state.features(m.a,m.b,day),state
        queue.append((day,rows))


def predict(x,w):
    return 1/(1+exp(-sum(a*b for a,b in zip(x,w,strict=True))))


def finals(cards,now):
    return sorted([Match(r[0],parse_time(r[1]).date(),*r[8:10],*r[4:6],None,None)
                   for r in cards.values() if r[7]=='final' and r[8]!=r[9]
                   and parse_time(r[1])<parse_time(r[10])<=now],key=lambda m:m.day)


def train():
    import numpy as np
    from ttbt import read_history
    from ttbt_ledger import load
    from ttbt_pulse_daily import timestamp
    matches,source = read_history(sorted(Path('data').glob('tt-elite-series-202[2-5].csv')),'TT Elite Series')
    rows = [(m,x) for m,x,_ in replay_v2(matches)]
    X = np.array([x for m,x in rows if m.day.year<=2023])
    y = np.array([m.y for m,x in rows if m.day.year<=2023])
    models = {}
    for k in (2,7,8,10):
        z = X[:,:k]
        w = np.zeros(k)
        for _ in range(12):
            p = 1/(1+np.exp(-z@w))
            w += np.linalg.solve((z.T*(p*(1-p)))@z+10*np.eye(k),z.T@(y-p)-10*w)
        models[str(k)] = w.tolist()+[0.]*(10-k)

    def evaluate(sample,market):
        metrics = defaultdict(Metrics)
        for m,x in sample:
            if market:
                if not (m.odds_a and m.odds_b):
                    continue
                metrics['market'].add(m.odds_b/(m.odds_a+m.odds_b),m.y)
            e,s = [1/(1+exp(-v)) for v in x[:2]]
            for key,v in dict(elo=e,blend=(e+s)/2,**{k:predict(x,w) for k,w in models.items()}).items():
                metrics[key].add(v,m.y)
        return {k:v.summary() for k,v in metrics.items()}

    valid = evaluate([(m,x) for m,x in rows if m.day.year==2024],True)
    choice = min(models,key=lambda k:valid[k]['logloss'])
    test = evaluate([(m,x) for m,x in rows if m.day.year==2025],True)
    now = timestamp()
    owned = finals(load(Path('data/check/elite/official.json')),now)
    sample = []
    counts = defaultdict(int)
    for m,x,state in replay_v2(owned):
        sample.append((m,x))
        counts['h2h'] += bool(state.pairs[m.a,m.b])
        counts['both20'] += min(state.rating.n[m.a],state.rating.n[m.b])>=20
    report = dict(files=source.files,archive=len(matches),train=len(y),validation=valid,
                  choice=choice,test=test,tdb=len(owned),coverage=dict(counts),
                  snapshot=now.isoformat(),tdb_reconstructed=evaluate(sample,False),
                  fields=FIELDS,weights=models[choice])
    Path('reports/v2.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    print(choice,len(matches),len(y),test,counts,report['tdb_reconstructed'])

def shadow(cards,prior,now):
    from ttbt_independent import prospective
    batch = prospective(cards,prior,now)
    model = json.loads(MODEL.read_text(encoding='utf8'))
    if model['fields'] != FIELDS:
        raise ValueError('V2 feature mismatch')
    state = State()
    for day,group in groupby(finals(cards,now),lambda m:m.day):
        if day<=now.date()-LAG:
            state.apply(day,sorted(group,key=lambda m:m.identity))
    for row in batch.values():
        x = state.features(*row['ids'],parse_time(row['start']).date())
        row.update(v2_a=predict(x,model['weights']),version='elite-v2-01')
    return batch


if __name__=='__main__':
    train()
