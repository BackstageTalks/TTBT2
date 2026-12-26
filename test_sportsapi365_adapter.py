import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from ttbt import parse_time, read_history
from ttbt_sportsapi365 import normalize, paired_quote, final_score, mapped_players

CUT = parse_time("2026-12-21T12:15:00Z")
START = parse_time("2026-12-21T12:30:00Z")
SEEN = parse_time("2026-12-21T12:07:04Z")


def quote():
    return {"marketName":"Full time","marketPeriod":"Match","bookmakerName":"bet365","choices":[
        {"name":"1","decimalValue":1.8,"participantId":11,"quoteState":"current",
         "observedAt":"2026-12-21T12:01:00Z"},
        {"name":"2","decimalValue":"2.10","participantId":22,"quoteState":"current",
         "observedAt":"2026-12-21T12:01:00Z"}]}


def card(status="notstarted",id=7):
    return {"id":id,"tournamentId":57948020,"competitionName":"TT Elite Series","status":status,
            "homeTeam":{"name":"A","id":11},"awayTeam":{"name":"B","id":22},
            "homeScore":{},"awayScore":{},"startTimestamp":int(START.timestamp()),"odds":quote()}


class AdapterTests(unittest.TestCase):
    def test_exact_paired_validity(self):
        p = paired_quote(quote(),11,22,SEEN,CUT,START)
        self.assertEqual(p[:2],("1.8","2.10"))
        self.assertEqual(p[-1],"bet365")
        for field,value in (("participantId",22),("quoteState","live"),
                            ("observedAt","2026-12-21T08:01:00Z"),
                            ("observedAt","2026-12-21T12:08:00Z"),
                            ("decimalValue","NaN")):
            q = quote()
            q["choices"][0][field]=value
            self.assertIsNone(paired_quote(q,11,22,SEEN,CUT,START),field)

    def test_quote_rejects_all_stale_and_non_match_market(self):
        q = quote()
        for c in q["choices"]:
            c["observedAt"]="2026-12-21T01:00:00Z"
        self.assertIsNone(paired_quote(q,11,22,SEEN,CUT,START))
        q = quote()
        q["marketPeriod"]="Set"
        self.assertIsNone(paired_quote(q,11,22,SEEN,CUT,START))
        self.assertIsNone(paired_quote(quote(),11,22,SEEN,CUT,CUT))

    def test_validate_final_scores_and_dont_treat_awards_as_finals(self):
        c = card("finished")
        c["homeScore"]={"current":3,"period1":11,"period2":11,"period3":12}
        c["awayScore"]={"current":0,"period1":9,"period2":9,"period3":10}
        self.assertEqual(final_score(c),(3,0))
        c["awayScore"]["period3"]=11
        self.assertIsNone(final_score(c))

    def test_setka_isolated_snapshot_and_paired_fields(self):
        s = card()
        s.update({"competitionName":"Setka Cup","tournamentId":58976651,"id":2})
        done = {**s,"id":1,"status":"finished","startTimestamp":int((START-dt.timedelta(days=3)).timestamp()),
                "homeScore":{"current":3},"awayScore":{"current":1}}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"page.json"
            p.write_text(json.dumps({"observed_utc":SEEN.isoformat(),
                                     "body":{"page":1,"limit":100,"hasMore":True,"items":[s,done,card()]}}))
            f,up,a = normalize([p],"setka",CUT)
            self.assertEqual(len(f),1)
            self.assertEqual(len(up),1)
            self.assertEqual(up[0][6:9],["1.8","2.10","2026-12-21T12:01:00+00:00"])
            self.assertEqual(up[0][10:13],["sportsapi365-rapid:11","sportsapi365-rapid:22","bet365"])
            self.assertEqual(a["counts"]["wrong_league_or_invalid_event_id"],1)
            self.assertTrue(a["inputs"][0]["has_more"])

    def test_team_history_shape_and_status(self):
        c = card("finished")
        c["startTimestamp"] = int((START-dt.timedelta(days=3)).timestamp())
        c.update({"status":{"type":"finished"},"statusType":"finished",
                  "tournament":{"uniqueTournament":{"id":57948020,"name":"TT Elite Series"}},
                  "homeScore":{"current":3},"awayScore":{"current":1}})
        d = {**c,"id":2,"statusType":"awarded"}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)/"team.json"
            p.write_text(json.dumps({"observed_utc":SEEN.isoformat(),
                                     "body":{"page":1,"limit":100,"hasMore":False,"events":[c,d]}}))
            f,up,a = normalize([p],"elite",CUT)
            self.assertEqual(len(f),1)
            self.assertEqual(up,[])
            self.assertEqual(a["counts"]["team_event_not_verified_final"],1)

    def test_conflicting_double_event_id_is_not_output(self):
        one,two = card(),card()
        two["awayTeam"]={"name":"C","id":999}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"page.json"
            p.write_text(json.dumps({"observed_utc":SEEN.isoformat(),
                                     "body":{"page":1,"limit":100,"hasMore":False,"items":[one,two]}}))
            _,up,a = normalize([p],"elite",CUT)
            self.assertEqual(up,[])
            self.assertEqual(a["counts"]["quarantined_conflicting_ids"],1)

    def test_future_retrieved_results_not_used(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"result.csv"
            p.write_text("event_id,start_utc,player_a,player_b,sets_a,sets_b,competition,status,retrieved_at_utc\n"
                         "feed:1,2026-12-17T01:00Z,A,B,3,2,TT Elite Series,final,2026-12-21T13:00Z\n")
            rows,audit = read_history([],"TT Elite Series",[p],as_of=CUT)
            self.assertEqual(rows,[])
            self.assertEqual(audit.counts["result_retrieval_outside_cutoff"],1)

    def test_crosswalk_rejects_many_to_one(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"map.csv"
            p.write_text("provider_player_id,canonical_player_id\n"
                         "sportsapi365-rapid:11,official-elite:4\nsportsapi365-rapid:22,official-elite:4\n")
            with self.assertRaisesRegex(ValueError,"ambiguous"):
                mapped_players(p)


if __name__ == "__main__":
    unittest.main()
