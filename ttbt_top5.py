"""Freeze TOP 5% once per new priced cohort, before kickoff. Research only."""
import json
import re
from datetime import datetime,timedelta,timezone
from math import isfinite
from pathlib import Path
from urllib.parse import urlsplit
from ttbt_ledger import load,parse_time,timestamp
from ttbt_links import unlinked
from ttbt_pulse_daily import TZ
from ttbt_rich import NAME,save,price_lead

# Picks on BlinQ from 22 December 2026, chosen on 2024 and checked on 2025 (README).
# From 24 December the floor is 1.50. What the lower floor alone would add goes to the LOCKS card.
RULE = dict(name='p72-m60-o150',probability=.72,market=.60,odds=1.50)
LOW = dict(RULE,name='p72-m60-o140',odds=1.40)
# Private: the 60 % market condition leaves almost nothing above 1.50, this measures a looser one.
WIDE = dict(RULE,name='p72-m50-o150',market=.50)
# Owner-approved public TOP candidate; keep the two private comparators distinct.
PUBLIC_WIDE = dict(WIDE,name='p72-m50-o150-public')
# Final model, owner decision of 28 December 2026: V5 gives the probability of every new public pick.
# Owner trial of the same day: TOP takes picks from 60 %. LOCKS and its picks below 1.50 stay at 72 %.
FINAL = dict(PUBLIC_WIDE,name='p60-m50-o150-v5',probability=.60)
FINAL_LOW = dict(LOW,name='p72-m60-o140-v5')
# Owner decision 29 Dec: restore yesterday's V3/72% TOP only.
RESTORED = dict(PUBLIC_WIDE,name='p72-m50-o150-v3-restored')
V5_SHADOW = dict(FINAL,name='p60-m50-o150-v5-shadow')
PUBLIC_NAMES = (PUBLIC_WIDE['name'],FINAL['name'],RESTORED['name'])
SK_CONTRACT_NAMES = (*PUBLIC_NAMES,V5_SHADOW['name'])    # first verified eligible price, never changed later
# The former public rule. It runs on privately for comparison and stays the V4 shadow filter.
OLD = dict(name='p60-o150',probability=.60,market=0,odds=1.50)
UNLINKED_REVIEW = 50    # settled unlinked picks of the public rule before blocking is judged
REVIEW = 100       # settled picks of the new rule before it is judged
MAX_DAILY = 100    # safety stop only, BlinQ tt_board accepts the same maximum


SWITCH = datetime(2026,12,23,5,tzinfo=timezone.utc)    # comparison starts with the offer of 23 December
FLOOR_SWITCH = datetime(2026,12,24,11,tzinfo=timezone.utc)    # the floor of 1.50
PUBLIC_WIDE_SWITCH = datetime(2026,12,26,5,tzinfo=timezone.utc)  # 06:00 Bratislava, prospective only

FINAL_SWITCH = datetime(2026,12,29,5,tzinfo=timezone.utc)
RESTORE_SWITCH = datetime(2026,12,29,12,15,36,tzinfo=timezone.utc)    # owner decision, prospective only
TIPS_EQUIVALENCE_SWITCH = datetime(2026,12,29,13,19,32,tzinfo=timezone.utc)  # TT owner exception, prospective only


def public_rule(now):
    if now>=RESTORE_SWITCH:
        return RESTORED
    if now>=FINAL_SWITCH:
        return FINAL
    return PUBLIC_WIDE if now>=PUBLIC_WIDE_SWITCH else RULE


