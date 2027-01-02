from datetime import datetime, timezone, timedelta
import unittest
from ttbt_quality import check, compare, locks


class Quality(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2030,1,2,12,tzinfo=timezone.utc)
        self.start = (self.now-timedelta(days=1)).isoformat()
        self.before = (self.now-timedelta(days=1,minutes=5)).isoformat()
        self.p = dict(start=self.start, ids=["a","b"], odds=[1.55,2.5], issued=self.before,
                      observed=self.before, v3_a=.67, v5_a=.74)
        self.cards = {"x":["x",self.start,"a","b",3,1,"PL","final","a","b",self.now.isoformat()]}

    def test_same_days_and_floors(self):
        q = compare({"x":self.p},self.cards,self.now)
        self.assertEqual(q["paired"],1)
        self.assertEqual(q["rules"]["v3_72"]["empty_days"],1)
        self.assertEqual(q["rules"]["v3_60"]["wins"],1)
        self.assertEqual(q["rules"]["v5_72"]["winning_days"],1)
        self.assertAlmostEqual(q["rules"]["v5_72"]["roi"],.55)

    def test_reject_late_and_mismatch(self):
        for change in (dict(issued=self.start),dict(ids=["b","a"]), dict(odds=[1.1])):
            self.assertEqual(compare({"x":dict(self.p,**change)},self.cards,self.now)["excluded"],1)

    def test_receipt_timing(self):
        q = dict(book="Fortuna SK",price=1.7,observed=self.before)
        p = dict(status="won",probability=.75,start=self.start,issued=self.before,
                 frozen=self.before,books=[dict(book=q["book"],price=q["price"])])
        later = (self.now-timedelta(days=1,minutes=2)).isoformat()
        a = locks([p,dict(p,receipt=q),dict(p,receipt=dict(q,observed=later))],self.now.isoformat())
        self.assertEqual([a[k]["n"] for k in ("at_freeze","later","missing")],[1,1,1])
        self.assertEqual(a["all"]["priced"],2)

    def test_previous_day(self):
        b = dict(generated=self.now.isoformat(),daily150={"all":{"items":[]}},
                 winners={"items":[]},leagues=[],rows=[])
        self.assertEqual(check(b,self.now),"empty_slate")
        b["rows"].append(self.p)
        self.assertEqual(check(b,self.now),"filtered_or_unpriced")
        b["leagues"].append(self.p)
        self.assertEqual(check(b,self.now),"ok")
        self.assertEqual(check(b,self.now+timedelta(hours=3)),"stale")

    def test_verified_source_and_age(self):
        p = dict(self.p, bookmaker="Fortuna SK", issued=(self.now-timedelta(days=1,minutes=6)).isoformat())
        p["observed"] = p["issued"]
        f = dict(start=p["start"],ids=p["ids"],issued=p["issued"],quotes=[dict(provider="Pulse",bookmaker=p["bookmaker"],
                 odds=p["odds"],observed=p["observed"],source="https://www.ifortuna.sk/stavkovanie/stolny-tenis/demo")])
        def result():
            return compare({"x":p},self.cards,self.now,{"x":f})["verified_rules"]["v5_60"]["n"]
        self.assertEqual(result(),1)
        self.assertEqual(compare({"x":p},self.cards,self.now,{"x":f})["verified_rules"]["v5_60_positive"]["profitable_days"],1)
        f["issued"] = self.start
        self.assertEqual(result(),0)
        f["issued"] = p["issued"]
        f["quotes"][0]["source"] = "https://example.invalid/"
        self.assertEqual(result(),0)

    def test_single_profitable_day_can_hide_losses(self):
        from ttbt_quality import summarize, frozen_offer
        r = summarize([(1,True,.65,2.5),(2,False,.65,1.6)],{1,2})
        self.assertGreater(r["roi"],0)
        self.assertEqual(r["roi_without_best_profit_day"],-1)
        self.assertEqual(r["profitable_days"],1)
        self.assertEqual(frozen_offer([],{},self.now,self.now-timedelta(days=2))["no_offer_days"],3)
