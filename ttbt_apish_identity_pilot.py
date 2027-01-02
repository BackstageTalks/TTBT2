"""One-off source-only identity recovery proof; never touches live match data."""
import csv
import datetime as dt
import gzip
import hashlib
import json
import os
import sys
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener
from ttbt_apish import compact
from ttbt_apish_research import balance, response, need, write, MATCHES
from ttbt_pulse_daily import NoRedirect

DATES = ('2026-07-01', '2026-08-15', '2026-09-30')
COUNTS = ((158, 362, 84), (186, 371, 132), (184, 373, 129))
LEAGUES = ('Czech Liga Pro', 'Setka Cup', 'TT Cup')
RAW_SHA = ('3a689b7f843fec2ac457cbfad2145aad60c5d6ed', 'd00ea45a8cd84657af7bf03cd7d2dde46551ac8d', 'b82ed220ca32ae406a9c5b4f46152281a6e790a0')
ARCHIVE = Path('research/tdb-apish-other-three/v1/matches.csv.gz')
ARCHIVE_SHA = '82a86c4b64652bfb60fe52bdd6a3826c5acdcfef131d5809b7b6ef6e102e7dde'
PILOT = Path('research/apish-identity-pilot/v1/2026Q3-3days')
RECEIPT = PILOT / 'reservation.json'
RESULT = PILOT / 'source-proof.json'
CAP = 3


def utc(value):
    stamp = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    need(stamp.tzinfo is not None)
    return stamp.astimezone(dt.timezone.utc)


def positive(x):
    return type(x) is int and x > 0


def blob(data):
    return hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def original(root):
    """Pinned private archived observations, not the live or canonical TDB."""
    data = (root / ARCHIVE).read_bytes()
    need(hashlib.sha256(data).hexdigest() == ARCHIVE_SHA)
    indexed = {d: {} for d in DATES}
    for i, d in enumerate(DATES):
        p = root / 'elite/apish/days' / (d + '.json.gz')
        compressed = p.read_bytes()
        need(blob(compressed) == RAW_SHA[i])
        rows = json.loads(gzip.decompress(compressed))
        need(isinstance(rows, list) and all(isinstance(r, list) and len(r) == 8 for r in rows))
        need(len({r[0] for r in rows}) == len(rows))
        indexed[d] = {r[0]: r for r in rows}
    result = {d: {} for d in DATES}
    with gzip.open(root / ARCHIVE, 'rt', encoding='utf-8', newline='') as f:
        for r in csv.DictReader(f):
            d = r['scheduled_utc'][:10]
            if d not in result:
                continue
            need(r['league'] in LEAGUES and r['player_ids_present'] == 'false' and not r['source_home_id'] and not r['source_away_id'])
            need(r['canonical_ready'] == 'false' and r['source_identity_scope'] == 'apish_native')
            mid = int(r['source_match_id'])
            need(mid not in result[d] and r['source_git_blob'] == RAW_SHA[DATES.index(d)])
            raw = indexed[d][mid]
            score = [int(r['sets_home']), int(r['sets_away'])]
            points = [[int(v) for v in x.split('-')] for x in r['set_scores'].split()]
            need(raw[2:4] == [r['home_name'],r['away_name']] and utc(raw[1]) == utc(r['scheduled_utc']) and raw[4] == r['source_league'] and raw[5] == 'finished' and raw[6:8] == [score,points])
            result[d][mid] = (r['league'], raw)
    for d, counts in zip(DATES, COUNTS):
        need(Counter(r[0] for r in result[d].values()) == dict(zip(LEAGUES,counts)))
    return result


