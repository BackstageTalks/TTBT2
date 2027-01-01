import datetime as dt
import json
from pathlib import Path
import unittest
from unittest.mock import patch,Mock
import ttbt_allsports_elite_gap as m

NOW=dt.datetime(2027,1,1,11,tzinfo=m.UTC)
def event(day=m.DAYS[0],mid=11,home="Example One",away="Example Two"):
    return dict(id=mid,startTimestamp=int(dt.datetime.fromisoformat(day+"T10:00:00+00:00").timestamp()),
        tournament=dict(name="TT Elite Series",category=dict(name="Poland",id=1340)),status=dict(type="finished"),
        homeTeam=dict(id=21,name=home),awayTeam=dict(id=22,name=away),
        homeScore=dict(current=3,period1=11,period2=11,period3=11),
        awayScore=dict(current=0,period1=8,period2=6,period3=7))
def card(day=m.DAYS[0]):
    return ["local",day+"T10:00:00+00:00","Example One","Example Two",3,0,"","final",1,2]
def body(day):return json.dumps(dict(events=[event(day,11 if day==m.DAYS[0] else 12)])).encode()
class Pilot(unittest.TestCase):
    def test_strict_normalization(self):
        bad=event(mid=13);bad["tournament"]["category"]["id"]="1340"
        wrong=event(mid=14);wrong["awayScore"]["period1"]=10
        raw,valid,counts=m.normalize([event(),event(m.DAYS[1],12),bad,wrong],m.DAYS[0])
        self.assertEqual(len(raw),4);self.assertEqual(len(valid),1)
        self.assertEqual(counts["adjacent"],1);self.assertEqual(counts["held_category"],1);self.assertEqual(counts["held_invalid"],1)
    def test_new_candidate_only_unique_full_names(self):
        _,v,_=m.normalize([event()],m.DAYS[0])
        archive={"cards":{"a":card()},"scores":{}}
        counts,new=m.compare(archive,{m.DAYS[0]:v})
        self.assertEqual(counts[m.DAYS[0]]["new_point_candidates"],1)
        self.assertFalse(new[0]["canonical_ready"])
        archive["scores"]["a"]=[[11,8],[11,6],[11,7]]
        counts,new=m.compare(archive,{m.DAYS[0]:v})
        self.assertEqual(counts[m.DAYS[0]]["already_held_exact"],1);self.assertEqual(new,[])
        archive["scores"]["a"]=[[11,9],[11,6],[11,7]]
        self.assertEqual(m.compare(archive,{m.DAYS[0]:v})[0][m.DAYS[0]]["conflict_held"],1)
        short=event(home="Example O.")
        _,v,_=m.normalize([short],m.DAYS[0])
        self.assertEqual(m.compare(archive,{m.DAYS[0]:v})[0][m.DAYS[0]]["missing_full_name"],1)
    def test_ambiguous_official_or_native_held(self):
        _,v,_=m.normalize([event()],m.DAYS[0])
        archive={"cards":{"a":card(),"b":card()},"scores":{}}
        counts,new=m.compare(archive,{m.DAYS[0]:v})
        self.assertEqual(counts[m.DAYS[0]]["ambiguous_or_unmatched"],1);self.assertEqual(new,[])
        archive["cards"].pop("b")
        counts,new=m.compare(archive,{m.DAYS[0]:v+v})
        self.assertEqual(counts[m.DAYS[0]]["duplicate_or_conflict_native"],2);self.assertEqual(new,[])
    def test_two_calls_only_after_claim_and_one_alias(self):
        client=Mock();writer=Mock();paths=[]
        def write(path,raw):paths.append(path)
        writer.write.side_effect=write
        def get(path):
            self.assertEqual(paths[0],m.PREFIX/"reservation.json")
            day=m.DAYS[0] if "17" in path else m.DAYS[1]
            return 200,body(day)
        client.get.side_effect=get
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"is_symlink",return_value=False),patch.object(m,"usage",return_value={}):
            result=m.run(Path("state"),writer,{"cards":{"a":card(),"b":card(m.DAYS[1])},"scores":{}},client,m.KEYS[0],lambda:NOW)
        self.assertEqual(result["attempted"],2);self.assertEqual(result["new_point_candidates"],2)
        self.assertEqual([x.args[0] for x in client.get.call_args_list],["/api/table-tennis/category/1340/events/17/10/2026","/api/table-tennis/category/1340/events/18/10/2026"])
        self.assertEqual(len(paths),4)
    def test_durable_claim_failure_never_gets(self):
        writer=Mock();writer.write.side_effect=m.Stop("state_advanced");client=Mock()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"is_symlink",return_value=False),patch.object(m,"usage",return_value={}):
            with self.assertRaises(m.Stop):m.run(Path("state"),writer,{},client,m.KEYS[0],lambda:NOW)
        client.get.assert_not_called()
    def test_provider_failure_no_second_request_or_fallback(self):
        writer=Mock();client=Mock();client.get.side_effect=m.Stop("provider_or_receipt_failed")
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"is_symlink",return_value=False),patch.object(m,"usage",return_value={}):
            with self.assertRaises(m.Stop):m.run(Path("state"),writer,{},client,m.KEYS[0],lambda:NOW)
        self.assertEqual(client.get.call_count,1);self.assertEqual(writer.write.call_count,1)
    def test_prior_reservation_or_local_budget_blocks(self):
        client=Mock();writer=Mock()
        with patch.object(Path,"exists",return_value=True):
            with self.assertRaises(m.Stop):m.run(Path("state"),writer,{},client,m.KEYS[0],lambda:NOW)
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"is_symlink",return_value=False),patch.object(m,"usage",return_value={m.KEYS[0]:94}):
            with self.assertRaises(m.Stop):m.run(Path("state"),writer,{},client,m.KEYS[0],lambda:NOW)
        client.get.assert_not_called();writer.write.assert_not_called()
    def test_exact_owner_shared_migration_and_single_alias(self):
        env=dict(GITHUB_REPOSITORY="BackstageTalks/TTBT2",GITHUB_REF="refs/heads/main",GITHUB_EVENT_NAME="workflow_dispatch",
            GITHUB_RUN_ATTEMPT="1",SPORT_SPLIT_ENABLED="on",DATA_REPO="BackstageTalks/TTBT",TTBT_ALLSPORTS_ELITE_GAP_PILOT_ENABLED="on",
            OWNER_APPROVAL=m.APPROVAL,APPROVED_MAIN_SHA="a"*40,GITHUB_SHA="a"*40,PL_ALIAS=m.KEYS[0],PL_SCOPE_KEY="synthetic",
            SPORT_DATA_TOKEN="synthetic",ALLSPORTS_SHARED_CLIENT_ENABLED="on",ALLSPORTS_SHARED_CLIENT_MIGRATION_READY="on",
            ALLSPORTS_SHARED_QUOTA_PEPPER="x"*32,ALLSPORTS_QUOTA_TOKEN_TTBT2="y"*32)
        self.assertEqual(m.guard(env)[:2],(m.KEYS[0],"synthetic"))
        for kw in (dict(TTBT_ALLSPORTS_ELITE_GAP_PILOT_ENABLED="off"),dict(ALLSPORTS_SHARED_CLIENT_ENABLED="off"),
                   dict(APPROVED_MAIN_SHA="x"),dict(RAPIDAPI_KEY="foreign")):
            with self.assertRaises(m.Stop):m.guard(dict(env,**kw))
    def test_same_history_concurrency(self):
        wf=Path(".github/workflows/allsports-elite-gap-pilot.yml").read_text()
        self.assertIn("group: ttbt-allsports-history",wf)
        self.assertIn("vars.ALLSPORTS_SHARED_CLIENT_MIGRATION_READY == 'on'",wf)
        self.assertIn("inputs.approved_main_sha == github.sha",wf)
if __name__=="__main__":unittest.main()
