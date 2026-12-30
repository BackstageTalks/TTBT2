import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from test_pulsescore import CUT, SEEN, fixture
from test_elite_live import card, ELITE
from test_pulse_daily import FakeOpen
from ttbt_nike import pair, record, evaluate
from ttbt_pulse_daily import capture,write_once
from ttbt import parse_time


class Nike(unittest.TestCase):
    def setUp(self):
        self.now=parse_time(SEEN)
        self.r=fixture()
        self.r.update(eventId="123",slug="/tipovanie/zapas/123",league=ELITE,
                      home="Beta K.",away="Alpha J.")
        m=self.r["markets"][0]
        m["marketId"]="777"
        for i,s in enumerate(m["selections"]):
            s.update(selectionId=f"777:{i}",rawName=self.r[s["canonicalOutcome"].lower()])
        self.data=dict(observed_utc=SEEN,body=dict(total=1,events=[self.r]))
        c=card(1)
        self.cards={c[0]:c}
        self.p={c[0]:dict(start=c[1],ids=c[8:10],players=c[2:4],match_a=.65,issued=SEEN)}

    def test_rich_coverage(self):
        from ttbt_rich import NAME, save, load, quotes
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/NAME).mkdir()
            next(iter(self.p.values()))["quotes"] = []
            save(root/NAME/"forecasts.json", self.p)
            save(root/NAME/"score.json", {})
            save(root/"official.json", self.cards)
            quotes(root,self.now,receipt=self.data)
            bucket = next(iter(load(root/"coverage.json").values()))
            self.assertEqual(bucket["nike"]["paired"], 1)

    def test_reverse_and_duplicate(self):
        row=next(iter(pair(self.data,self.cards,self.p,self.now)["board"].values()))
        self.assertEqual(row["ordered_odds"],[2.1,1.8])
        self.assertTrue(row["candidate"])
        self.assertEqual(row["selection"],"Jan Alpha")
        self.data["body"]["events"]*=2
        self.assertFalse(pair(self.data,self.cards,self.p,self.now)["board"])

    def test_unmatched_names_are_private(self):
        for s in self.r["markets"][0]["selections"]:
            if s["canonicalOutcome"]=="HOME":
                s["rawName"]="Gamma K."
        self.r["home"]="Gamma K."
        with patch("builtins.print") as out:
            self.assertFalse(pair(self.data,self.cards,self.p,self.now)["board"])
        self.assertNotIn("Gamma",str(out.call_args_list))
        out.assert_not_called()

    def test_stale_suspended_and_late(self):
        with self.assertRaises(ValueError):
            pair(self.data,self.cards,self.p,self.now+timedelta(minutes=11))
        pred=next(iter(self.p.values()))
        pred["issued"]=CUT.isoformat()
        self.assertFalse(pair(self.data,self.cards,self.p,self.now)["board"])
        pred["issued"]=SEEN
        self.r["markets"][0]["suspended"]=True
        self.assertFalse(pair(self.data,self.cards,self.p,self.now)["board"])

    def test_capture_and_settle(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            client=FakeOpen(self.data["body"])
            capture(root,{"PULSE_PRO":"test"},client,now=lambda:self.now,league=ELITE,nike=True,pages=0)
            self.assertEqual(len(client.calls),1)
            self.assertIn("/nike-sk/table-tennis/leagues/Elite/",client.calls[0][0])
            (root/"independent").mkdir()
            write_once(root/"independent/a.json",self.p)
            write_once(root/"official.json",self.cards)
            self.assertEqual(len(record(root,self.data,self.now)["picks"]),1)
            self.assertFalse(record(root,self.data,self.now+timedelta(seconds=1))["picks"])
            self.assertEqual(evaluate(root)["prospective"]["pending"],1)
            c=next(iter(self.cards.values()))
            c[4:6]=[3,1]
            c[7]="final"
            import json
            (root/"official.json").write_text(json.dumps(self.cards))
            self.assertAlmostEqual(evaluate(root)["prospective"]["roi"],1.1)

    def test_fortuna_already_issued(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/"independent").mkdir()
            (root/"issues/day").mkdir(parents=True)
            write_once(root/"issues/day/a.json",dict(top=[dict(official=dict(official_event=card(1)[0]))]))
            write_once(root/"independent/a.json",self.p)
            write_once(root/"official.json",self.cards)
            self.assertFalse(record(root,self.data,self.now)["picks"])
