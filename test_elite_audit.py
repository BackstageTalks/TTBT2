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
