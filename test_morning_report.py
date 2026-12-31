import unittest
from collections import Counter
import ttbt_leagues as league
from ttbt_budget import ahead_of_pace
from ttbt_morning_report import summarize
from test_leagues import games, event, NOW, RULE, offer


class GateTests(unittest.TestCase):
    def test_pace(self):
        self.assertTrue(ahead_of_pace(17, "2027-01-01-h0800"))
        self.assertFalse(ahead_of_pace(500, "2027-01-31-h0800"))

    def test_unchanged_picks(self):
        history, rows = games(), [event(), event(2, live=True), event(3)]
        players = league.Players(history)
        counts, result = Counter(), {}
        league.issue(result, "czech", rows, NOW, league.rate(history, players, NOW),
                     players, RULE, clock=lambda: NOW, counts=counts)
        self.assertEqual(sum(counts.values()), len(rows))
        self.assertEqual(result, offer(rows))
        self.assertEqual(counts["issued"], 1)

    def test_time_and_label(self):
        item = dict(frozen="2027-01-02T06:00:00Z", start="2027-01-02T10:00:00Z",
                    status="won", probability=.8, model="elite-v5-01")
        result = summarize(dict(daily150={"all":{"items":[]}}, winners={"items":[item,dict(item, frozen=item["start"])]}))
        self.assertEqual(result["skipped"]["invalid_time"], 1)
        self.assertEqual(result["groups"]["2027-01/Elite/locks/elite-v5-01"]["hit"], 1)
