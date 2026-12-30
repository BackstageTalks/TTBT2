import unittest
from elite_audit import interval, metrics, portfolio


class AuditTests(unittest.TestCase):
    def test_sides_and_boundaries(self):
        (_, brier, hit, ece), bins = metrics([(.25, 0), (.55, 0)])
        self.assertEqual([b[0] for b in bins], [0, 1, 0, 0, 0, 1])
        self.assertAlmostEqual(ece, .4)
        self.assertEqual(hit, .5)
        self.assertAlmostEqual(brier, (.25**2+.55**2)/2)

    def test_blocks(self):
        self.assertIsNone(interval([(1, 2)]))
        self.assertEqual(interval([(1, -3), (1, 1), (2, 2)]), (-1, 2))

    def test_unpriced(self):
        r = portfolio([(1, .7, 1, None), (2, .7, 0, 2)], 2)
        self.assertEqual((r[0], r[5], r[-1]), (1, -1, 1))
        self.assertIsNone(portfolio([], 1))

    def test_invalid(self):
        with self.assertRaises(ValueError):
            metrics([(float('nan'), 1)])

    def test_day_is_frozen(self):
        from datetime import datetime, timedelta
        from ttbt import Match
        from elite_audit import walk_forward
        starts = [datetime(2001, 1, d, h) for d, h in [(1, 9), (1, 23), (2, 8), (2, 9)]]
        matches = [Match(str(i), t.date(), 'alpha', 'beta', 3, 1, None, None)
                   for i, t in enumerate(starts)]
        detail = {str(i): (t, []) for i, t in enumerate(starts)}
        sizes = []

        def fit(samples):
            sizes.append(len(samples))
            return dict(weights=[0]*len(samples[0][0]))

        result = list(walk_forward(matches[::-1], detail, 0, timedelta(hours=2), fit))
        self.assertEqual(result, [('2', .5), ('3', .5)])
        self.assertEqual(sizes, [1])

class ArchiveAdapter(unittest.TestCase):
    def test_round_trip(self):
        import csv
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from elite_audit import archive_rows
        from ttbt_v3 import archive
        row = dict(source_row='x', league='TT Elite Series', scheduled_utc='2001-01-02T03:04:00Z',
                   home_name='Zulu', away_name='Alpha', sets_home='3', sets_away='0',
                   home_close_source='1.37', away_close_source='2.69', set_scores='11-4 11-2 11-5')
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/'fake.csv'
            with p.open('w') as f:
                w = csv.writer(f, delimiter=';')
                w.writerow(['Event date','Event time (UTC)','Tournament','Player 1','Player 2',
                            'Match result (sets)','Player 1 closing odds','Player 2 closing odds',
                            *[f'Set {i}' for i in range(1,6)]])
                w.writerows(archive_rows([row,dict(row,source_row='skip')],{'skip'},row['league']))
            (m,), detail, _ = archive([p])
            self.assertEqual((m.a,m.sets_a,m.odds_a,m.y),('alpha',0,2.69,0))
            self.assertEqual(detail[m.identity][1][0],(4,11))
        with self.assertRaises(ValueError):
            list(archive_rows([dict(row,sets_away='1')],set(),row['league']))

    def test_fast_solver(self):
        from elite_audit import dense_ratings
        import ttbt_elite_v5 as model
        try:
            import numpy
        except ImportError:
            self.skipTest('optional offline dependency')
        w = {('a','b'):4,('b','a'):1,('b','c'):2,('c','b'):0}
        actual = dense_ratings(w, model.RIDGE)
        for k,v in model.ratings(w).items():
            self.assertAlmostEqual(actual[k],v,places=9)
