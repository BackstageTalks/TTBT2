import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import ttbt_leagues as L
import ttbt_moviodds as M

START = dt.datetime(2026, 1, 1, 12, tzinfo=dt.timezone.utc)
NOW = START+dt.timedelta(minutes=40)


def pick(start=START, league='Czech Liga Pro', players=('Testak A.', 'Vzorny B.'), **more):
    return dict(dict(league=league, start=start.isoformat(), players=list(players), ids=['1', '2'], side=0, score=None), **more)


def row(minutes=20, home='Adam Testak', away='Bruno Vzorny', points=('11-7', '17-15', '5-11', '11-6'), **more):
    return dict(dict(fixture_id='9', league='Czech Liga Pro', home=home, away=away, status='finished',
                     finished_at=(START+dt.timedelta(minutes=minutes)).isoformat(),
                     periods=[dict(name=str(i), score=s) for i, s in enumerate(points)]), **more)


def run(p, *found, now=NOW):
    ledger = {'a': p}
    M.settle(ledger, list(found), now)
    return p['score']


class Match(unittest.TestCase):
    def test_both_orders_of_the_players(self):
        self.assertEqual(run(pick(), row()), [3, 1])
        self.assertEqual(run(pick(players=('Vzorny B.', 'Testak A.')), row()), [1, 3])

    def test_only_one_certain_match_settles(self):
        for bad in (row(7), row(51), row(45), row(league='TT Cup'), row(home='Adam Iny'), row(home='Cyril Testak'),
                    row(status='unknown'), row(finished_at=None), row(points=('11-7', '11-5')),
                    row(points=('11-7', '11-5', '10-8')), row(points=('11-7', '11-5', '13-10')),
                    row(points=('11-7', '11-5', '11-3', '5-11')), row(periods=None)):
            self.assertIsNone(run(pick(), bad), bad)
        self.assertIsNone(run(pick(), row(), row(35, fixture_id='10')))
        self.assertEqual(run(pick(), row(), row(90, fixture_id='10')), [3, 1])

    def test_one_match_is_never_used_twice_and_a_result_is_never_replaced(self):
        ledger = dict(a=pick(), b=pick(START+dt.timedelta(minutes=5)))
        self.assertEqual(M.settle(ledger, [row()], NOW), 0)
        for minutes, score in ((30, None), (-30, None), (120, [3, 1])):
            ledger = dict(a=pick(START+dt.timedelta(minutes=minutes), score=[3, 0]), b=pick())
            M.settle(ledger, [row()], NOW)
            self.assertEqual(ledger['b']['score'], score)
        ledger = dict(a=pick(score=[0, 3], moviodds='9'), b=pick(START+dt.timedelta(minutes=5)))
        self.assertEqual(M.settle(ledger, [row()], NOW), 0)
        self.assertEqual(ledger['a']['score'], [0, 3])
        self.assertIsNone(run(pick(excluded=True), row()))
        self.assertIsNone(run(pick(fixture='71'), row()))


    def test_two_people_behind_one_short_name(self):
        other = row(200, home='Alois Testak', away='Cyril Treti', fixture_id='11')
        self.assertIsNone(run(pick(), row(), other))
        self.assertEqual(run(pick(), row(), dict(other, league='TT Cup')), [3, 1])

    def test_no_invented_start(self):
        p = pick()
        run(p, row())
        self.assertNotIn('result_start', p)
        self.assertEqual((p['moviodds'], p['last_live']), ('9', row()['finished_at']))

    def test_api_sh_waits_and_never_reuses_a_near_result(self):
        def game(minutes):
            return dict(czech=[(START+dt.timedelta(minutes=minutes), ('1', '2'), ('x', 'y'), (3, 1), ())])
        for hours, on, score in ((1, False, [3, 1]), (1, True, None), (3, True, [3, 1])):
            ledger = dict(a=pick())
            L.settle(ledger, game(0), START+dt.timedelta(hours=hours), moviodds=on)
            self.assertEqual(ledger['a']['score'], score)
        ledger = dict(a=pick(score=[3, 1], moviodds='9'), b=pick(START+L.HOUR))
        self.assertEqual(L.settle(ledger, game(35), START+dt.timedelta(hours=9), moviodds=True), 0)
        L.settle(ledger, game(35), START+dt.timedelta(days=4), moviodds=True)
        self.assertTrue(ledger['b']['excluded'])


