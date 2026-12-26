from datetime import timedelta
import unittest
from test_pulsescore import CUT
from ttbt import Match
from ttbt_distributions import Model, expectation, over, priced
from ttbt_offer_totals import fresh


class DistributionTests(unittest.TestCase):
    def setUp(self):
        day=CUT.date()-timedelta(days=2)
        self.rows=[(Match(str(i),day,"a","b",3,i%3,None,None),[19]*(3+i%3)) for i in range(18)]
        self.pred=Model(self.rows,CUT.date()).predict("a","b",CUT.date())

    def test_probabilities_and_cutoff(self):
        for d in self.pred.values():
            self.assertAlmostEqual(sum(d.values()),1)
        self.assertAlmostEqual(expectation(self.pred["points"]),19*expectation(self.pred["sets"]))
        self.assertAlmostEqual(over(self.pred["points"],74.5),over(self.pred["sets"],3.5))
        self.assertIsNone(Model(self.rows[:14],CUT.date()).predict("a","b",CUT.date()))
        later=Match("late",CUT.date()-timedelta(days=1),"a","b",0,3,None,None)
        self.assertEqual(self.pred,Model(self.rows+[(later,[11]*3)],CUT.date()).predict("a","b",CUT.date()))

    def test_market_prices(self):
        market=dict(kind="points",line=74.5,prices={"OVER":{"odds":1.85},"UNDER":{"odds":1.95}})
        info=priced(self.pred,[market])[0]
        self.assertEqual(info["pick"],"OVER")
        self.assertAlmostEqual(info["market_probability"],1.95/3.8,places=5)
        market["prices"]["OVER"]["odds"]=1.49
        self.assertFalse(priced(self.pred,[market]))
        self.assertFalse(priced(self.pred,[]))

    def test_pulse_times(self):
        row=dict(bookmaker="Fortuna SK",source="https://www.ifortuna.sk/event",
                 start_utc=(CUT+timedelta(hours=1)).isoformat(),
                 provider_updated_at_utc=CUT.isoformat(),retrieved_at_utc=CUT.isoformat())
        self.assertTrue(fresh(row,CUT))
        self.assertFalse(fresh(row,CUT+timedelta(minutes=11)))
        self.assertFalse(fresh(row,CUT-timedelta(minutes=1)))
        self.assertFalse(fresh(row,CUT+timedelta(hours=1)))
