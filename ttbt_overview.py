"""Private overview of the shadow models: accuracy, picks and price movement. Reads saved state only.

Movement compares the first price a model was frozen at with the last pre-match price seen from the
same bookmaker. A model with real information should see the price move towards it, which shows
sooner than results do. Nothing here issues a pick, calls Pulse or reaches BlinQ.
"""
from math import isfinite,sqrt
from pathlib import Path
from ttbt import Metrics,parse_time
from ttbt_elite_v5 import VERSION,choice
from ttbt_ledger import load
from ttbt_pulse_daily import timestamp
from ttbt_rich import NAME,save
from ttbt_top5 import FINAL,FINAL_LOW,LOW,OLD,RULE,WIDE,PUBLIC_WIDE,RESTORED,V5_SHADOW

MODELS = ('v3','v5','v6','v7')


def fair(odds):
    return odds[1]/sum(odds)


def last_odds(p,forecast):
    """Last later price of the same bookmaker before the start, or None."""
    if not forecast or forecast['start']!=p['start'] or forecast['ids']!=p['ids']:
        return
    later = [q for q in forecast['quotes'] if q['provider']=='Pulse' and q['bookmaker']==p['bookmaker']
             and parse_time(p['observed'])<parse_time(q['observed'])<parse_time(p['start'])
             and len(q['odds'])==2 and all(isfinite(o) and o>1 for o in q['odds'])]
    return max(later,key=lambda q:parse_time(q['observed']))['odds'] if later else None


def spread(values):
    n = len(values)
    mean = sum(values)/n if n else None
    return dict(n=n,mean=mean,standard_error=sqrt(sum((v-mean)**2 for v in values)/(n-1)/n) if n>1 else None)


def moved(values):
    """Mean of all, plus how often the price moved the right way when it moved at all."""
    changed = [v for v in values if abs(v)>1e-9]
    return dict(spread(values),moved=len(changed),right=sum(v>0 for v in changed)/len(changed) if changed else None)


def group(p):
    """Side picked by each model under the public rule, and V3 split by whether V5 agrees."""
    sides = {m:choice(p[m+'_a'],p['odds']) for m in MODELS}
    v3 = sides['v3']
    sides['v3_v5_agree'] = v3 if v3==sides_at(p['v5_a']) else None
    sides['v3_alone'] = v3 if v3!=sides_at(p['v5_a']) else None
    return sides


def sides_at(probability):
    """Side a model gives at least the public floor, whatever the price."""
    side = int(probability<.5)
    return side if max(probability,1-probability)>=RULE['probability'] else None


def report(shadow,forecasts,cards,now):
    # Every model is judged on the same fixtures: those frozen with all of them.
    rows = {i:p for i,p in shadow.items() if all(p.get(m+'_a') is not None for m in MODELS)}
    metrics = {m:Metrics() for m in (*MODELS,'market')}
    groups = (*MODELS,'v3_v5_agree','v3_alone')
    profit,gain,towards = {g:[] for g in groups},{g:[] for g in groups},{m:[] for m in MODELS}
    issued = dict.fromkeys(groups,0)
    for i,p in rows.items():
        odds,sides = p['odds'],group(p)
        for g in groups:
            issued[g] += sides[g] is not None
        r = cards.get(i)
        if r and r[7]=='final' and r[1]==p['start'] and r[8:10]==p['ids'] and parse_time(r[10])<=now:
            y = int(r[4]>r[5])
            for m in MODELS:
                metrics[m].add(p[m+'_a'],y)
            metrics['market'].add(fair(odds),y)
            for g in groups:
                if sides[g] is not None:
                    profit[g].append(odds[sides[g]]-1 if (sides[g]==0)==bool(y) else -1)
        # Only started matches: the last price must not change any more.
        last = last_odds(p,forecasts.get(i)) if parse_time(p['start'])<=now else None
        if last:
            for m in MODELS:
                towards[m].append((fair(last)-fair(odds))*(1 if p[m+'_a']>fair(odds) else -1))
            for g in groups:
                if sides[g] is not None:
                    gain[g].append(odds[sides[g]]/last[sides[g]]-1)
    return dict(generated=now.isoformat(),fixtures=len(rows),
                models={m:dict(v.summary(),price_moves_to_model=moved(towards[m]) if m in towards else None)
                        for m,v in metrics.items()},
                picks={g:dict(issued=issued[g],n=len(v),hit=sum(x>0 for x in v)/len(v) if v else None,
                              roi=sum(v)/len(v) if v else None,price_gain=moved(gain[g])) for g,v in profit.items()})


def number(v,digits=4,percent=False,sign=False):
    if v is None:
        return '–'
    text = f'{v*100 if percent else v:{"+" if sign else ""}.{digits}f}'.replace('.',',').replace('-','−')
    return text+(' %' if percent else '')


def movement(m,unit):
    if not m or not m['n']:
        return '–',0
    error = '' if m['standard_error'] is None else f" ± {number(2*m['standard_error']*100,2)}"
    return f"{number(m['mean']*100,2,sign=True)}{error} {unit}",m['n']


