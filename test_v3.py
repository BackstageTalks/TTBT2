import unittest
from datetime import datetime,timedelta
from ttbt_v3 import update, point_stats, rows
from ttbt import Match


class EliteV3(unittest.TestCase):
    def test_glicko_reference_period(self):
        scale = 173.7178
        m,r,s = update((0,200/scale,.06),[(-100/scale,30/scale,1),
                    (50/scale,100/scale,0),(200/scale,300/scale,0)])
        self.assertAlmostEqual(1500+m*scale,1464.06,places=1)
        self.assertAlmostEqual(r*scale,151.52,places=1)
        self.assertAlmostEqual(s,.059996,places=6)

    def test_scores(self):
        self.assertIsNone(point_stats([],0,0))
        self.assertIsNone(point_stats([(11,10)]*3,3,0))
        self.assertIsNone(point_stats([(11,9)]*3,0,3))
        self.assertEqual(point_stats([(12,10)]*3,3,0)[1:],(2,3,0))

    def test_receipt_cut(self):
        start = datetime(2025,1,1,9)
        matches,detail,seen = [],{},{}
        for i in range(17):
            t = start+timedelta(days=2 if i>=15 else 0,minutes=30*i)
            matches.append(Match(i,t.date(),'a','b',3,0,None,None))
            detail[i] = t,[(11,7)]*3
            seen[i] = t+timedelta(minutes=26)
        self.assertFalse(list(rows(matches,detail,received=seen))[-1][2])
        seen[15] -= timedelta(minutes=1)
        results = list(rows(matches,detail,received=seen))
        self.assertTrue(results[-1][2])
        self.assertEqual(results[-1][1][-4],2)
        self.assertEqual(results[-1][1][:20],results[-2][1][:20])
