import datetime as dt
import unittest
from urllib.error import HTTPError
from sportsapi365_probe import RAPID_KEYS, accounts, build_plan, cards, fetch, read_page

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

    def test_keys_skip_blank_and_repeated(self):
        env={"SPORTSAPI365_RAPIDAPI_KEY":"a","RAPIDAPI_KEY_HBTBT":"a","RAPIDAPI_KEY_TTTBT":" t "}
        self.assertEqual(accounts("rapid",env),[("main","a"),("TTTBT","t")])
        self.assertEqual(accounts("rapid",{}),[])
        with open(".github/workflows/sportsapi365-manual.yml") as flow:
            text=flow.read()
        for name in RAPID_KEYS.values():
            self.assertIn(f"          {name}: ${{{{ secrets.",text)

    def read(self,answers,keys):
        used=[]
        class Answer:
            def __init__(self,left): self.headers={"x-ratelimit-requests-remaining":left}
            def __enter__(self): return self
            def __exit__(self,*a): return False
            def read(self,n): return b"{}"
        class Opener:
            def open(self,req,timeout):
                used.append(req.get_header("X-rapidapi-key"))
                answer=answers.pop(0)
                if isinstance(answer,int):
                    raise HTTPError("https://x.test",answer,"no",{},None)
                return Answer(answer)
        report={"requests_attempted":0,"requests_by_key":{},"remaining_by_key":{},"refused_keys":{}}
        return used,report,lambda: fetch(Opener(),"https://x.test",keys,"X-RapidAPI-Key",{},report)

    def test_refused_or_exhausted_key_moves_on_once(self):
        used,report,go=self.read([429,"1","0","49"],[("main","a"),("HBTBT","b"),("TTTBT","c")])
        for _ in range(3):
            go()
        self.assertEqual(used,["a","b","b","c"])
        self.assertEqual(report["refused_keys"],{"main":429})
        self.assertEqual(report["requests_by_key"],{"main":1,"HBTBT":2,"TTTBT":1})
        self.assertNotIn("'a'",str(report))

    def test_other_error_or_last_key_stops(self):
        for answers,keys in (([500],[("main","a"),("HBTBT","b")]),([403],[("main","a")])):
            used,_,go=self.read(answers,keys)
            with self.assertRaises(HTTPError):
                go()
            self.assertEqual(len(used),1)

    def test_cards_keep_only_this_league(self):
        item={"tournamentId":TID,"competitionName":LEAGUE,"id":1,"homeTeam":{"id":5,"name":"A","x":1},"odds":{"a":1}}
        out=cards({"items":[item,{**item,"tournamentId":9}]},TID,LEAGUE)
        self.assertEqual(len(out),1)
        self.assertEqual(out[0]["homeTeam"],{"id":5,"name":"A"})
        self.assertNotIn("odds",out[0])


if __name__ == "__main__":
    unittest.main()
