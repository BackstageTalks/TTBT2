import datetime as dt
import tempfile
import unittest
from pathlib import Path

from ttbt import Match, Ratings, best_of_five, forecasts, parse_time, read_history, replay, write_json

D = dt.date(2025, 1, 1)
LEAGUE = "TT Elite Series"
HEADER = ("Event date;Event time (UTC);Tournament;Player 1;Player 2;"
          "Match result (sets);Player 1 closing odds;Player 2 closing odds\n")
FIX = "event_id,competition,status,start_utc,player_a,player_b,odds_a,odds_b,observed_at_utc,source\n"
DONE = "event_id,start_utc,player_a,player_b,sets_a,sets_b,competition,status\n"


class EloTests(unittest.TestCase):
    def make(self, id, d, sa, sb):
        return Match(id, D + dt.timedelta(days=d), "a", "b", sa, sb, 1.8, 2.1)

    def test_best_of_five(self):
        self.assertAlmostEqual(best_of_five(.5), .5)
        self.assertAlmostEqual(best_of_five(.6) + best_of_five(.4), 1)
        self.assertGreater(best_of_five(.6), .6)

    def test_no_same_next_day_or_future_leak(self):
        history = [self.make("a",0,3,1), self.make("b",0,3,0), self.make("c",1,3,2),
                   self.make("d",2,3,0)]
        p = [pair for _, pair, _ in replay(history)]
        self.assertEqual(p[:3], [(0.5, 0.5)] * 3)
        self.assertTrue(all(v > .5 for v in p[3]))
        self.assertEqual(p, [pair for _, pair, _ in replay(history + [self.make("e",3,0,3)])][:4])

    def test_within_day_order_invariant(self):
        m1, m2 = self.make("a",0,3,0), self.make("b",0,1,3)
        a,b = Ratings(),Ratings()
        a.apply(D,[m1,m2])
        b.apply(D,[m2,m1])
        self.assertEqual(a.predict("a","b",D), b.predict("a","b",D))

    def test_market_prices_not_model_inputs(self):
        a,b = Ratings(),Ratings()
        a.apply(D,[self.make("x",0,3,0)])
        b.apply(D,[Match("x",D,"a","b",3,0,50,1.02)])
        self.assertEqual(a.predict("a","b",D), b.predict("a","b",D))

    def test_timestamp_require_offset(self):
        with self.assertRaises(ValueError):
            parse_time("2025-01-01T04:00")
        self.assertEqual(parse_time("2025-01-01T04:00+01:00").hour, 3)

    def test_archive_canonicalization_duplicates_and_conflicts(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)/"input.csv"
            f.write_text(HEADER + "01.01.2025;01:30;TT Elite Series;A;B;3:1;1,70;2,1\n"
                         "01.01.2025;01:30;TT Elite Series;b;a;1:3;2,1;1,70\n"
                         "02.01.2025;05:00;TT Elite Series;B;A;3:1;1,9;1,9\n"
                         "02.01.2025;05:00;TT Elite Series;A;B;3:0;1,9;1,9\n"
                         "03.01.2025;01:02;Setka Cup;B;A;3:0;1,9;1,9\n"
                         "04.01.2025;01:30;TT Elite Series;A;B;2:1;1,70;2,1\n")
            matches, audit = read_history([f], LEAGUE)
            self.assertEqual(len(matches), 1)
            self.assertEqual(audit.counts["duplicate"],1)
            self.assertEqual(audit.counts["conflicting_ids"],1)
            self.assertAlmostEqual(matches[0].odds_a, 1.7)
            self.assertEqual((matches[0].sets_a,matches[0].sets_b),(3,1))

    def test_normalized_recent_cannot_overlap_archive(self):
        with tempfile.TemporaryDirectory() as d:
            f,g = Path(d)/"archive.csv",Path(d)/"recent.csv"
            f.write_text(HEADER + "01.01.2025;01:30;TT Elite Series;A;B;3:1;1,70;2,1\n")
            g.write_text(DONE + "provider:1,2025-01-01T02:00:00Z,A,B,1,3,TT Elite Series,final\n")
            with self.assertRaisesRegex(ValueError, "overlap"):
                read_history([f], LEAGUE, [g])

    def test_forecast_missing_started_stale_and_duplicate_excluded(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)/"fixtures.csv"
            def fixture(id, start="2025-01-22T13:00Z", obs="2025-01-22T08:30Z", odd="1.80"):
                return f"{id},TT Elite Series,scheduled,{start},a,b,{odd},2.1,{obs},playground\n"
            f.write_text(FIX + fixture("go") + fixture("same") + fixture("same") +
                         fixture("started","2025-01-22T08:00Z") +
                         fixture("future-observed",obs="2025-01-22T11:00Z") +
                         fixture("stale",obs="2025-01-21T22:00Z") + fixture("missing",odd="") +
                         fixture("too-small",odd="1.40"))
            history=[self.make(str(i),i,3,0) for i in range(18)]
            p = forecasts(history, f, parse_time("2025-01-22T09:00Z"), "elo", LEAGUE, include_model_only=True)
            self.assertEqual([x["event_id"] for x in p["top"]],["go"])
            self.assertEqual(p["skipped"]["missing_paired_odds"],1)
            self.assertEqual(p["forecasts_without_verified_prices"][0]["event_id"],"missing")
            self.assertNotIn("odds",p["forecasts_without_verified_prices"][0])
            self.assertEqual(p["skipped"]["stale_quote_or_outside_horizon"],1)
            self.assertEqual(p["skipped"]["duplicate_fixture_id"],1)
            self.assertEqual(p["skipped"]["started_or_observed_after_cutoff"],2)

    def test_immutable_output(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)/"x.json"
            write_json(f,{"first":True})
            with self.assertRaises(FileExistsError):
                write_json(f,{"second":True})
            self.assertNotIn("second",f.read_text())


if __name__ == "__main__":
    unittest.main()
