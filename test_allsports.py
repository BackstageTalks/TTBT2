import csv
import datetime as dt
import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError

import ttbt_allsports as A
import ttbt_leagues as L

TODAY = '2026-12-31'
NOW = dt.datetime(2026, 12, 31, 12, tzinfo=dt.timezone.utc)
START = int(dt.datetime(2026, 7, 1, 10, tzinfo=dt.timezone.utc).timestamp())


def event(uid=7, ids=(1, 2)):
    return dict(id=uid, startTimestamp=START, homeTeam=dict(id=ids[0], name='A B'), awayTeam=dict(id=ids[1], name='C D'),
                tournament=dict(name='Czech Liga Pro', category=dict(name='Czech Republic')), status=dict(type='finished'),
                homeScore=dict(current=3, period1=11, period2=11, period3=11), awayScore=dict(current=0, period1=5, period2=6, period3=7))


class Reply(io.BytesIO):
    def __init__(self, events, left='90', limit='100', reset='65018'):
        super().__init__(json.dumps(dict(events=events)).encode())
        self.status, self.headers = 200, {'x-ratelimit-requests-remaining': left, 'x-ratelimit-requests-limit': limit, 'x-ratelimit-requests-reset': reset}


class Opener:
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def open(self, request, timeout):
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else Reply([event()], str(100-len(self.requests)))
        if isinstance(answer, Exception):
            raise answer
        return answer


