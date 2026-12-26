import tempfile
import unittest
from unittest.mock import patch
import ttbt_ledger
from pathlib import Path
from urllib.error import HTTPError, URLError
from test_pulse_daily import FakeOpen, board
from test_pulsescore import CUT, SEEN, final, fixture
from ttbt_run import RetryOnce
from ttbt_ledger import evaluate, load, merge, publish, write_once, timedelta
from ttbt_pulsescore import normalize
from urllib.request import Request


class Pipeline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        reports = root/"synthetic_reports"
        reports.mkdir()
        write_once(reports/"czech-top.json", {"train_2024":{str(k):{"points":73,"sets":4,"over_3_5":.5} for k in range(5,9)}})
        p = patch.object(ttbt_ledger,"REPORTS",reports)
        p.start()
        self.addCleanup(p.stop)
        rows = []
        for i in range(16):
            row = final()
            row.update(eventId=f"ufo:mtch:test-{i}", betradarId=str(500+i))
            rows.append(row)
        game = fixture()
        game["markets"][0]["selections"][0]["odds"]="2.8"
        self.paths = [root/"results.json", root/"board.json"]
        for path, body in zip(self.paths, (dict(results=rows,limit=20,page=1,hasNextPage=False),
                                           dict(events=[game],total=1))):
            write_once(path, dict(observed_utc=SEEN, body=body))
        write_once(root/"history.json", {})

    def test_issue_repeat_and_stale(self):
        report, today, score = publish(self.root, self.paths, CUT)
        self.assertEqual(len(today), 1)
        self.assertEqual(len(report["shadow"]), 1)
        self.assertNotIn("value", report)
        second, today, score = publish(self.root, self.paths, CUT+timedelta(seconds=1))
        self.assertEqual(second["top"], [])
        self.assertEqual(len(today), 1)
        self.assertEqual(score["pending"], 1)
        self.assertIsNone(score["roi"])

    def test_stale_board(self):
        raw = load(self.paths[1])
        raw["body"]["events"][0]["startTime"] = "2026-12-21T15:00:00Z"
        path = self.root/"later.json"
        write_once(path, raw)
        report, today, _ = publish(self.root,[self.paths[0],path],CUT+timedelta(minutes=10))
        self.assertFalse(today)
        self.assertFalse(report["shadow"])

    def test_settlement(self):
        rows, _, _ = normalize(self.paths,"czech",CUT)
        r = rows[0]
        pick = dict(start_utc=r[1], player_a=r[2], player_b=r[3], betradar_id=r[12],
                    selection=r[2], odds=1.8, probability=.7, market_probability=.55)
        history = merge({}, rows)
        score = evaluate({r[0]:pick},history,CUT)
        self.assertAlmostEqual(score["roi"], .8)
        self.assertLess(score["model_log_loss"],score["market_log_loss"])
        with self.assertRaises(ValueError):
            merge(history, [r[:4]+[1,3]+r[6:]])
        pick["betradar_id"] = "wrong"
        with self.assertRaises(ValueError):
            evaluate({r[0]:pick},history,CUT)

    def test_retry_budget(self):
        req = Request("https://example.org")
        client = FakeOpen(URLError("timeout"), board(), URLError("timeout"))
        retry = RetryOnce(self.root, client, lambda _: None)
        retry.open(req, 5).close()
        with self.assertRaises(URLError):
            retry.open(req, 5)
        self.assertEqual(len(client.calls),3)
        client = FakeOpen(HTTPError(req.full_url,429,"",{},None))
        with self.assertRaises(HTTPError):
            RetryOnce(self.root,client).open(req,5)
        self.assertEqual(len(client.calls),1)

    def test_preview_fails_closed(self):
        from ttbt_ledger import preview
        _, today, _ = publish(self.root,self.paths,CUT)
        _, fixtures, _ = normalize(self.paths,"czech",CUT)
        feed = preview(today,fixtures,CUT)
        self.assertEqual(len(feed["top"]),1)
        self.assertNotIn("totals_research",feed["top"][0])
        self.assertNotIn("value",feed)
        self.assertFalse(preview(today,fixtures,CUT+timedelta(minutes=5))["top"])
        fixtures[0][6] = "1.51"
        self.assertFalse(preview(today,fixtures,CUT)["top"])

    def test_no_edge_requirement(self):
        path = self.root/"short.json"
        game = fixture()
        game["markets"][0]["selections"][0]["odds"]="2.35"
        game["markets"][0]["selections"][1]["odds"]="1.50"
        write_once(path,dict(observed_utc=SEEN,body=dict(events=[game],total=1)))
        _, today, _ = publish(self.root,[self.paths[0],path],CUT)
        self.assertGreaterEqual(today[0]["probability"],.60)
        self.assertLess(today[0]["odds"]*today[0]["probability"],1)

    def test_paged_budget(self):
        from ttbt_pulse_daily import capture
        from test_pulse_daily import page
        pages = [dict(page(),page=i) for i in range(1,4)]
        client = FakeOpen(URLError("timeout"),board(),*pages)
        manifest = capture(self.root, {"PULSE_PRO":"test"},RetryOnce(self.root,client,lambda _:None),
                           now=lambda:CUT,pause=lambda _:None,pages=3)
        self.assertEqual(manifest["status"],"complete")
        self.assertEqual(len(client.calls),5)
        self.assertIn("page=3",client.calls[-1][0])

    def test_pagination_stops(self):
        from ttbt_pulse_daily import capture
        from test_pulse_daily import page
        client = FakeOpen(board(),dict(page(),hasNextPage=False))
        manifest = capture(self.root, {"PULSE_PRO":"test"},client,now=lambda:CUT,pause=lambda _:None,pages=3)
        self.assertEqual(manifest["status"],"complete")
        self.assertEqual(len(client.calls),2)

    def test_complete_board_and_frozen_quotes(self):
        report, today, _ = publish(self.root,self.paths,CUT)
        item = report["board"][0]
        self.assertEqual(item["match_name"],"A. – B.")
        self.assertEqual(item["decision"],"issued")
        self.assertEqual(item["forecast"]["issued_at_utc"],CUT.isoformat())
        self.assertEqual((item["odds_a"],item["odds_b"]),(1.8,2.8))
        self.assertIn("recent_sets",item["forecast"])
        second, _, _ = publish(self.root,self.paths,CUT+timedelta(seconds=1))
        self.assertEqual(second["board"][0]["decision"],"previously_issued")
        self.assertEqual(len(second["board"]),1)

    def test_cold_board_no_fake_probability(self):
        path = self.root/"cold.json"
        game = fixture()
        game["away"] = "Cold"
        game["markets"][0]["selections"][0]["rawName"]="Cold"
        write_once(path,dict(observed_utc=SEEN,body=dict(events=[game],total=1)))
        report,_,_ = publish(self.root,[self.paths[0],path],CUT)
        row = report["board"][0]
        self.assertEqual(row["history_b"],0)
        self.assertIsNone(row["forecast"])
        self.assertEqual(row["decision"],"not_eligible")
        self.assertGreater(row["market_a"],0)

    def test_two_team_lookups_and_stop(self):
        from ttbt_pulse_daily import capture
        from test_pulse_daily import page
        client = FakeOpen(board(),dict(page(),hasNextPage=False),page(),page())
        manifest = capture(self.root, {"PULSE_PRO":"test"},client,now=lambda:CUT,pause=lambda _:None,
                           pages=3,select_players=lambda *_:["A B","C."])
        self.assertEqual(manifest["targets"],["A B","C."])
        self.assertIn("team=A+B",client.calls[2][0])
        self.assertEqual(len(client.calls),4)

    def test_target_rotation(self):
        from ttbt_coverage import targets
        early = CUT-timedelta(minutes=5)
        self.assertEqual(targets({},self.paths[1],early,set()),["A.","B."])
        self.assertEqual(targets({},self.paths[1],early,{"a."}),["B."])
