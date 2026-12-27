import datetime as dt
import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import ttbt_apish_research as m

NOW = dt.datetime(2026, 12, 27, tzinfo=dt.timezone.utc)


def account(left=700):
    return {"success": True, "account": {"status": "active", "unlimited": False},
            "credits": {"free": left, "total": left, "plan": 0, "payg": 0,
                        "free_resets_at": "2027-01-01T00:00:00Z"},
            "plan": None, "spend": {"today": 0, "this_month": 300, "daily_limit": 50,
                                    "monthly_limit": 1000, "period": "UTC"}}, {}


def result(day, left):
    event = {"id": 101, "sport": "table-tennis", "start_time": day+"T10:00:00Z",
             "status": "finished", "home_team": {"id": 1, "name": "Synthetic Alpha"},
             "away_team": {"id": 2, "name": "Synthetic Beta"},
             "home_score": 3, "away_score": 0, "tournament": {"name": "Elite Series"},
             "raw": {"homeScore": {"period1": 11, "period2": 11, "period3": 11},
                     "awayScore": {"period1": 7, "period2": 5, "period3": 8}}}
    return {"date": day, "utc_offset": 0, "credits_used": 1, "count": 1, "events": [event]}, {
            "x-credits-used": "1", "x-credits-remaining": str(left)}


class TestResearch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        p = self.root / "elite/apish/state.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"proof": {"passed": True}}))
        self.addCleanup(self.tmp.cleanup)

    def test_complete(self):
        seq = [account()]
        for i, d in enumerate(m.DAYS):
            seq.extend((account(700-i), result(d, 699-i)))
        with patch.object(m, "response", side_effect=seq) as calls:
            m.reserve(self.root, None, "synthetic", NOW)
            m.collect(self.root, None, "synthetic", lambda: NOW)
            self.assertEqual(calls.call_count, 7)
        receipt = json.loads((self.root/m.RECEIPT).read_text())
        self.assertEqual(receipt["status"], "complete")
        self.assertEqual(len(receipt["completed"]), 3)
        for d in m.DAYS:
            self.assertEqual(json.loads(gzip.decompress((self.root/m.archive(d)).read_bytes()))[0][0], 101)
        with patch.object(m, "response") as calls, self.assertRaises(m.Stop):
            m.reserve(self.root, None, "synthetic", NOW)
        calls.assert_not_called()

    def test_existing_day_not_overwritten(self):
        p = self.root/m.archive(m.DAYS[0])
        p.parent.mkdir()
        p.write_bytes(b"existing")
        with patch.object(m, "response", return_value=account()):
            m.reserve(self.root, None, "synthetic", NOW)
        self.assertEqual(json.loads((self.root/m.RECEIPT).read_text())["days"], list(m.DAYS[1:]))
        self.assertEqual(p.read_bytes(), b"existing")

    def test_paid_pool_rejected(self):
        payload, headers = account()
        payload["credits"]["payg"] = 1
        with patch.object(m, "response", return_value=(payload, headers)), self.assertRaises(m.Stop):
            m.reserve(self.root, None, "synthetic", NOW)
        self.assertFalse((self.root/m.RECEIPT).exists())

    def test_missing_header_stops_sequential(self):
        body, headers = result(m.DAYS[1], 698)
        del headers["x-credits-remaining"]
        with patch.object(m, "response", side_effect=[account(), account(), result(m.DAYS[0], 699),
                                                      account(699), (body, headers)]) as calls:
            m.reserve(self.root, None, "synthetic", NOW)
            with self.assertRaises(m.Stop):
                m.collect(self.root, None, "synthetic", lambda: NOW)
            self.assertEqual(calls.call_count, 5)
        self.assertTrue((self.root/m.archive(m.DAYS[0])).exists())
        self.assertFalse((self.root/m.archive(m.DAYS[1])).exists())
        self.assertFalse((self.root/m.archive(m.DAYS[2])).exists())
        self.assertEqual(json.loads((self.root/m.RECEIPT).read_text())["status"], "stopped")

    def test_wrong_sport_and_count_and_date_fail(self):
        for mutate in (lambda b: b["events"][0].update(sport="tennis"),
                       lambda b: b.update(count=2), lambda b: b.update(date="2000-01-01")):
            body, headers = result(m.DAYS[0], 699)
            mutate(body)
            with patch.object(m, "response", return_value=(body, headers)), self.assertRaises(m.Stop):
                m.fetch(None, "synthetic", m.DAYS[0], 700)

    def test_account_changed_before_charge(self):
        with patch.object(m, "response", side_effect=[account(), account(699)]) as calls:
            m.reserve(self.root, None, "synthetic", NOW)
            with self.assertRaises(m.Stop):
                m.collect(self.root, None, "synthetic", lambda: NOW)
            self.assertEqual(calls.call_count, 2)

    def test_guard_invalid_month_and_limit(self):
        for change in (lambda a: a["credits"].update(free_resets_at="2026-12-01T00:00:00Z"),
                       lambda a: a["spend"].update(daily_limit=2),
                       lambda a: a["spend"].update(monthly_limit=None, daily_limit=None),
                       lambda a: a["spend"].update(monthly_limit=None),
                       lambda a: a["spend"].update(monthly_limit=1001),
                       lambda a: a["spend"].update(daily_limit=1001),
                       lambda a: a["spend"].update(monthly_limit=302),
                       lambda a: a["spend"].update(monthly_limit=True),
                       lambda a: a["credits"].update(plan=1, total=701),
                       lambda a: a["account"].update(unlimited=True)):
            payload, headers = account()
            change(payload)
            with patch.object(m, "response", return_value=(payload, headers)), self.assertRaises(m.Stop):
                m.reserve(self.root, None, "synthetic", NOW)

    def test_explicit_monthly_cap_allows_nullable_daily(self):
        payload, headers = account()
        payload["spend"]["daily_limit"] = None
        with patch.object(m, "response", return_value=(payload, headers)):
            m.reserve(self.root, None, "synthetic", NOW)
        self.assertTrue((self.root/m.RECEIPT).is_file())

if __name__ == "__main__":
    unittest.main()
