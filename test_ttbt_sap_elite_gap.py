import unittest
from datetime import datetime, timezone
from unittest.mock import patch
import ttbt_sap_elite_gap as g
import ttbt_sap_identity_pilot as sap
import sportmicro_elite_probe as elite

NOW=datetime(2027,1,2,12,tzinfo=timezone.utc)
RESET="2027-01-03T00:00:00Z"
STAMP=datetime(2026,10,18,4,0,tzinfo=timezone.utc)
STAMP2=STAMP.replace(hour=5)
NAMES=("Alpha Player","Beta Player")
POINTS=((11,5),(11,6),(11,7))
def ref(mid,t,points):
    return dict(id=str(mid),time=t,names=tuple(map(sap.normalize_name,NAMES)),players=("o:1","o:2"),
                score=(3,0),points=points)
def event(mid,t,reverse=False):
    teams=[{"name":NAMES[0],"id":101},{"name":NAMES[1],"id":102}]
    scores=[dict(current=3,period1=11,period2=11,period3=11),
            dict(current=0,period1=5,period2=6,period3=7)]
    if reverse:
        teams.reverse();scores.reverse()
    return dict(id=mid,startTimestamp=int(t.timestamp()),
                tournament={"uniqueTournament":{"id":19041,"name":"TT Elite Series"},
                            "category":{"name":"Poland"}},
                status={"type":"finished"},homeTeam=teams[0],awayTeam=teams[1],
                homeScore=scores[0],awayScore=scores[1])
def mock(pages,drift=False,plan="Free"):
    calls=[]
    def request(key,path):
        calls.append(path)
        if path==g.STATUS:
            return dict(success=True,account={"plan":plan},usage={"daily_limit":100,"remaining":100,
                   "requests_today":0,"reset_at":RESET}),{}
        payload=pages[len(calls)-2]
        return payload,{"x-ratelimit-limit":"100","x-ratelimit-remaining":str(100-(10 if drift else len(calls)-1)),
                         "x-ratelimit-reset":RESET}
    return calls,request