def proof_event(e, archived):
    """Both cleaned and native raw identity and both ordered score paths must agree."""
    row = compact(e)
    need(row[0] == archived[0] and utc(row[1]) == utc(archived[1]))
    need(row[2:8] == archived[2:8] and row[5] == 'finished')
    h, a = row[8]
    need(positive(h) and positive(a) and h != a)
    raw = e['raw']
    need(raw['id'] == row[0] and positive(raw['id']))
    need(positive(raw['homeTeam']['id']) and positive(raw['awayTeam']['id']) and raw['homeTeam']['id'] == h and raw['awayTeam']['id'] == a)
    need(raw['homeTeam']['name'] == row[2] and raw['awayTeam']['name'] == row[3])
    need(type(raw['startTimestamp']) is int and dt.datetime.fromtimestamp(raw['startTimestamp'], dt.timezone.utc) == utc(row[1]))
    need(raw['status']['type'] == 'finished' and e['status'] == 'finished')
    need(all(type(v) is int for v in (e['home_score'],e['away_score'],raw['homeScore']['current'],raw['awayScore']['current'])))
    need([e['home_score'],e['away_score']] == row[6])
    need([raw['homeScore']['current'],raw['awayScore']['current']] == row[6])
    for i, pair in enumerate(row[7], 1):
        need([raw['homeScore'][f'period{i}'],raw['awayScore'][f'period{i}']] == pair)
    for i in range(len(row[7])+1,8):
        need(raw['homeScore'].get(f'period{i}') is None and raw['awayScore'].get(f'period{i}') is None)
    return {'event': row[0], 'source_home_id':h, 'source_away_id':a,
            'source_archive_sha': digest(archived), 'response_event_sha':digest(e), 'canonical_ready':False}


def verify(body, headers, date, expected, originals):
    # Invalid quota or day envelope cannot support any evidence from this response.
    need(type(body.get('credits_used')) is int and body['credits_used'] == 1 and headers.get('x-credits-used') == '1')
    need(headers.get('x-credits-remaining') == str(expected-1))
    need(body.get('date') == date and type(body.get('utc_offset')) is int and body['utc_offset'] == 0)
    events = body['events']
    need(isinstance(events, list))
    envelope_complete = (type(body.get('count')) is int and body['count'] == len(events)
                        and type(body.get('total',len(events))) is int and body.get('total',len(events)) == len(events)
                        and not any(body.get(k) for k in ('hasMore','has_more','next_page','next_cursor','next','truncated')))
    seen = {}
    duplicates = set()
    malformed = 0
    for e in events:
        try:
            mid = e['id']
            need(positive(mid))
            if mid in seen or mid in duplicates:
                duplicates.add(mid)
                seen.pop(mid,None)
                continue
            need(e['sport'] == 'table-tennis' and utc(e['start_time']).date().isoformat() == date)
            seen[mid] = e
        except Exception:
            malformed += 1
            # A malformed occurrence must not allow a second copy of this ID.
            if isinstance(e, dict) and positive(e.get('id')):
                duplicates.add(e['id'])
                seen.pop(e['id'],None)
    proof = []
    missing = held = 0
    by_league = {l:{'archive':0,'verified':0,'missing':0,'held':0} for l in LEAGUES}
    for mid, (league, archived) in sorted(originals.items()):
        c=by_league[league];c['archive']+=1
        if mid in duplicates:
            held+=1;c['held']+=1
        elif mid not in seen:
            missing+=1;c['missing']+=1
        else:
            try:
                item=proof_event(seen[mid],archived)
            except Exception:
                held+=1;c['held']+=1
                continue
            item['league']=league
            proof.append(item);c['verified']+=1
    complete = envelope_complete and not duplicates and not malformed and not missing and not held
    return proof, {'day':date,'archive_rows':len(originals),'verified':len(proof),'missing':missing,'held':held,
                   'malformed_response_rows':malformed,'duplicate_event_ids':len(duplicates),'complete':bool(complete),
                   'response_rows':len(events),'response_sha':digest(body),'by_league':by_league}


def durable_receipt(root):
    """The immediately preceding CAS step fetched the remote commit back to FETCH_HEAD.

    Compare tracked bytes as well as commit IDs; no credential or network access here.
    """
    def git(*args):
        return subprocess.run(['git','-C',str(root),*args],check=True,capture_output=True,timeout=10).stdout
    need(git('rev-parse','HEAD') == git('rev-parse','FETCH_HEAD'))
    need(git('show','HEAD:'+RECEIPT.as_posix()) == (root / RECEIPT).read_bytes())
    need(not (root / RECEIPT).is_symlink())