def verified_sk_quote(q):
    """Exact SK source contracts and the owner's TT-only Tipsport equivalence.

    Tipsport is accepted from its existing validated Czech Pulse collector
    after the owner decision. Keep the actual bookmaker and .cz provenance;
    this is not a native SK endpoint and no other foreign book is admitted.
    """
    sources = {'Niké SK': ('www.nike.sk','/tipovanie/zapas/'),
               'Fortuna SK': ('www.ifortuna.sk','/stavkovanie/stolny-tenis/')}
    target = sources.get(q.get('bookmaker'))
    if q.get('provider')!='Pulse' or not isinstance(q.get('source'),str):
        return False
    try:
        url = urlsplit(q['source'])
        if q.get('bookmaker')=='Tipsport':
            # Match the exact event slug contract in ttbt_tipsport.validate.
            # Do not accept native-SK claims, inferred URLs or other CZ books.
            return (parse_time(q['observed'])>=TIPS_EQUIVALENCE_SWITCH
                    and url.scheme=='https' and url.netloc=='www.tipsport.cz'
                    and not url.query and not url.fragment
                    and re.fullmatch(r'/kurzy/zapas/[a-z0-9-]+/[1-9]\d+',url.path) is not None)
        return bool(target and url.scheme=='https' and url.netloc==target[0]
                    and url.path.startswith(target[1]) and len(url.path)>len(target[1]))
    except (ValueError,TypeError,KeyError):
        return False


def betting_day(moment):
    """BlinQ counts days from 06:00 to 06:00 Bratislava, for the offer and for results."""
    local = moment.astimezone(TZ)
    return local.date()-timedelta(days=local.hour<6)


def morning(moment):
    """The morning offer is issued from 06:00 to 09:00. Any later pick is an addition with a notice."""
    return 6<=moment.astimezone(TZ).hour<9


def local_day(value):
    return betting_day(parse_time(value))


def qualifies(rule,probability,odds,side):
    """Model floor, odds floor and the bookmaker's own favourite, its margin removed."""
    return (probability>=rule['probability'] and odds[side]>=rule['odds']
            and odds[1-side]/sum(odds)>=rule['market'])


def valid_probability(value):
    return type(value) in (float,int) and 0<value<1


def books(pick,quotes,frozen,now):
    """First price per bookmaker seen from the freeze until kickoff. The pick price is their mean.

    Later movement of the same bookmaker is ignored and nothing changes after kickoff,
    so the settled price is always a pre-match one. A bookmaker that would pull the
    mean below the odds floor is left out for good, so a better later price cannot replace it.
    """
    # Newly issued public TOP contracts retain their original price and book.
    # The legacy daily and private shadow book-mean rule remains untouched.
    if pick.get('rule') in SK_CONTRACT_NAMES or now>=parse_time(pick['start']):
        return
    floor = pick.get('floor',OLD['odds'])    # picks of the former rule keep theirs
    rows = pick.setdefault('books',[dict(book=pick['quote']['bookmaker'],price=pick['price'],
                                         observed=pick['quote']['observed'])])
    for q in sorted(quotes,key=lambda q:(parse_time(q['observed']),q['bookmaker'])):
        seen = parse_time(q['observed'])
        if (q['provider']!='Pulse' or q['bookmaker'] in pick.get('skipped',[])
                or any(r['book']==q['bookmaker'] for r in rows)
                or not parse_time(frozen)-timedelta(minutes=10)<=seen<=now or seen<parse_time(pick['issued'])
                or len(q['odds'])!=2 or not all(isfinite(x) and x>1 for x in q['odds'])):
            continue
        extra = dict(book=q['bookmaker'],price=q['odds'][pick['side']],observed=q['observed'])
        mean = round(sum(r['price'] for r in [*rows,extra])/(len(rows)+1),2)
        if mean>=floor:
            rows.append(extra)
            pick['price'] = mean
        else:
            pick.setdefault('skipped',[]).append(q['bookmaker'])