class Tests(unittest.TestCase):
    def run_probe(self,pages,**kwargs):
        calls,request=mock(pages,**kwargs)
        report={"attempts":0,"reserved_day":"2027-01-02"}
        out=g.execute([ref(1,STAMP,POINTS),ref(2,STAMP2,None)],"mock",report,request,lambda:NOW)
        return out,calls
    def test_exact_anchor_reversed_gap(self):
        out,calls=self.run_probe([{"events":[event(11,STAMP)],"hasMore":True,"page":1},
                                  {"events":[event(12,STAMP2,True)],"hasMore":False,"page":2}])
        self.assertEqual(calls,[g.STATUS,*g.ROUTES])
        self.assertEqual(out["status"],"completed_research")
        self.assertEqual(out["counts"]["anchored_gap_candidates"],1)
        self.assertTrue(out["pagination_terminal_proven"])
    def test_one_page_no_speculation(self):
        out,calls=self.run_probe([{"events":[event(11,STAMP)]}])
        self.assertEqual(calls,[g.STATUS,g.ROUTES[0]])
        self.assertFalse(out["pagination_terminal_proven"])
    def test_cap_3_no_third_page(self):
        out,calls=self.run_probe([{"events":[],"hasMore":True},{"events":[],"hasMore":True}])
        self.assertEqual(len(calls),3);self.assertEqual(out["reason"],"incomplete_capture")
        self.assertNotIn("counts",out)
    def test_partial(self):
        out,calls=self.run_probe([{"events":[],"partial":True}])
        self.assertEqual(len(calls),2);self.assertEqual(out["reason"],"partial_schedule")
    def test_paid(self):
        out,calls=self.run_probe([],plan="Pro")
        self.assertEqual(calls,[g.STATUS]);self.assertEqual(out["reason"],"not_free_plan")
    def test_quota_drift(self):
        out,calls=self.run_probe([{"events":[]}],drift=True)
        self.assertEqual(len(calls),2);self.assertEqual(out["reason"],"quota_drift")
    def test_duplicate(self):
        out,calls=self.run_probe([{"events":[event(11,STAMP),event(11,STAMP2)]}])
        self.assertEqual(out["reason"],"duplicate_event");self.assertNotIn("counts",out)
    def test_identity_conflict(self):
        out,calls=self.run_probe([{"events":[event(11,STAMP),event(12,STAMP)]}])
        self.assertEqual(out["reason"],"duplicate_identity")
    def test_wrong_league(self):
        e=event(11,STAMP);e["tournament"]["uniqueTournament"]["id"]=1
        out,calls=self.run_probe([{"events":[e]}])
        self.assertEqual(out["reason"],"tournament_conflict")
    def test_unanchored_held(self):
        out,calls=self.run_probe([{"events":[event(12,STAMP2)],"hasMore":False}])
        self.assertEqual(out["counts"]["held_unproven_player_id"],1)
        self.assertEqual(out["counts"]["gaps_remaining_if_approved"],1)
    def test_wrong_score_held(self):
        e=event(11,STAMP);e["awayScore"]["period1"]=7
        out,calls=self.run_probe([{"events":[e,event(12,STAMP2)],"hasMore":False}])
        self.assertEqual(out["counts"]["anchor_points_conflict"],1)
        self.assertEqual(out["counts"]["held_unproven_player_id"],1)
    def test_nonfinished_not_accepted(self):
        e=event(12,STAMP2);e["status"]["type"]="inprogress"
        out,calls=self.run_probe([{"events":[event(11,STAMP),e]}])
        self.assertEqual(out["counts"]["unusable"],1)
        self.assertEqual(out["counts"]["gaps_remaining_if_approved"],1)
    def test_post_clinch_set_unusable(self):
        e=event(12,STAMP2)
        e["homeScore"]["period4"]=5;e["awayScore"]["period4"]=11
        e["awayScore"]["current"]=1
        out,calls=self.run_probe([{"events":[event(11,STAMP),e]}])
        self.assertEqual(out["counts"]["unusable"],1)
        self.assertEqual(out["counts"]["gaps_remaining_if_approved"],1)
    def test_explicit_abandonment_code_or_reason_unusable(self):
        for status in ({"type":"finished","description":"Retired","code":100},
                       {"type":"finished","reason":"Walkover"},
                       {"type":"finished","code":80},
                       {"type":"finished","description":"Abandoned"}):
            with self.subTest(status=status):
                e=event(12,STAMP2);e["status"]=status
                out,calls=self.run_probe([{"events":[event(11,STAMP),e]}])
                self.assertEqual(out["counts"]["unusable"],1)
                self.assertEqual(out["counts"]["gaps_remaining_if_approved"],1)
    def test_wrong_winner_code_unusable(self):
        e=event(12,STAMP2);e["winnerCode"]=2
        out,calls=self.run_probe([{"events":[event(11,STAMP),e]}])
        self.assertEqual(out["counts"]["unusable"],1)
    def test_explicit_ended_and_winner_accepted(self):
        e=event(12,STAMP2);e["status"]={"type":"finished","code":100,"description":"Ended"}
        e["winnerCode"]=1
        out,calls=self.run_probe([{"events":[event(11,STAMP),e]}])
        self.assertEqual(out["counts"]["anchored_gap_candidates"],1)
    def test_contradictory_pagination_no_second_page(self):
        for page in ({"events":[],"hasMore":True,"has_more":False},
                     {"events":[],"has_more":True,"totalPages":1}):
            with self.subTest(page=page):
                out,calls=self.run_probe([page])
                self.assertEqual(out["reason"],"page_metadata_conflict")
                self.assertEqual(len(calls),2)
    def test_total_pages_change_rejected(self):
        out,calls=self.run_probe([{"events":[],"totalPages":2},{"events":[],"totalPages":3}])
        self.assertEqual(len(calls),3)
        self.assertEqual(out["reason"],"page_metadata_conflict")
        self.assertNotIn("counts",out)
    def test_known_more_than_two_pages_stops_early(self):
        out,calls=self.run_probe([{"events":[],"totalPages":3}])
        self.assertEqual(len(calls),2)
        self.assertEqual(out["reason"],"page_cap_insufficient")
    def test_default_off_and_old_approval(self):
        self.assertFalse(g.allowed({}))
        e=dict(GITHUB_REPOSITORY="BackstageTalks/TTBT2",GITHUB_REF="refs/heads/main",
               GITHUB_EVENT_NAME="workflow_dispatch",GITHUB_RUN_ATTEMPT="1",SPORT_SPLIT_ENABLED="on",
               DATA_REPO="BackstageTalks/TTBT",TTBT_SAP_ELITE_GAP_ENABLED="on",
               SAP_PILOT_APPROVAL=g.APPROVAL,SAP_FREE_NO_TOPUP_CONFIRMED="true",
               SAP_NO_PRIOR_OCT18_CONFIRMED="true",GITHUB_SHA="a"*40,SAP_APPROVED_SHA="a"*40,GITHUB_RUN_ID="1")
        self.assertTrue(g.allowed(e));e["SAP_NO_PRIOR_OCT18_CONFIRMED"]="false"
        self.assertFalse(g.allowed(e))
        e["SAP_NO_PRIOR_OCT18_CONFIRMED"]="true";e["SAP_PILOT_APPROVAL"]=sap.APPROVAL
        self.assertFalse(g.allowed(e))
if __name__=="__main__":
    unittest.main()