def alias_counts(evidence, originals):
    """A display name is not an identity. Report ambiguous labels, never merge IDs."""
    name_ids=defaultdict(set);id_names=defaultdict(set)
    for item in evidence:
        archived=originals[item['day']][item['event']][1]
        for name,native in zip(archived[2:4],(item['source_home_id'],item['source_away_id'])):
            name_ids[name].add(native);id_names[native].add(name)
    return {'ambiguous_name_labels':sum(len(v)>1 for v in name_ids.values()),
            'native_ids_with_multiple_labels':sum(len(v)>1 for v in id_names.values())}


def reserve(root, opener, key, now, run_id=None):
    need(not (root / RECEIPT).exists() and not (root / RESULT).exists())
    need(json.loads((root/'elite/apish/state.json').read_text())['proof']['passed'] is True)
    original(root)  # all archived observations checked before even zero-credit proof
    free = balance(opener,key,CAP,now)
    write(root / RECEIPT, {'days':list(DATES),'max_credits':CAP,'free_before':free,
                          'reserved_at':now.isoformat(),'run_id':run_id,'status':'reserved','completed':[]},exclusive=True)


def collect(root, opener, key, now, run_id=None):
    originals = original(root)
    path = root / RECEIPT
    receipt = json.loads(path.read_text())
    need(receipt['status']=='reserved' and receipt['completed']==[] and receipt['days']==list(DATES) and receipt['max_credits']==CAP and receipt.get('run_id')==run_id)
    need(type(receipt['free_before']) is int and CAP <= receipt['free_before'] <= 1000)
    need(utc(receipt['reserved_at']).date() == now.date() and not (root / RESULT).exists())
    durable_receipt(root)
    receipt['status']='stopped'
    evidence = []
    receipt['attempts'] = []
    current = None
    try:
        for i, d in enumerate(DATES):
            current=d
            # Three distinct attempts only, no retries or dynamic endpoint selection.
            q = urlencode(dict(sport='table-tennis',date=d,top=20,utc_offset=0,raw=1,fresh=1))
            body, headers = response(opener, key, MATCHES + q)
            rows, summary = verify(body, headers,d,receipt['free_before']-i,originals[d])
            for item in rows:
                item['day']=d
            evidence.extend(rows)
            receipt['attempts'].append(summary)
            current=None
            if not summary['complete']:
                receipt['stop_reason']='partial_or_ambiguous_day'
                need(False)
            receipt['completed'].append(summary)
        receipt['status']='complete'
    except HTTPError as error:
        receipt['stop_reason'] = 'http_' + str(error.code)
        raise
    except Exception:
        receipt.setdefault('stop_reason','validation_or_transport_failed')
        raise
    finally:
        if current is not None:
            receipt['attempts'].append({'day':current,'archive_rows':len(originals[current]),'verified':0,
                                        'held':len(originals[current]),'missing':None,'complete':False})
        receipt['alias_diagnostics']=alias_counts(evidence,originals)
        receipt['verified']=len(evidence)
        if evidence:
            # Keep exact event facts even on a later partial day; none is canonical-ready.
            write(root / RESULT, {'schema':'apish-identity-pilot-v1','canonical_ready':False,
                                  'complete':receipt['status']=='complete','rows':evidence},exclusive=True)
        write(path,receipt)


def main():
    need(os.environ.get('GITHUB_REPOSITORY')=='BackstageTalks/TTBT2' and os.environ.get('GITHUB_REF')=='refs/heads/main' and os.environ.get('GITHUB_EVENT_NAME')=='workflow_dispatch' and os.environ.get('GITHUB_RUN_ATTEMPT')=='1' and os.environ.get('SPORT_SPLIT_ENABLED')=='on' and os.environ.get('TTBT_ASH_IDENTITY_PILOT_ENABLED')=='on' and os.environ.get('DATA_REPO')=='BackstageTalks/TTBT')
    key = os.environ.get('ASH_L')
    run_id = os.environ.get('GITHUB_RUN_ID')
    need(bool(key) and bool(run_id) and run_id.isdecimal())
    root = Path('state')
    opener = build_opener(NoRedirect())
    now = dt.datetime.now(dt.timezone.utc)
    if sys.argv[1:] == ['reserve']:
        reserve(root,opener,key,now,run_id)
    elif sys.argv[1:] == ['collect']:
        collect(root,opener,key,now,run_id)
    else:
        need(False)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit(1) from None