def freeze(prior,forecasts,cards,now,daily=False,rule=RULE,daily_taken_offset=0,fortuna_short=False):
    public_wide = daily and rule['name'] in SK_CONTRACT_NAMES
    since = RESTORE_SWITCH if rule['name'] in (RESTORED['name'],V5_SHADOW['name']) else PUBLIC_WIDE_SWITCH
    if public_wide and now<since:
        return prior
    used = {i for batch in prior for i in batch['eligible']}
    today = betting_day(now)
    taken = daily_taken_offset + sum(len(b['picks']) for b in prior if local_day(b['frozen'])==today)
    if daily and taken>=MAX_DAILY:
        return prior
    ranked = []
    for i,p in forecasts.items():
        r = cards.get(i)
        if (i in used or not valid_probability(p.get('match_a')) or not r or r[7]!='scheduled' or r[1]!=p['start'] or
                r[8:10]!=p['ids'] or parse_time(p['start'])<=now+price_lead('fortuna' if fortuna_short else None)):
            continue
        # Native V3 forecasts predate model labels. Never relabel another model as V3.
        if rule['name']==RESTORED['name'] and p.get('model','elite-v3-01')!='elite-v3-01':
            continue
        if daily and local_day(p['start'])!=today:
            continue
        prices = [q for q in p['quotes'] if q['provider']=='Pulse'
                  and parse_time(p['issued'])<=parse_time(q['observed'])<=now
                  and now-parse_time(q['observed'])<=timedelta(minutes=10)
                  and parse_time(p['start'])>now+price_lead(
                      'fortuna' if fortuna_short and q.get('bookmaker')=='Fortuna SK' and verified_sk_quote(q) else None)
                  and len(q['odds'])==2 and all(isfinite(x) and x>1 for x in q['odds'])]
        if daily:
            confidence = max(p['match_a'],1-p['match_a'])
            prices = [q for q in prices if qualifies(rule,confidence,q['odds'],int(p['match_a']<.5))]
            if public_wide:
                prices = [q for q in prices if verified_sk_quote(q)
                          and parse_time(q['observed'])>=since]
        if prices:
            quote = min(prices,key=lambda q:(parse_time(q['observed']),q['bookmaker']))
            ranked.append((max(p['match_a'],1-p['match_a']),i,quote))
    ranked.sort(key=lambda t:(-t[0],t[1]))
    picks = {}
    limit = (len(ranked)+10)//20
    if daily:
        limit = MAX_DAILY-taken
    for confidence,i,q in ranked[:limit]:
        p = forecasts[i]
        side = int(p['match_a']<.5)
        picks[i] = dict(start=p['start'],players=p['players'],ids=p['ids'],issued=p['issued'],
                        side=side,probability=confidence,quote=q,price=q['odds'][side])
        if p.get('model'):
            picks[i]['model'] = p['model']
        if daily:
            picks[i]['selection_policy'] = rule['name']
            picks[i]['rank'] = taken+len(picks)
            picks[i]['added'] = taken>0 or not morning(now)
            picks[i]['floor'] = rule['odds']
            if public_wide:
                picks[i]['rule'] = rule['name']
                picks[i]['books'] = [dict(book=q['bookmaker'],price=q['odds'][side],observed=q['observed'])]
    if ranked:
        batch = dict(frozen=now.isoformat(),eligible=[i for _,i,_ in ranked],picks=picks)
        if public_wide or rule['name']==FINAL_LOW['name']:
            batch['rule'] = rule['name']
        prior.append(batch)
    return prior


def outcome(i,p,cards,now):
    """Status and score of one pick from the official results."""
    r = cards.get(i)
    if not r or r[1]!=p['start'] or set(r[8:10])!=set(p['ids']):
        return 'excluded',None
    if r[7]!='final' or parse_time(r[10])>now:
        return 'pending',None
    score = r[4:6] if r[8:10]==p['ids'] else r[4:6][::-1]
    if max(score)==3 and min(score) in (0,1,2) and parse_time(r[10])>parse_time(p['start']):
        return ('won' if score[p['side']]==3 else 'lost'),score
    return 'excluded',score


def summary(batches,cards,now):
    items = []
    for batch in batches:
        for i,p in batch['picks'].items():
            status,score = outcome(i,p,cards,now)
            profit = {'won':p['price']-1,'lost':-1}.get(status)
            items.append(dict(**p,frozen=batch['frozen'],status=status,profit=profit,score=score))
    settled = [p for p in items if p['profit'] is not None]
    n = len(settled)
    profit = sum(p['profit'] for p in settled)
    wins = sum(p['status']=='won' for p in settled)
    return dict(eligible=sum(len(b['eligible']) for b in batches),n=n,wins=wins,
                pending=sum(p['status']=='pending' for p in items),
                hit=wins/n if n else None,roi=profit/n if n else None,profit=profit,
                items=sorted(items,key=lambda p:p['start'],reverse=True))


