import datetime as dt
import unittest
from sportsapi365_probe import build_plan, read_page

DAY=dt.date(2026,12,21)
LEAGUE="TT Elite Series"
TID=15


class ProbeTests(unittest.TestCase):
    def test_limit_no_credentials_in_plan(self):
        plan=build_plan(TID,DAY,DAY,"notstarted",4,"rapid")
        self.assertEqual(len(plan),4)
        self.assertIn("include=odds",plan[3])
        self.assertIn("tournamentId=15",plan[0])
        self.assertNotIn("key",plan[0].lower())
        with self.assertRaises(ValueError):
            build_plan(TID,DAY,DAY,"notstarted",5,"direct")

    def test_validate_status_league_and_do_not_claim_priced(self):
        ts=int(dt.datetime(2026,12,21,12,tzinfo=dt.timezone.utc).timestamp())
        event={"tournamentId": TID,"competitionName": LEAGUE,"id":1,
               "status":"notstarted","startTimestamp":ts,"odds":{"unverified":1.5}}
        payload={"page":1,"hasMore":False,"items":[event,event,{**event,"id":2,"competitionName":"Setka Cup"},
                                                 {**event,"id":3,"status":"inprogress"}]}
        counts,more=read_page(payload,TID,LEAGUE,"notstarted",1,(DAY,DAY))
        self.assertFalse(more)
        self.assertEqual(counts["matched_event_cards"],1)
        self.assertEqual(counts["duplicate_events"],1)
        self.assertEqual(counts["league_or_tournament_rejected"],1)
        self.assertEqual(counts["status_rejected"],1)
        self.assertEqual(counts["odds_summary_present_not_validated"],1)

    def test_error_envelope_fails(self):
        with self.assertRaises(ValueError):
            read_page({"error":"denied"},TID,LEAGUE,"finished",1,(DAY,DAY))


if __name__ == "__main__":
    unittest.main()
