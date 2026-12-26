import gzip
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from ttbt import parse_time
from ttbt_pulsescore import normalize, match_score, moneyline

SEEN = "2026-12-21T12:50:00Z"
CUT = parse_time("2026-12-21T12:55:00Z")
START = "2026-12-21T13:00:00Z"


def market():
    return {"canonicalMarket":"MATCH_RESULT","period":"FULL_TIME","isActive":True,"suspended":False,
            "marketId":"ufo:mkt:test-000","selections":[
            {"canonicalOutcome":"AWAY","rawName":"B.","odds":"2.1","isActive":True,
             "suspended":False,"selectionId":"ufo:opt:test-1"},
            {"canonicalOutcome":"HOME","rawName":"A.","odds":"1.8","isActive":True,
             "suspended":False,"selectionId":"ufo:opt:test-2"}]}


def fixture():
    return {"eventId":"ufo:mtch:test","sport":"table_tennis","league":"Czech Liga Pro - muži",
            "home":"A.","away":"B.","live":False,"betradarId":"123","startTime":START,
            "updatedAt":"2026-12-21T12:49:00Z",
            "slug":"/stavkovanie/stolny-tenis/cesko-4/test","markets":[market()]}


def final():
    f=fixture()
    f.update({"eventId":"ufo:mtch:test-final","betradarId":"999","startTime":"2026-12-19T13:00:00Z","updatedAt":"2026-12-19T13:55:00Z",
              "score":{"home":"3","away":"1"},"periodScores":{"home":[11,12,4,11],"away":[9,10,11,5]},
              "settlement":{"source":"fortuna_sk_results","state":"final","final":True,
                            "inPlay":False,"finalAt":"2026-12-19T13:45:00Z"}})
    return f


class PulseTests(unittest.TestCase):
    def test_validate_market_and_selection_flags(self):
        f=fixture()
        self.assertEqual(moneyline(f,("A.","B."))[:2],("1.8","2.1"))
        for key,value in (("canonicalOutcome","HOME"),("suspended",True),("rawName","A."),
                          ("odds","NaN"),("isActive",False)):
            f=fixture()
            f["markets"][0]["selections"][0][key]=value
            self.assertIsNone(moneyline(f,("A.","B.")))
        f=fixture()
        f["markets"].append(market())
        self.assertIsNone(moneyline(f,("A.","B.")))

    def test_final_strict_scores_and_source(self):
        f=final()
        def checked():
            return match_score(f,parse_time(f["startTime"]),parse_time(f["updatedAt"]),parse_time(SEEN))
        self.assertEqual(checked()[:2],(3,1))
        f["periodScores"]["away"][1]=11
        self.assertIsNone(checked())
        f=final()
        f["settlement"]["source"]="other_provider"
        self.assertIsNone(checked())
        f=final()
        f["settlement"]["finalAt"]="2026-12-19T14:00:00Z"
        self.assertIsNone(checked())

    def test_receipt_zip_and_gzip_league_scope(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"vendor.zip"
            with zipfile.ZipFile(p,"w") as z:
                z.writestr("board.json.gz",gzip.compress(json.dumps({"observed_utc":SEEN,"body":{
                    "total":2,"events":[fixture(),{**fixture(),"league":"Setka Cup - muži"}]}}).encode()))
                z.writestr("past.json",json.dumps({"observed_utc":SEEN,"body":{"page":1,"limit":20,
                    "hasNextPage":True,"results":[final()]}}))
            done,up,audit=normalize([p],"czech",CUT)
            self.assertEqual(len(done),1)
            self.assertEqual(len(up),1)
            self.assertEqual(up[0][6:9],["1.8","2.1","2026-12-21T12:49:00+00:00"])
            self.assertEqual(up[0][10:14],["Fortuna SK","2026-12-21T12:50:00+00:00",
                                          "2026-12-21T12:49:00+00:00","123"])
            self.assertEqual(audit["counts"]["other_league_or_sport"],1)
            self.assertNotIn("odds_a",done[0])

    def test_cutoff_live_stale_and_conflicting_provider_id(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"board.json"
            f=fixture()
            one={**f,"eventId":"ufo:mtch:stale","betradarId":"125",
                 "updatedAt":"2026-12-21T00:00:00Z"}
            two={**f,"eventId":"ufo:mtch:live","betradarId":"126","live":True}
            three={**f,"eventId":"ufo:mtch:different"}
            p.write_text(json.dumps({"observed_utc":SEEN,
                "body":{"total":4,"events":[f,one,two,three]}}))
            done,up,audit=normalize([p],"czech",CUT)
            self.assertEqual(up[0][6:8],["",""])
            self.assertEqual(len(up),1)
            self.assertEqual(audit["counts"]["quarantined_conflicting_ids"],2)
            self.assertEqual(audit["counts"]["live_started_or_outside_24h"],1)
            self.assertEqual(normalize([p],"czech",parse_time("2026-12-21T12:48:00Z"))[2]
                             ["counts"]["receipt_after_cutoff"],1)


if __name__=="__main__":
    unittest.main()