def daily_summary(batches,cards,now):
    result = {}
    for limit in (3,5,None):
        subset = [dict(b,picks={i:p for i,p in b['picks'].items() if limit is None or p['rank']<=limit}) for b in batches]
        report = summary(subset,cards,now)
        items = report['items']
        report['today'] = sum(local_day(p['frozen'])==betting_day(now) for p in items)
        report['avg'] = sum(p['price'] for p in items)/len(items) if items else None
        result[str(limit or 'all')] = report
    return result


def measure_links(root,batches,forecasts,cards,now):
    """Score unlinked picks apart from the others. Private: it never changes or stops the offer.

    The mark is set once, before kickoff, and kept outside the picks, which are published.
    """
    path = root/NAME/'links.json'
    marks = load(path)['linked'] if path.exists() else {}
    fresh = {i:p for prior in batches.values() for b in prior for i,p in b['picks'].items()
             if i not in marks and i in forecasts and parse_time(p['start'])>now}
    apart = unlinked(root,fresh,cards,now)
    marks.update({i:i not in apart for i in fresh})
    rules = {}
    for name,prior in batches.items():
        rules[name] = {}
        for label,value in (('linked',True),('unlinked',False)):
            part = [dict(b,picks={i:p for i,p in b['picks'].items() if marks.get(i) is value}) for b in prior]
            report = summary(part,cards,now)
            rules[name][label] = {k:report[k] for k in ('n','wins','pending','hit','roi','profit')}
    save(path,dict(review_after=UNLINKED_REVIEW,rules=rules,linked=marks))
    print('Unlinked picks, measured only',rules)


def rated(root,forecasts,cards,now):
    """The same upcoming fixtures and prices with the probability of V5. Without V5 there are no new V5 picks."""
    import ttbt_elite_v5 as v5
    ahead = {i:p for i,p in forecasts.items() if i in cards and cards[i][7]=='scheduled' and parse_time(p['start'])>now}
    try:
        chance = v5.predict(root,ahead,now) if ahead else {}
        return {i:dict(ahead[i],match_a=q,model=v5.VERSION) for i,q in chance.items()
                if i in ahead and valid_probability(q)}
    except Exception as e:
        print('::warning::V5 unavailable, no new V5 picks:',type(e).__name__)
        return {}


def compare_v5(folder,issued,final,cards,now,fortuna_short=False):
    """Keep the original public cap and exclusions. New V3 picks remain comparable."""
    path = folder/'rule-v5-shadow.json'
    shadow = load(path) if path.exists() else []
    if not isinstance(shadow,list) or any(b.get('rule')!=V5_SHADOW['name'] or
            parse_time(b['frozen'])<RESTORE_SWITCH for b in shadow):
        raise ValueError('invalid V5 comparison ledger')
    historical = [b for b in issued if b.get('rule')!=RESTORED['name']]
    used = {i for b in historical for i in b['eligible']}
    offset = sum(len(b['picks']) for b in historical if local_day(b['frozen'])==betting_day(now))
    available = {i:p for i,p in final.items() if i not in used}
    shadow = freeze(shadow,available,cards,now,daily=True,rule=V5_SHADOW,daily_taken_offset=offset,fortuna_short=fortuna_short)
    metrics = {k:v for k,v in summary(shadow,cards,now).items() if k!='items'}
    save(path,shadow)
    return shadow,metrics


