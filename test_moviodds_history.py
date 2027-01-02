import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import ttbt_moviodds_history as M

NOW=dt.datetime(2027,1,1,9,0,tzinfo=M.UTC)
DAY=M.DAYS[0]
START=M.instant(DAY+"T10:00:00Z")
POINTS=((11,8),(9,11),(12,10),(11,6))
ROW=dict(fixture_id="12",league="TT Elite Series",home="Adam Testak",away="Bruno Vzorny",
         final_score="3-1",status="finished",finished_at=DAY+"T10:21:00Z",
         periods=[dict(score="%d-%d"%p) for p in POINTS])
A=M.archive_row("elite1","elite",START.isoformat(),"Adam Testak","Bruno Vzorny",(3,1),None)

def answer(*rows,archive="postgres",status=200):
    return dict(state="complete",http_status=status,archive=archive,reported_count=len(rows),results=list(rows))

class Historical(unittest.TestCase):
    def test_valid_and_missing(self):
        r=M.compare(answer(ROW),DAY,[A])
        self.assertEqual(r["canonical_new"],0)
        self.assertEqual(r["leagues"]["elite"]["provisional_missing_points_candidates"],1)
    def test_statuses(self):
        self.assertEqual(M.compare(answer(ROW,archive="memory"),DAY,[A])["status"],"memory_not_archive")
        self.assertEqual(M.compare(dict(state="refused",http_status=503),DAY,[A])["http_status"],503)
        self.assertEqual(M.compare(dict(answer(ROW),reported_count=2),DAY,[A])["status"],"incomplete_payload")
    def test_duplicate_and_invalid(self):
        for row in (dict(ROW,final_score="3-0"),dict(ROW,home="A. Testak"),dict(ROW,finished_at="2026-10-08T10:21:00Z"),
                    dict(ROW,periods=[dict(score="11-8"),dict(score="11-4"),dict(score="11-1"),dict(score="5-11")]),
                    dict(ROW,periods=[dict(score="11-8"),dict(score="11--4"),dict(score="11-1")])):
            self.assertEqual(M.compare(answer(row),DAY,[A])["leagues"]["elite"]["invalid_held"],1)
        self.assertEqual(M.compare(answer(ROW,ROW),DAY,[A])["leagues"]["elite"]["duplicate_id_held"],2)
    def test_orientation(self):
        row=dict(ROW,home=ROW["away"],away=ROW["home"],final_score="1-3",
                 periods=[dict(score="%d-%d"%p[::-1]) for p in POINTS])
        full=(*A[:5],POINTS)
        self.assertEqual(M.compare(answer(row),DAY,[full])["leagues"]["elite"]["existing_vector_agrees"],1)
    def test_collision_and_conflicts(self):
        another=("else",*A[1:])
        self.assertEqual(M.compare(answer(ROW),DAY,[A,another])["leagues"]["elite"]["ambiguous_held"],1)
        self.assertEqual(M.compare(answer(ROW,dict(ROW,fixture_id="13")),DAY,[A])["leagues"]["elite"]["ambiguous_held"],2)
        self.assertEqual(M.compare(answer(ROW),DAY,[(*A[:4],(1,3),None)])["leagues"]["elite"]["score_conflict_held"],1)

class Run(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.state=Path(t.name)
    def test_shared_budget(self):
        M.write(self.state/M.USAGE,dict(month="2027-01",calls=8,checked="2027-01-01T08:30:00Z",waiting=3,settled=2,failed=False))
        r=M.reserve(self.state,3,NOW,NOW,"1")
        self.assertEqual(r["calls_after"],10)
        self.assertEqual(M.read(self.state/M.USAGE),dict(month="2027-01",calls=10,checked="2027-01-01T08:30:00Z",waiting=3,settled=2,failed=False))
        with self.assertRaises(ValueError):
            M.reserve(self.state,3,NOW,NOW,"2")
    def test_no_fabricated_live_status(self):
        M.reserve(self.state,0,NOW,NOW,"1")
        self.assertEqual(M.read(self.state/M.USAGE),dict(month="2027-01",calls=2))
    def test_reject_stale_and_caps(self):
        for used,checked,now in ((4499,NOW,NOW),(0,NOW-dt.timedelta(minutes=11),NOW),
                                (0,NOW.replace(day=31,hour=23,minute=59),NOW.replace(day=31,hour=23,minute=59))):
            with self.assertRaises(ValueError):
                M.reserve(self.state,used,checked,now,"1")
        self.assertFalse((self.state/M.ROOT/"reservation.json").exists())
    def test_pre_reserved_and_stops_429(self):
        M.reserve(self.state,0,NOW,NOW,"1")
        calls=[]
        def fetch(day,key):
            calls.append(day)
            self.assertEqual(M.read(self.state/M.USAGE)["calls"],2)
            return dict(state="refused",http_status=429)
        with patch.object(M,"baseline",return_value=[A]):
            self.assertEqual(M.collect(self.state,"1","test",fetch,lambda:NOW),1)
        self.assertEqual(calls,[DAY])
        self.assertEqual(M.read(self.state/M.ROOT/"report.json")["calls"],1)
    def test_both_dates_and_no_api_after_replay(self):
        M.reserve(self.state,0,NOW,NOW,"1")
        calls=[]
        def fetch(day,key):
            calls.append(day)
            return answer()
        with patch.object(M,"baseline",return_value=[]):
            self.assertEqual(M.collect(self.state,"1","test",fetch,lambda:NOW),0)
            with self.assertRaises(ValueError):
                M.collect(self.state,"1","test",fetch,lambda:NOW)
        self.assertEqual(calls,list(M.DAYS))
    def test_bad_quota_stops(self):
        M.reserve(self.state,0,NOW,NOW,"1")
        calls=[]
        def fetch(day,key):
            calls.append(day)
            return dict(answer(),quota=dict(limit=5000,remaining=0))
        with patch.object(M,"baseline",return_value=[]):
            self.assertEqual(M.collect(self.state,"1","test",fetch,lambda:NOW),1)
        self.assertEqual(calls,[DAY])
    def test_no_contact_without_reservation(self):
        with patch.object(M,"baseline",return_value=[]):
            with self.assertRaises(FileNotFoundError):
                M.collect(self.state,"1","test",lambda *_: self.fail("provider call"),lambda:NOW)

if __name__=="__main__":
    unittest.main()
