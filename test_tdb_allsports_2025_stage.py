import datetime as dt
import gzip
import json
import unittest
from unittest.mock import patch
import ttbt_stage_allsports_2025 as M

T = "2025-08-24T11:00:00+00:00"
PTS = [[11, 5], [11, 9], [11, 7]]
A = [101, T, "Alfa Peter", "Beta Tomas", "Czech Liga Pro Czech Republic", "finished", [3,0], PTS, [11,12]]
REF = ["a"*64, "a"*64+":10"]

def b(names=None, source=REF, t=T, points=PTS, sets=None):
    return {"league":"Czech Liga Pro", "scheduled_utc":t, "names":names or A[2:4],
            "sets":sets or [3,0], "points":points, "betdone_ref":source}

class Stage(unittest.TestCase):
    def fact(self, row=A):
        return M.fact(row,"1369","2025-08-24")
    def test_exact(self):
        rows,r = M.classify([self.fact()],[b()])
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["classification"],"exact_betdone_identity_candidate")
        self.assertEqual(rows[0]["betdone_ref"],REF)
        self.assertFalse(rows[0]["canonical_ready"])
    def test_reversed(self):
        rows,_ = M.classify([self.fact()],[b(names=A[2:4][::-1],points=[p[::-1] for p in PTS],sets=[0,3])])
        self.assertTrue(rows[0]["reversed_betdone"])
    def test_initial_never_links(self):
        rows,r = M.classify([self.fact()],[b(names=["Alfa P",A[3]])])
        self.assertEqual(rows,[])
        self.assertEqual(r["Czech Liga Pro"]["held_compatible_or_conflict"],1)
    def test_same_initials_not_full_name(self):
        alt=A.copy();alt[2]="Alfa P"
        rows,_=M.classify([self.fact(alt)],[b(names=["Alfa P", A[3]])])
        self.assertEqual(rows,[])
    def test_same_time_partial_identity_held(self):
        rows,_=M.classify([self.fact()],[b(names=["Alfa Peter", "Gamma Rado"],points=[[11,0],*PTS[1:]])])
        self.assertEqual(rows,[])
    def test_accent_and_order(self):
        rows,_ = M.classify([self.fact()],[b(names=["Péter Alfa","Tomás Beta"])])
        self.assertEqual(rows[0]["classification"],"exact_betdone_identity_candidate")
    def test_conflicting_points_and_time(self):
        rows,r = M.classify([self.fact()],[b(points=[[11,0],*PTS[1:]],t=T.replace("11:00","11:05"))])
        self.assertEqual(rows,[])
        self.assertEqual(r["Czech Liga Pro"]["held_compatible_or_conflict"],1)
    def test_source_only(self):
        rows,r = M.classify([self.fact()],[b(names=["Gamma Lukas","Delta Rado"],t=T.replace("11:00","11:05"))])
        self.assertEqual(rows[0]["classification"],"source_only_vs_betdone")
        self.assertNotIn("betdone_ref",rows[0])
    def test_exact_duplicate_event_and_simultaneous(self):
        alt = A.copy()
        alt[0] = 102
        alt[8] = [11,14]
        rows,r = M.classify([self.fact(),self.fact(alt),self.fact()],[])
        self.assertEqual(rows,[])
        self.assertEqual(r["Czech Liga Pro"]["held_duplicate_or_simultaneous"],3)
    def test_names_separate_ids_same_time_held(self):
        alt=A.copy();alt[0]=102;alt[8]=[13,14]
        rows,_=M.classify([self.fact(),self.fact(alt)],[])
        self.assertEqual(rows,[])
    def test_multiple_target_refs_held(self):
        rows,_=M.classify([self.fact()],[b(),b(source=["b"*64,"b"*64+":20"])])
        self.assertEqual(rows,[])
    def test_bad_native_id_and_vector(self):
        for changed in ({8:[11,11]}, {7:[[11,10],*PTS[1:]]}, {6:[2,3]}):
            alt=A.copy()
            for k,v in changed.items():alt[k]=v
            with self.assertRaises(M.Stop):self.fact(alt)
    def test_wrong_category_and_neighbor_day(self):
        self.assertIsNone(M.fact(A,"1713","2025-08-24"))
        self.assertIsNone(M.fact(A,"1369","2025-08-25"))
    def test_guard(self):
        d="a"*64; sha="b"*40
        env={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
             "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1",
             "SPORT_SPLIT_ENABLED":"on","DATA_REPO":"BackstageTalks/TTBT",
             "TTBT_ALLSPORTS_2025_STAGE_ENABLED":"on","OWNER_APPROVAL":M.APPROVAL,
             "APPROVED_MAIN_SHA":sha,"GITHUB_SHA":sha,"APPROVED_INPUTS_SHA256":d}
        M.guard(env,d)
        for k in env:
            bad=dict(env);bad.pop(k)
            with self.assertRaises(M.Stop):M.guard(bad,d)
    def test_betdone_ref_and_no_odds(self):
        h="source_row,source_sha256,league,country,scheduled_utc,home_name,away_name,sets_home,sets_away,set_scores,home_open_source,home_close_source,away_open_source,away_close_source,odds_quality,canonical_ready"
        line=f'{REF[1]},{REF[0]},Czech Liga Pro,CZ,{T},Alfa Peter,Beta Tomas,3,0,11-5 11-9 11-7,1.3,1.4,2.0,2.1,ok,false'
        rows=M.from_bet(gzip.compress((h+"\n"+line+"\n").encode()),"Czech Liga Pro")
        self.assertEqual(rows,[b()])
    def test_cli_dry_never_writes(self):
        with patch.object(M,"reconstruct",return_value=(b"a",{"inputs_sha256":"a"*64})),patch.object(M,"write_stage") as write,patch("builtins.print"):
            self.assertEqual(M.main([]),0)
            write.assert_not_called()
    def test_cli_perform_requires_guard(self):
        with patch.object(M,"reconstruct",return_value=(b"a",{"inputs_sha256":"a"*64})),patch.object(M,"write_stage") as write,patch("builtins.print"):
            self.assertEqual(M.main(["--perform"]),2)
            write.assert_not_called()
