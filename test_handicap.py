import unittest
from ttbt_handicap import probability, actual
from ttbt_distributions import priced
from ttbt_markets import totals


class HandicapTests(unittest.TestCase):
    def test_inverted_order_and_opposite_lines(self):
        opts=[dict(canonicalOutcome=side,line=line,selectionId="ufo:opt:abc-"+str(i),
                   isActive=True,suspended=False,odds=1.85)
              for i,(side,line) in enumerate([("HOME",-2.5),("AWAY",2.5)])]
        market=dict(canonicalMarket="ASIAN_HANDICAP",period="FIRST_SET",line=-2.5,
                    isActive=True,suspended=False,marketId="ufo:mkt:abc",
                    moreInfo={"marketType":"Handicap bodov v 1. sete"},selections=opts)
        quotes=totals(dict(markets=[market]))
        dist={-4:.2,3:.8}
        self.assertAlmostEqual(probability(dist,-2.5,1),.8)
        self.assertAlmostEqual(probability(dist,-2.5,-1),.2)
        for orientation,side in ((1,"HOME"),(-1,"AWAY")):
            pred=priced({"first_handicap":dist},quotes,orientation)[0]
            self.assertEqual(pred["pick"],side)
            self.assertAlmostEqual(pred["probability"],.8)
        opts[1]["line"]=-2.5
        self.assertFalse(totals(dict(markets=[market])))

    def test_margin_and_threshold(self):
        self.assertEqual(actual([-3,4,5,6],"first_handicap"),-3)
        self.assertEqual(actual([-3,4,5,6],"handicap"),12)
        with self.assertRaises(ValueError):
            probability({7:1},-7,1)