def page(data,rules,links):
    names = dict(v3='V3',v5='V5',v6='V6',v7='V7',market='kurz',v3_v5_agree='V3, ak súhlasí V5',v3_alone='V3, ak V5 nesúhlasí')
    out = ['# Prehľad modelov TT Elite','',f"Stav {data['generated'][:16].replace('T',' ')} UTC. Súkromné, nič sa podľa toho nezapína samo.",'',
           f"## Presnosť na rovnakých zápasoch ({data['fixtures']} predpovedí)",'',
           '| Model | Vyhodnotené | Log loss (menej je lepšie) | Úspešnosť | Posun trhu k modelu | Zápasy s ďalším kurzom |','|---|---|---|---|---|---|']
    for m,v in data['models'].items():
        text,n = movement(v['price_moves_to_model'],'b.')
        out.append(f"| {names[m]} | {v['n']} | {number(v['logloss'])} | {number(v['accuracy'],1,True)} | {text} | {n} |")
    out += ['','Posun trhu je zmena pravdepodobnosti podľa kurzu od uloženia predpovede po posledný zber pred zápasom, v percentuálnych bodoch. Plus znamená, že trh sa posunul smerom k modelu. Za ± sú dve štandardné chyby: kým je číslo menšie než ony, môže to byť náhoda.','',
            '## Tipy podľa pravidla s kurzom od 1,40','','| Skupina | Tipy | Vyhodnotené | Úspešnosť | ROI | Zisk na kurze | Tipy s ďalším kurzom |','|---|---|---|---|---|---|---|']
    for g,v in data['picks'].items():
        text,n = movement(v['price_gain'],'%')
        out.append(f"| {names[g]} | {v['issued']} | {v['n']} | {number(v['hit'],1,True)} | {number(v['roi'],1,True,True)} | {text} | {n} |")
    out += ['','Zisk na kurze porovnáva kurz pri tipe s posledným kurzom tej istej stávkovky pred zápasom. Plus znamená, že sme mali lepší kurz.','',
            '## Skutočne vydané tipy','','| Pravidlo | Vyhodnotené | Úspešnosť | ROI |','|---|---|---|---|']
    policy_rows = [(RULE['name'],'verejné, kurz od 1,50, od 24. decembra')]
    if PUBLIC_WIDE['name'] in rules:
        policy_rows.append((PUBLIC_WIDE['name'],'verejné, kurz od 1,50 a trh aspoň 50 % (nové)'))
    if FINAL['name'] in rules:
        policy_rows.append((FINAL['name'],'verejné, model V5 od 60 %, od 29. decembra'))
    if RESTORED['name'] in rules:
        policy_rows.append((RESTORED['name'],'verejné, návrat V3 od 72 %, od 29. decembra 12:15 UTC'))
    if V5_SHADOW['name'] in rules:
        policy_rows.append((V5_SHADOW['name'],'súkromne, model V5 od 60 %, od návratu V3'))
    if FINAL_LOW['name'] in rules:
        policy_rows.append((FINAL_LOW['name'],'kurz od 1,40, model V5, od 29. decembra'))
    policy_rows += [(LOW['name'],'kurz od 1,40, od 23. decembra'),
                    (WIDE['name'],'kurz od 1,50 a trh aspoň 50 %, súkromne od 24. decembra'),(OLD['name'],'pôvodné, súkromne od 23. decembra')]
    for key,label in policy_rows:
        v = rules.get(key) or {}
        out.append(f"| {label} | {v.get('n',0)} | {number(v.get('hit'),1,True)} | {number(v.get('roi'),1,True,True)} |")
    if RESTORED['name'] in rules and V5_SHADOW['name'] not in rules:
        out.append('| súkromné porovnanie V5 je nedostupné | – | – | – |')
    for policy,policy_label in ((RULE,''),(PUBLIC_WIDE,'50 % trh, '),(FINAL,'V5, '),(RESTORED,'V3 obnovené, ')):
        if policy is not RULE and policy['name'] not in links:
            continue
        for key,label in (('linked','bežné zápasy'),('unlinked','rizikové zápasy')):
            v = (links.get(policy['name']) or {}).get(key) or {}
            out.append(f"| verejné, {policy_label}{label} | {v.get('n',0)} | {number(v.get('hit'),1,True)} | {number(v.get('roi'),1,True,True)} |")
    return '\n'.join(out)+'\n'


def update(root,now):
    def read(path):
        return load(path) if path.exists() else {}
    folder = root/NAME
    shadow = read(root/VERSION/'shadow.json')
    forecasts = read(folder/'forecasts.json')
    cards = read(root/'official.json')
    data = report(shadow,forecasts,cards,now)
    from ttbt_quality import compare, frozen_offer
    data['coverage_screen'] = compare(shadow,cards,now,forecasts)
    from ttbt_top5 import RESTORE_SWITCH
    if now >= RESTORE_SWITCH:
        data["frozen_offer"] = {
            name: frozen_offer(read(folder/file) or [], cards, now, RESTORE_SWITCH)
            for name, file in (("public", "daily150.json"), ("shadow", "rule-v5-shadow.json"))
            if (folder/file).is_file()
        }
    save(root/'overview.json',data)
    (root/'PREHLAD.md').write_text(page(data,read(folder/'rule-score.json').get('rules',{}),
                                        read(folder/'links.json').get('rules',{})),encoding='utf8')
    print('Overview fixtures',data['fixtures'],'settled',data['models']['v3']['n'])


if __name__=='__main__':
    update(Path('state/elite'),timestamp())
