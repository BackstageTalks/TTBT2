"""Private OddsPapi research layer: finished results and pre-match prices under their own IDs. Offline only.

Nothing here reads or writes the official results, the forecasts or any issued pick. A match is linked to an
official one only when names, start and score agree with the stored card. Stored rows never change: the same
row again is ignored, a different one stops the whole import before anything is saved. Everything is in one file,
replaced at once under a lock. A match without a link is a source row, not a new official match.
"""
import fcntl
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

from ttbt import parse_time
from ttbt_rich import save

LEAGUES = {36377:'TT Elite Series',36349:'Czech Liga Pro',32129:'TT Cup'}
FAMILIES = {'Winner':'moneyline','Total Points':'totals-points','Point Handicap':'spreads-points'}
CATALOGUE = Path(__file__).with_name('reports')/'papi-tt-markets.json'
CATALOGUE_SHA = '5dd005f18941f474fb170ca98fc0f0e4c661bb16aef4708896fa3c00a491a16d'
NEAR = timedelta(seconds=120)
MARGIN = .25     # a wider two-sided price is not one market
PARTS = ('results','quotes','links')
PROVENANCE = ('source','source_hashes','archive_commit','pinned_tdb_state')
digest = lambda raw:hashlib.sha256(raw).hexdigest()


def markets():
    """Full-match markets of the agreed catalogue: ID to family, line and the order of its two outcomes."""
    raw = CATALOGUE.read_bytes()
    if digest(raw)!=CATALOGUE_SHA:
        raise ValueError('market catalogue changed')
    return {str(m['marketId']):(m['marketName'],m['handicap'],[o['outcomeId'] for o in m['outcomes']]) for m in json.loads(raw)
            if FAMILIES.get(m['marketName'])==m['marketType'] and m['period']=='result' and m['sportId']==25
            and not m['playerProp'] and len(m['outcomes'])==2}


def legal(sets,result):
    """Best of five: every set legal, the last one won by the winner, the count equal to the result."""
    won = [0,0]
    for a,b in sets:
        if any(type(x) is not int or x<0 for x in (a,b)) or max(won)==3:
            return False
        high,low = max(a,b),min(a,b)
        if high<11 or high-low<2 or (high>11 and high-low!=2):
            return False
        won[a<b] += 1
    return max(won)==3 and won==list(result)


def event(row):
    """One finished match in the source's own player order, or ValueError."""
    f,score = row['source_fixture'],row['result']
    home,away = f['participant1Id'],f['participant2Id']
    names = [f['participant1Name'],f['participant2Name']]
    if (f['sportId']!=25 or LEAGUES.get(f['tournamentId'])!=f['tournamentName'] or f['statusId']!=2
            or type(home) is not int or type(away) is not int or home==away or not all(n and n.strip() for n in names)
            or not legal(score['sets'],score['result'])):
        raise ValueError('unproven match '+str(f.get('fixtureId')))
    return 'papi:'+f['fixtureId'],dict(league=f['tournamentName'],start=parse_time(f['startTime']).isoformat(),
        began=parse_time(f['trueStartTime']).isoformat() if f.get('trueStartTime') else None,
        ids=[f'papi:{home}',f'papi:{away}'],players=names,result=list(score['result']),
        sets=[list(s) for s in score['sets']],validation=row['validation'])


def quote_id(match,book,market,line,at):
    if isinstance(line,bool):
        raise ValueError('boolean market line')
    if isinstance(line,float) and line.is_integer():
        line = int(line)
    return '|'.join((match,book,str(market),str(line),at))


def quote(key,match,p,known):
    """A two-sided price seen before the match, with an identity that includes its time."""
    at = parse_time(p['at'])
    price = p['price']
    if not match['began'] or at>=min(parse_time(match['start']),parse_time(match['began'])):
        raise ValueError('price not proven before the start '+key)
    if ('papi:'+p['fixture']!=key or known.get(str(p['marketId']))!=(p['family'],p['line'],p['outcomeIds'])
            or not isinstance(p['book'],str) or not p['book'].strip() or len(price)!=2
            or not all(type(x) in (int,float) and math.isfinite(x) and x>1 for x in price)
            or not 0<=sum(1/x for x in price)-1<=MARGIN):
        raise ValueError('unproven price '+key)
    return (quote_id(key,p['book'],p['marketId'],p['line'],at.isoformat()),
            dict(match=key,book=p['book'],family=p['family'],market=str(p['marketId']),line=p['line'],
                 outcomes=list(p['outcomeIds']),price=list(price),at=at.isoformat()))


def name(text):
    """The words of a full name in any order, or None for initials."""
    words = str(text).casefold().replace(',',' ').replace('-',' ').split()
    return frozenset(words) if len(words)>1 and all(len(w.strip('.'))>1 for w in words) else None


