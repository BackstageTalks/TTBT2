"""One-off source-only identity recovery proof; never touches live match data."""
import csv
import datetime as dt
import gzip
import hashlib
import json
import os
import sys
from collections import Counter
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
    need(raw['homeTeam']['id'] == h and raw['awayTeam']['id'] == a)
    need(raw['homeTeam']['name'] == row[2] and raw['awayTeam']['name'] == row[3])
    need(type(raw['startTimestamp']) is int and dt.datetime.fromtimestamp(raw['startTimestamp'], dt.timezone.utc) == utc(row[1]))
    need(raw['status']['type'] == 'finished' and e['status'] == 'finished')
    need([e['home_score'],e['away_score']] == row[6])
    need([raw['homeScore']['current'],raw['awayScore']['current']] == row[6])
    for i, pair in enumerate(row[7], 1):
        need([raw['homeScore'][f'period{i}'],raw['awayScore'][f'period{i}']] == pair)
    for i in range(len(row[7])+1,8):
        need(raw['homeScore'].get(f'period{i}') is None and raw['awayScore'].get(f'period{i}') is None)
    return {'event': row[0], 'source_home_id':h, 'source_away_id':a,
            'source_archive_sha': digest(archived), 'response_event_sha':digest(e), 'canonical_ready':False}


def verify(body, headers, date, expected, originals):
    need(type(body.get('credits_used')) is int and body['credits_used'] == 1 and headers.get('x-credits-used') == '1')
    need(headers.get('x-credits-remaining') == str(expected-1))
    need(body.get('date') == date and type(body.get('utc_offset')) is int and body['utc_offset'] == 0)
    need(not body.get('hasMore') and not body.get('has_more') and not body.get('next_page') and not body.get('next_cursor'))
    events = body['events']
    need(isinstance(events,list) and type(body['count']) is int and body['count'] == len(events))
    need(body.get('total',len(events)) == len(events))
    seen = {}
    for e in events:
        need(e['sport'] == 'table-tennis' and positive(e['id']) and e['id'] not in seen and utc(e['start_time']).date().isoformat() == date)
        seen[e['id']] = e
    need(set(originals) <= set(seen))  # never treat a partial day as coverage
    proof = []
    for mid, (league, archived) in sorted(originals.items()):
        item = proof_event(seen[mid], archived)
        item['league'] = league
        proof.append(item)
    return proof, {'day':date,'archive_rows':len(originals),'verified':len(proof),'response_rows':len(events),
                   'response_sha':digest(body),'by_league':dict(Counter(x['league'] for x in proof))}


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
    receipt['status']='stopped'
    evidence = []
    name_ids = {}
    id_names = {}
    try:
        for i, d in enumerate(DATES):
            # Three distinct attempts only, no retries or dynamic endpoint selection.
            q = urlencode(dict(sport='table-tennis',date=d,top=20,utc_offset=0,raw=1,fresh=1))
            body, headers = response(opener, key, MATCHES + q)
            rows, summary = verify(body, headers,d,receipt['free_before']-i,originals[d])
            # Check stable IDs across repeated exact native names, no fuzzy matching.
            for item in rows:
                archived = originals[d][item['event']][1]
                for name, native in zip(archived[2:4], (item['source_home_id'], item['source_away_id'])):
                    need(name_ids.setdefault(name, native) == native and id_names.setdefault(native, name) == name)
            evidence.extend(rows)
            receipt['completed'].append(summary)
        write(root / RESULT, {'schema':'apish-identity-pilot-v1','canonical_ready':False,'rows':evidence},exclusive=True)
        receipt['status']='complete'
    except HTTPError as error:
        receipt['stop_reason'] = 'http_' + str(error.code)
        raise
    except Exception:
        receipt['stop_reason'] = 'validation_or_transport_failed'
        raise
    finally:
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
