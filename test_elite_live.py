import tempfile
import unittest
from unittest.mock import patch
import ttbt_ledger
from pathlib import Path
from test_pulsescore import fixture, final, CUT, SEEN, START
from test_pulse_daily import FakeOpen
from ttbt_ledger import publish, write_once, load
from ttbt_elite_live import link, settle
from ttbt_pulse_daily import capture
from ttbt import parse_time

ELITE = "TT Elite Series"


def card(i):
    return [f"official-elite:23:{i}",parse_time(START).isoformat(),"Jan Alpha","Karel Beta",
            None,None,ELITE,"scheduled","official-elite:123","official-elite:456",
            parse_time(SEEN).isoformat(),"https://www.tt-series.com/tournaments/?ttes_tournament=23"]


class EliteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = Path(tmp.name)
        ttbt_ledger.write_once(p/"czech-top.json",{"train_2024":{str(k):{"points":73,"sets":4,"over_3_5":.5} for k in range(5,9)}})
        patcher = patch.object(ttbt_ledger,"REPORTS",p)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_strict_identity(self):
        r = card(1)
        f = ["test",ELITE,"scheduled",r[1],"Beta K.","Alpha J."]
        ref = link({"a":r},[f],CUT)["test"]
        self.assertEqual(ref["ids"],r[8:10][::-1])
        self.assertIn("test",link({"a":r},[f[:4]+["Beta Karel","Alpha J."]],CUT))
        self.assertFalse(link({"a":r},[f[:4]+["Beta Kar","Alpha J."]],CUT))
        # Bookmakers may keep diacritics, the official schedule does not.
        self.assertIn("test",link({"a":r},[f[:4]+["Bęta K.","Ałpha J."]],CUT))
        self.assertFalse(link({"a":r,"b":card(2)},[f],CUT))
        f[3] = "2026-12-21T13:01:00+00:00"
        self.assertFalse(link({"a":r},[f],CUT))
        r[4:6] = [3,1]
        r[7] = "final"
        pick = dict(official=ref,start_utc=r[1],player_a=f[4],player_b=f[5],betradar_id="4")
        self.assertEqual(settle({},{r[0]:r},{"test":pick})["test"][4:6],[1,3])

    def test_followup_consumes_one_request(self):
        client=FakeOpen(dict(events=[],total=0))
        with tempfile.TemporaryDirectory() as tmp:
            out=capture(Path(tmp),{"PULSE_PRO":"test"},client,now=lambda:CUT,
                        pause=lambda _:None,league=ELITE,pages=0)
            self.assertEqual(out["status"],"complete")
            self.assertEqual(len(client.calls),1)
            with self.assertRaises(ValueError):
                capture(Path(tmp),{"PULSE_PRO":"test"},client,now=lambda:CUT,pages=0)

    def test_from_board_to_private_issue(self):
        game = fixture()
        game.update(league=ELITE,home="Alpha J.",away="Beta K.")
        away,home = game["markets"][0]["selections"]
        away.update(rawName="Beta K.",odds="2.55")
        home.update(rawName="Alpha J.",odds="1.50")
        result = final()
        result["league"]=ELITE
        client=FakeOpen(dict(events=[game],total=1),
                        dict(results=[result],page=1,limit=20,hasNextPage=True))
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            out=capture(root,{"PULSE_PRO":"test"},client,now=lambda:parse_time(SEEN),
                        pause=lambda _:None,league=ELITE)
            self.assertEqual(out["status"],"complete")
            self.assertIn("TT%20Elite%20Series",client.calls[0][0])
            self.assertIn("TT+Elite+Series",client.calls[1][0])
            cards={card(1)[0]:card(1)}
            for i in range(2,18):
                row=card(i)
                row[1]=f"2026-12-18T{i:02}:00:00+00:00"
                row[4:6]=[3,1]
                row[7]="final"
                cards[row[0]]=row
            write_once(root/"official.json",cards)
            write_once(root/"history.json",{})
            folder=root/"elite-fortuna-sk-2026-12-21"
            receipts=[folder/"board.json",folder/"results.json"]
            report,today,score=publish(root,receipts,CUT,code="elite")
            self.assertEqual(report["history_count"],16)
            self.assertEqual(report["board"][0]["history_a"],16)
            self.assertEqual(len(today),1)
            self.assertNotIn("totals_research",today[0])
            self.assertEqual(today[0]["official"]["ids"],card(1)[8:10])
            self.assertIn(ELITE,score["paired"])
            from datetime import timedelta
            later=CUT+timedelta(seconds=1)
            with self.assertRaises(ValueError):
                publish(root,receipts[:1],later,code="elite")
            second,issued,_=publish(root,receipts[:1],later,code="elite",board_only=True)
            self.assertEqual(len(issued),1)
            self.assertEqual(len(second["board"]),1)
            self.assertFalse(second["top"])
