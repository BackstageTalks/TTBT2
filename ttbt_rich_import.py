"""Private, additive Elite results for the V3 winner shadow only."""
from pathlib import Path
from collections import Counter
import json
from ttbt import parse_time
from ttbt_ledger import load,write_once
from ttbt_v3 import point_stats

NAME = 'elite-rich-v3-01'


def key(r):
    return parse_time(r[1]),*sorted(r[8:10])


def merge(current,extra,source):
    out = dict(extra)
    index = {key(r):r for r in [*current.values(),*extra.values()] if r[7]=='final'}
    counts = Counter()
    for file in ('official','archive'):
        for uid,r in load(source/(file+'.json')).items():
            if r[7]!='final':
                continue
            if (r[0]!=uid or r[6]!='TT Elite Series' or r[8]==r[9] or
                not all(p.startswith('official-elite:') for p in r[8:10]) or
                sorted(r[4:6]) not in ([0,3],[1,3],[2,3]) or parse_time(r[1])>=parse_time(r[10])):
                raise ValueError(uid)
            prev = index.get(key(r))
            if prev:
                if dict(zip(prev[8:10],prev[4:6]))!=dict(zip(r[8:10],r[4:6])):
                    raise ValueError('conflict '+uid)
                counts['matched']+=1
                continue
            if uid in current or uid in out:
                raise ValueError('id collision '+uid)
            index[key(r)] = out[uid] = r
            counts['added']+=1
    return out,dict(counts,total=len(index))


def scores(r,t,d):
    if not t or not d:
        return []
    pairs = [((a+b)//2,(a-b)//2) for a,b in zip(t,d,strict=True) if (a+b)%2==0]
    if not point_stats(pairs,*r[4:6]):
        raise ValueError('bad points '+r[0])
    return pairs


def stage(root,source,commit=False):
    current = load(root/'official.json')
    target = root/NAME/'history.json'
    existing = load(target) if target.exists() else {}
    out,report = merge(current,existing.get('cards',{}),source)
    if report['total']!=56974 or merge(current,out,source)[0]!=out:
        raise ValueError(report)
    detail = dict(existing.get('scores',{}))
    for prefix in ('','archive_'):
        t,d = [load(source/(prefix+n+'.json')) for n in ('points','margins')]
        for uid in out.keys() & t.keys() & d.keys():
            detail.setdefault(uid,scores(out[uid],t[uid],d[uid]))
    print(report,'with points',len(detail),'missing',len(out)-len(detail))
    if commit and report.get('added'):
        if existing:
            raise ValueError('immutable batch')
        target.parent.mkdir(exist_ok=True)
        write_once(target,dict(source='official-elite',cards=out,scores=detail))


if __name__=='__main__':
    import sys
    stage(Path('data/check/elite'),Path('data/claude/data'),'--commit' in sys.argv)