def pairs(cards):
    """Official TT Elite matches by the two full names."""
    found = defaultdict(list)
    for i,c in cards.items():
        a,b = name(c[2]),name(c[3])
        if c[6]==LEAGUES[36377] and a and b and a!=b:
            found[frozenset((a,b))].append(i)
    return found


def set_points(totals,margins):
    """Official points set by set, or None when the two stored lists do not describe legal scores."""
    if not totals or not margins or len(totals)!=len(margins):
        return None
    if any(type(x) is not int for x in (*totals,*margins)) or any((t+m)%2 or t<abs(m) for t,m in zip(totals,margins)):
        return None
    return [[(t+m)//2,(t-m)//2] for t,m in zip(totals,margins)]


def link(match,control,cards,points,found):
    """Official ID and orientation, checked again against the stored card and its set scores."""
    i = control['tdb_id']
    card = cards.get(i)
    a,b = map(name,match['players'])
    near = [k for k in found.get(frozenset((a,b)),[]) if abs(parse_time(cards[k][1])-parse_time(match['start']))<=NEAR]
    if match['league']!=LEAGUES[36377] or not a or not b or a==b or near!=[i] or card[7]!='final' or not points:
        raise ValueError('unproven link '+i)
    swapped = name(card[2])==b
    turn = (lambda x:list(x)[::-1]) if swapped else list
    if (swapped is not control['orientation_swapped'] or turn(match['result'])!=list(card[4:6])
            or not legal(points,card[4:6]) or [turn(s) for s in match['sets']]!=points):
        raise ValueError('unproven link '+i)
    return dict(id=i,swapped=swapped)


def merge(layer,stage,sha,cards,points):
    """A new layer with the rows of the stage added. Raises on any doubt and never edits its input."""
    if stage.get('schema')!=1 or stage.get('stage_only') is not True or not stage.get('rows') or not all(
            stage.get(k) for k in PROVENANCE):
        raise ValueError('unknown stage')
    new = {part:dict(layer.get(part,{})) for part in (*PARTS,'sources')}
    added = Counter({part:0 for part in PARTS})
    known,found = markets(),pairs(cards)
    # Preserve the physical keys and provenance of previously imported layers.
    existing = {}
    for physical,q in new['quotes'].items():
        logical = quote_id(q['match'],q['book'],q['market'],q['line'],q['at'])
        if logical in existing:
            raise ValueError('duplicate stored quote '+logical)
        existing[logical] = physical
    def put(part,key,value):
        if part=='quotes':
            key = existing.get(key,key)
        if key not in new[part]:
            new[part][key] = dict(value,stage=sha)
            added[part] += 1
        elif {k:v for k,v in new[part][key].items() if k!='stage'}!=value:
            raise ValueError(f'conflict in {part}: {key}')
    seen = set()
    for row in stage['rows']:
        key,match = event(row)
        if key in seen:
            raise ValueError('repeated match '+key)
        seen.add(key)
        put('results',key,match)
        for p in row['active_pairs']:
            put('quotes',*quote(key,match,p,known))
        if row.get('exact_tdb_control'):
            i = row['exact_tdb_control']['tdb_id']
            put('links',key,link(match,row['exact_tdb_control'],cards,points.get(i),found))
    if len({v['id'] for v in new['links'].values()})!=len(new['links']):
        raise ValueError('one official match linked twice')
    new['sources'].setdefault(sha,dict({k:stage[k] for k in PROVENANCE},catalogue=CATALOGUE_SHA,rows=len(stage['rows'])))
    return dict(new,schema=1),dict(added)


def update(path,sha,root,folder):
    """Import one stage file whose bytes were agreed in review, as one replacement of layer.json."""
    raw = Path(path).read_bytes()
    if digest(raw)!=sha:
        raise ValueError('stage digest mismatch')
    read = lambda name:json.loads((root/name).read_text(encoding='utf8'))
    cards,totals,margins = map(read,('official.json','points.json','margins.json'))
    points = {i:set_points(totals[i],margins.get(i)) for i in totals}
    folder.mkdir(parents=True,exist_ok=True)
    target = folder/'layer.json'
    with (folder/'layer.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)    # freed by the system even after a crash
        layer = json.loads(target.read_text(encoding='utf8')) if target.exists() else {}
        new,added = merge(layer,json.loads(raw),sha,cards,points)
        if new!=layer:
            save(target,new)
            if json.loads(target.read_text(encoding='utf8'))!=new:
                raise ValueError('layer read back differently')
    print('PAPI layer added',added,'total',{p:len(new[p]) for p in PARTS},'without official link',
          len(new['results'])-len(new['links']))
    return added


if __name__=='__main__':
    update(sys.argv[1],sys.argv[2],Path('state/elite'),Path(sys.argv[3]))