class Collect(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        path = self.state/A.ARCHIVE
        path.parent.mkdir(parents=True)
        fields = 'source_match_id', 'league', 'scheduled_utc', 'source_home_id', 'source_away_id', 'sets_home', 'sets_away', 'set_scores', 'home_name', 'away_name'
        with gzip.open(path, 'wt', encoding='utf8', newline='') as f:
            w = csv.writer(f)
            w.writerow(fields)
            w.writerow(('7', 'Czech Liga Pro', '2026-07-01T10:00:00+00:00', '', '', 3, 0, '11-5 11-6 11-7', 'A B', 'C D'))
            w.writerow(('8', 'Czech Liga Pro', '2026-07-02T10:00:00+00:00', '', '', 3, 0, '11-5 11-6 11-7', 'A B', 'C D'))
            w.writerow(('9', 'Czech Liga Pro', '2026-07-03T10:00:00+00:00', '1', '2', 3, 0, '11-5 11-6 11-7', 'A B', 'C D'))

    def run_(self, opener, env, limit=6, categories=('1369',)):
        todo = A.plan(self.state, A.missing_days(self.state), categories, limit)
        A.reserve(self.state, A.accounts(env), TODAY, len(todo), NOW.timestamp())
        return A.collect(self.state, todo, env, TODAY, opener, lambda s: None, lambda: NOW)

    def test_only_missing_days_newest_first_and_exact_ids(self):
        A.save_provider(self.state, {'RAPIDAPI_KEY': dict(status='observed', limit=100, remaining=100, reset_at=int(NOW.timestamp())+70000)})
        opener = Opener(Reply([event(8, (3, 3))], '90'), Reply([event()], '89'))
        report = self.run_(opener, dict(RAPIDAPI_KEY='secret'))
        self.assertEqual([r.full_url.split('/events/')[1] for r in opener.requests], ['2/7/2026', '1/7/2026'])
        self.assertEqual((report['stored'], report['calls']), (2, {'RAPIDAPI_KEY': 2}))
        self.assertNotIn('secret', json.dumps(report))
        self.assertEqual(A.check(self.state), {'Czech Liga Pro': dict(without_id=2, found=2, exact=1, differs=1)})
        self.assertEqual(self.run_(Opener(), dict(RAPIDAPI_KEY='secret'))['calls'], {})      # nothing twice
        # The model history gets the proven IDs only, stored IDs stay as they are.
        before = L.read_archive(self.state/A.ARCHIVE)['czech']
        after = L.read_archive(self.state/A.ARCHIVE, recovered=L.unpack(self.state/L.RECOVERED))['czech']
        self.assertEqual([g[1] for g in before], [('', ''), ('', ''), ('1', '2')])
        self.assertEqual([g[1] for g in after], [('1', '2'), ('', ''), ('1', '2')])
        self.assertEqual([(g[0], *g[2:]) for g in before], [(g[0], *g[2:]) for g in after])

    def test_one_key_never_passes_its_daily_share(self):
        (self.state/A.ROOT).mkdir(parents=True)
        A.save_usage(self.state, TODAY, {'RAPIDAPI_KEY': A.DAILY-A.KEEP-1})
        A.save_provider(self.state, {'RAPIDAPI_KEY': dict(status='observed', limit=100, remaining=100, reset_at=int(NOW.timestamp())+70000)})
        opener = Opener()
        report = self.run_(opener, dict(RAPIDAPI_KEY='a', RAPIDAPI_KEY_B='b'))
        self.assertEqual(report['calls'], dict(RAPIDAPI_KEY=1, RAPIDAPI_KEY_B=1))
        self.assertEqual(A.usage(self.state, TODAY), dict(RAPIDAPI_KEY=A.DAILY-A.KEEP, RAPIDAPI_KEY_B=1))
        self.assertEqual(A.shares(['a'], {'a': 95}, 5), {})
        self.assertEqual(A.shares('abc', {'a': 94}, 9), dict(a=1, b=4, c=4))
        self.assertEqual(sum(A.shares(A.KEYS, {}, 900).values()), 855)

    def test_a_refused_key_stops_and_the_list_is_not_repeated(self):
        opener = Opener(HTTPError('u', 403, 'm', {}, None))
        report = self.run_(opener, dict(RAPIDAPI_KEY='a'))
        self.assertEqual((len(opener.requests), report['refused'], report['stored']), (1, {'RAPIDAPI_KEY': 403}, 0))
        self.assertEqual(A.usage(self.state, TODAY), {'RAPIDAPI_KEY': A.DAILY-A.KEEP})
        self.assertEqual(len(report['missing_keys']), 8)

    def test_low_balance_of_the_provider_stops_the_key(self):
        opener = Opener(Reply([event()], '5'))
        self.run_(opener, dict(RAPIDAPI_KEY='a'))
        self.assertEqual(len(opener.requests), 1)
        opener = Opener()
        self.run_(opener, dict(RAPIDAPI_KEY='a'))
        self.assertEqual(opener.requests, [])

    def test_an_empty_day_is_asked_once(self):
        A.save_provider(self.state, {'RAPIDAPI_KEY': dict(status='observed', limit=100, remaining=100, reset_at=int(NOW.timestamp())+70000)})
        report = self.run_(Opener(Reply([], '90'), Reply([], '89')), dict(RAPIDAPI_KEY='a'))
        self.assertEqual(len(report['empty']), 2)
        self.assertEqual(self.run_(Opener(), dict(RAPIDAPI_KEY='a'))['calls'], {})

    def test_same_key_under_two_names_counts_once(self):
        self.assertEqual(list(A.accounts(dict(RAPIDAPI_KEY='a', RAPIDAPI_KEY_B='a'))), ['RAPIDAPI_KEY'])

    def test_provider_reset_not_utc_reset(self):
        opener = Opener(Reply([event()], '4'))
        self.run_(opener, dict(RAPIDAPI_KEY='a'))
        after_midnight = NOW + dt.timedelta(hours=13)
        self.assertEqual(A.reserve(self.state, ['RAPIDAPI_KEY'], '2027-01-01', 5,
                                   after_midnight.timestamp()), {})
        after_reset = NOW + dt.timedelta(hours=19)
        self.assertEqual(A.reserve(self.state, ['RAPIDAPI_KEY'], '2027-01-01', 5,
                                   after_reset.timestamp()), {'RAPIDAPI_KEY': 1})
        # Crash after reserve cannot safely prove the newly opened window.
        self.assertEqual(A.reserve(self.state, ['RAPIDAPI_KEY'], '2027-01-02', 5,
                                   (after_reset+dt.timedelta(days=1)).timestamp()), {})

    def test_bad_quota_stops_alias_persistently(self):
        opener = Opener(Reply([event()], '90', '101'))
        report = self.run_(opener, dict(RAPIDAPI_KEY='a'))
        self.assertEqual((len(opener.requests), report['stored']), (1, 0))
        self.assertEqual(A.reserve(self.state, ['RAPIDAPI_KEY'], '2027-01-01', 5,
                                   (NOW+dt.timedelta(days=1)).timestamp()), {})
        for headers in ({}, {'x-ratelimit-requests-limit': '100',
                             'x-ratelimit-requests-remaining': '99',
                             'x-ratelimit-requests-reset': '0'}):
            with self.assertRaises(ValueError):
                A.parse_quota(headers, NOW.timestamp())

    def test_legacy_usage_is_not_new_account(self):
        A.save_usage(self.state, '2026-12-30', {'RAPIDAPI_KEY': 95})
        self.assertEqual(A.reserve(self.state, ['RAPIDAPI_KEY', 'RAPIDAPI_KEY_B'], TODAY, 5,
                                   NOW.timestamp()), {'RAPIDAPI_KEY_B': 1})

    def test_entrypoint_reserve_bootstraps_one_meaningful_call(self):
        actual = dt.datetime.now(dt.timezone.utc).date().isoformat()
        env = dict(RAPIDAPI_KEY='synthetic')
        self.assertEqual(A.main(['reserve', '--days', '2026-07-01..2026-07-02',
                                 '--categories', '1369', '--max-calls', '6'], env, self.state), 0)
        self.assertEqual(A.usage(self.state, actual), {'RAPIDAPI_KEY': 1})
        r = json.loads((self.state/A.ROOT/'reservation.json').read_text())
        self.assertEqual(r['shares'], {'RAPIDAPI_KEY': 1})
        self.assertIsNone(r['before']['RAPIDAPI_KEY'])
        self.assertEqual(A.provider_state(self.state)['RAPIDAPI_KEY']['status'], 'pending')

    def test_range(self):
        self.assertEqual(A.between('2026-01-01', '2026-01-02'), ['2026-01-02', '2026-01-01'])
        for bad in (('2026-01-02', '2026-01-01'), ('2020-01-01', '2026-01-01')):
            with self.assertRaises(ValueError):
                A.between(*bad)


if __name__ == '__main__':
    unittest.main()
