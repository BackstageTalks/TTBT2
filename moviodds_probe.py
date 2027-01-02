"""One read of the finished table tennis matches of one UTC day from moviodds.com. Research only.

One request, no retry, no redirect. Results only, never a price. The report goes to the private repository;
nothing is settled, issued or displayed from it. The feed has no start time and no player ID, `finished_at` is
the last time the match was seen live, so a row is evidence of a result, not a proven identity.
"""
import argparse
import datetime as dt
import json
import os
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from sportsapi365_probe import NoRedirect

URL = 'https://moviodds.com/results'
FIELDS = ('fixture_id', 'league', 'home', 'away', 'final_score', 'status', 'periods', 'finished_at', 'note')
MAX_BYTES = 10_000_000
AGENT = 'BlinQ-TTBT/1.0'


def text(value):
    """Provider text as it is, bounded. Anything that is not a plain value is dropped."""
    return value[:200] if isinstance(value, str) else value if type(value) in (int, float) else None


def rows(payload, strict=False):
    if not isinstance(payload, dict) or not isinstance(payload.get('results'), list):
        raise ValueError('unexpected response')
    if strict and (payload.get('sport') != 'table_tennis' or type(payload.get('count')) is not int or payload['count'] != len(payload['results'])):
        raise ValueError('unexpected sport or count')
    out = []
    for item in payload['results']:
        if not isinstance(item, dict):
            raise ValueError('unexpected row')
        row = {k: text(item.get(k)) for k in FIELDS if k != 'periods'}
        periods = item.get('periods')
        row['periods'] = [{k: text(p.get(k)) for k in ('name', 'score')} for p in periods[:9]
                          if isinstance(p, dict)] if isinstance(periods, list) else []
        if strict and (not isinstance(periods,list) or len(periods)>5 or any(not isinstance(p,dict) for p in periods)):
            row['periods'] = []
        out.append(row)
    return out


def counts(found):
    """By the provider's league name: status, matches with set points, repeated IDs."""
    out = {}
    ids = Counter(str(r['fixture_id']) for r in found)
    for r in found:
        c = out.setdefault(str(r['league']), Counter())
        c['rows'] += 1
        c[str(r['status'])] += 1
        c['with_periods'] += bool(r['periods'])
        c['repeated_id'] += ids[str(r['fixture_id'])] > 1
    return {k: dict(v) for k, v in sorted(out.items())}


def probe(day, key, opener=None, now=None, *, strict=False):
    day = dt.date.fromisoformat(day).isoformat()
    key = (key or '').strip()
    if not key or not key.isprintable():
        raise ValueError('the key is missing')
    report = dict(source='moviodds', day=day, requests_attempted=1,
                  observed_utc=(now or dt.datetime.now(dt.timezone.utc)).isoformat())
    request = Request(URL+'?'+urlencode(dict(sport='table_tennis', date=day)),
                      headers={'X-API-Key': key, 'Accept': 'application/json', 'User-Agent': AGENT})
    try:
        with (opener or build_opener(NoRedirect())).open(request, timeout=30) as response:
            report['http_status'] = response.status
            raw = response.read(MAX_BYTES+1)
            headers = getattr(response, 'headers', None)
            if headers is not None:
                # Record only numeric quota metadata, never arbitrary header values.
                vals = [headers.get(k) for k in ('X-RateLimit-Limit', 'X-RateLimit-Remaining')]
                if any(v is not None for v in vals):
                    report['quota'] = dict(zip(('limit', 'remaining'),
                        [int(v) if isinstance(v,str) and v.isascii() and v.isdecimal() and len(v)<=9 else None for v in vals]))
        if report['http_status'] != 200 or len(raw) > MAX_BYTES:
            raise ValueError('unexpected answer')
        payload = json.loads(raw)
        found = rows(payload, strict=strict)
        report.update(state='complete', reported_count=text(payload.get('count')), archive=text(payload.get('source')),
                      leagues=counts(found), results=found)
    except HTTPError as error:
        report.update(state='refused', http_status=error.code)
    except Exception as error:       # the message could repeat a header, keep only the type
        report.update(state='failed', error=type(error).__name__)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--day', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    report = probe(args.day, os.environ.get('MOV'))
    args.output.write_text(json.dumps(report, ensure_ascii=False), encoding='utf8')
    return int(report['state'] != 'complete')


if __name__ == '__main__':
    raise SystemExit(main())