def update(root,now,eligible_quotes=None,fortuna_short=False):
    folder = root/NAME
    forecasts,cards = load(folder/'forecasts.json'),load(root/'official.json')
    # The production caller passes only quotes received in this successful run.
    # Retain the former caller contract for private offline replays.
    fresh = forecasts if eligible_quotes is None else {
        i:dict(forecasts[i],quotes=qs) for i,qs in eligible_quotes.items() if i in forecasts}
    path = folder/'top5.json'
    batches = freeze(load(path) if path.exists() else [],fresh,cards,now,fortuna_short=fortuna_short and eligible_quotes is not None)
    save(path,batches)
    daily_path = folder/'daily150.json'
    old_path = folder/'old-rule.json'
    issued = load(daily_path) if daily_path.exists() else []
    # Private historical fallbacks may copy legacy public batches, never
    # the distinct public WIDE policy.
    legacy_issued = [b for b in issued if b.get('rule') not in PUBLIC_NAMES]
    former = load(old_path) if old_path.exists() else json.loads(json.dumps(legacy_issued))
    low_path,wide_path = folder/'rule-140.json',folder/'rule-wide.json'
    low = load(low_path) if low_path.exists() else json.loads(json.dumps(legacy_issued))
    wide = load(wide_path) if wide_path.exists() else []
    # V5 remains the LOCKS lower-floor model and a prospective private TOP comparator.
    final = rated(root,fresh,cards,now) if now>=FINAL_SWITCH else fresh
    low_rule = FINAL_LOW if now>=FINAL_SWITCH else LOW
    score = {}
    batches_by_rule = {}
    policies = [(daily_path,issued,public_rule(now),FLOOR_SWITCH,final if now<RESTORE_SWITCH else fresh),
                (old_path,former,OLD,SWITCH,fresh),(low_path,low,low_rule,SWITCH,final),
                (wide_path,wide,WIDE,FLOOR_SWITCH,fresh)]
    for path,prior,rule,since,source in policies:
        daily = freeze(prior,source,cards,now,daily=True,rule=rule,fortuna_short=fortuna_short and eligible_quotes is not None)
        for batch in daily:
            for i,p in batch['picks'].items():
                if i in forecasts:
                    books(p,forecasts[i]['quotes'],batch['frozen'],now)
        save(path,daily)
        if path==daily_path:
            # Keep the same public daily ledger for the board and its history.
            # Use explicit batch policy markers (not date guessing) to split
            # the report even if the deploy occurred after the cutover.
            groups = ((RULE,[b for b in daily if b.get('rule') not in PUBLIC_NAMES],FLOOR_SWITCH),
                      (PUBLIC_WIDE,[b for b in daily if b.get('rule')==PUBLIC_WIDE['name']],PUBLIC_WIDE_SWITCH),
                      (FINAL,[b for b in daily if b.get('rule')==FINAL['name']],FINAL_SWITCH),
                      (RESTORED,[b for b in daily if b.get('rule')==RESTORED['name']],RESTORE_SWITCH))
        elif path==low_path:
            # One private ledger, scored by the model that made the picks.
            groups = ((LOW,[b for b in daily if b.get('rule')!=FINAL_LOW['name']],SWITCH),
                      (FINAL_LOW,[b for b in daily if b.get('rule')==FINAL_LOW['name']],FINAL_SWITCH))
        else:
            groups = ((rule,daily,since),)
        for group_rule,group,group_since in groups:
            if (group_rule['name']==PUBLIC_WIDE['name'] and now<PUBLIC_WIDE_SWITCH
                    or group_rule['name'] in (FINAL['name'],FINAL_LOW['name']) and now<FINAL_SWITCH
                    or group_rule['name']==RESTORED['name'] and now<RESTORE_SWITCH) and not group:
                continue
            batches_by_rule[group_rule['name']] = group
            measured = [b for b in group if parse_time(b['frozen'])>=group_since]
            score[group_rule['name']] = {k:v for k,v in summary(measured,cards,now).items() if k!='items'}
    if now>=RESTORE_SWITCH:
        # An unavailable private comparison must not abort the current TOP or LOCKS run.
        try:
            shadow,metrics = compare_v5(folder,issued,final,cards,now,fortuna_short=fortuna_short and eligible_quotes is not None)
            batches_by_rule[V5_SHADOW['name']] = shadow
            score[V5_SHADOW['name']] = metrics
        except Exception as e:
            print('::warning::V5 TOP comparison unavailable:',type(e).__name__)
    save(folder/'rule-score.json',dict(since=SWITCH.isoformat(),review_after=REVIEW,rules=score))
    print('Rules since the switch',score)
    try:
        measure_links(root,batches_by_rule,forecasts,cards,now)
    except Exception as e:    # private measurement must not stop the offer
        print('::warning::Unlinked picks not measured:',type(e).__name__)
    print(summary(batches,load(root/'official.json'),now))


if __name__=='__main__':
    update(Path('state/elite'),timestamp())