class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        (self.state/'leagues').mkdir()
        self.days = []

    def main(self, *picks, now=NOW, state='complete'):
        (self.state/'leagues/ledger.json').write_text(json.dumps({str(i): p for i, p in enumerate(picks)}))

        def read(day, key):
            self.days.append(day)
            self.assertEqual(self.usage()['calls'], self.before+len(self.days))     # saved before the request
            return dict(state=state, results=[row()])
        self.before = (self.usage()['calls'] if (self.state/'leagues/moviodds.json').exists() and self.usage()['month'] == now.strftime('%Y-%m') else 0)-len(self.days)
        code = M.main(self.state, 'k', read, lambda: now)
        return code, json.loads((self.state/'leagues/ledger.json').read_text())

    def usage(self):
        return json.loads((self.state/'leagues/moviodds.json').read_text())

    def test_no_request_without_a_match_that_should_be_over(self):
        self.main(pick(score=[3, 0]), pick(NOW), pick(NOW+dt.timedelta(hours=1)), pick(NOW-dt.timedelta(days=4)))
        self.assertEqual(self.days, [])
        self.assertFalse((self.state/'leagues/moviodds.json').exists())

    def test_one_request_settles_and_is_counted(self):
        code, ledger = self.main(pick())
        self.assertEqual((code, self.days, ledger['0']['score'], self.usage()['calls']), (0, ['2026-01-01'], [3, 1], 1))
        self.main(pick())
        self.assertEqual(self.usage()['calls'], 2)
        self.main(pick(dt.datetime(2026, 1, 31, 23, 40, tzinfo=dt.timezone.utc)), now=dt.datetime(2026, 2, 1, 1, tzinfo=dt.timezone.utc))
        self.assertEqual((self.days[-2:], self.usage()['calls']), (['2026-02-01', '2026-01-31'], 2))

    def test_a_missing_second_day_settles_nothing(self):
        late = dt.datetime(2026, 1, 1, 23, 40, tzinfo=dt.timezone.utc)
        (self.state/'leagues/ledger.json').write_text(json.dumps(dict(a=pick(late))))
        good = row(finished_at='2026-01-02T00:05:00+00:00')
        for second, score in (('refused', None), ('complete', [3, 1])):
            answers = iter([dict(state='complete', results=[good]), dict(state=second, results=[])])
            M.main(self.state, 'k', lambda day, key: next(answers), lambda: late+dt.timedelta(hours=1))
            self.assertEqual(json.loads((self.state/'leagues/ledger.json').read_text())['a']['score'], score)

    def test_a_pick_waits_when_its_day_is_beyond_the_two_requests(self):
        late, now = dt.datetime(2026, 1, 1, 23, 40, tzinfo=dt.timezone.utc), dt.datetime(2026, 1, 3, 13, tzinfo=dt.timezone.utc)
        noon = now-dt.timedelta(hours=1)
        found = [row(finished_at='2026-01-02T00:05:00+00:00'), row(finished_at=(noon+dt.timedelta(minutes=20)).isoformat(), fixture_id='10')]
        (self.state/'leagues/ledger.json').write_text(json.dumps(dict(a=pick(late), b=pick(noon))))
        M.main(self.state, 'k', lambda day, key: self.days.append(day) or dict(state='complete', results=found if day == '2026-01-03' else []), lambda: now)
        ledger = json.loads((self.state/'leagues/ledger.json').read_text())
        self.assertEqual((self.days, ledger['a']['score'], ledger['b']['score']), (['2026-01-03', '2026-01-02'], None, [3, 1]))

    def test_both_days_are_read_just_after_midnight(self):
        self.main(pick(dt.datetime(2026, 1, 1, 23, 30, tzinfo=dt.timezone.utc)), now=dt.datetime(2026, 1, 2, 0, 5, tzinfo=dt.timezone.utc))
        self.assertEqual(self.days, ['2026-01-02', '2026-01-01'])

    def test_count_is_saved_before_the_official_scores(self):
        text = Path('.github/workflows/settle.yml').read_text(encoding='utf8')
        self.assertEqual(text.count("if: vars.TTBT_MOVIODDS == 'on'"), 2)
        steps = [text.index(x) for x in ('python3 ttbt_moviodds.py', 'git add leagues/ledger.json leagues/moviodds.json',
                                         'python3 ttbt_settle_checked.py')]
        self.assertEqual(steps, sorted(steps))

    def test_failure_and_limit_change_no_pick(self):
        code, ledger = self.main(pick(), state='refused')
        self.assertEqual((code, ledger['0'], len(self.days)), (1, pick(), 1))
        (self.state/'leagues/moviodds.json').write_text(json.dumps(dict(month='2026-01', calls=M.LIMIT)))
        code, ledger = self.main(pick())
        self.assertEqual((code, ledger['0'], len(self.days)), (1, pick(), 1))


if __name__ == '__main__':
    unittest.main()
