import unittest
from unittest.mock import patch
from datetime import datetime,timedelta,timezone
from pathlib import Path
from email.message import Message
import json
import ttbt_source_runner as r
from ttbt_source_plan import LIVE

AT=datetime(2027,1,1,12,tzinfo=timezone.utc)
DAY='2027-01-01'
KEY='fake-test-only'
def pick(k='x', league='czech'):
    return dict(id=k,league=league,start=(AT-timedelta(minutes=90)).isoformat(),score=None)
class Response:
    status=200
    def __init__(self,payload,headers=None):self.data=json.dumps(payload).encode();self.headers=headers or Message()
    def read(self,n):return self.data[:n]
    def __enter__(self):return self
    def __exit__(self,*a):pass
class Opener:
    def __init__(self,response):self.response=response;self.calls=[]
    def open(self,req,timeout):self.calls.append(req);return self.response
def ra_event():
    return dict(id=19,startTimestamp=int((AT-timedelta(minutes=90)).timestamp()),
        tournament=dict(name='Czech Liga Pro',category=dict(id=1369,name='Czech Republic')),
        status=dict(type='finished'),homeTeam=dict(id=22,name='Test One'),awayTeam=dict(id=33,name='Test Two'),
        homeScore=dict(current=3,period1=11,period2=11,period3=11),
        awayScore=dict(current=0,period1=5,period2=6,period3=8))
def headers():
    h=Message()
    for prefix, vals in [('x-ratelimit-requests-',(50,49,3600)),('x-ratelimit-rapid-free-plans-hard-limit-',(500000,499998,7200))]:
        for suffix,val in zip(('limit','remaining','reset'),vals):h[prefix+suffix]=str(val)
    return h
import tempfile
from ttbt_source_bindings import record_mov,record_apish,OBS,exact_binding,issuance_proof

class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"leagues").mkdir()
        self.p=dict(pick(),league="Czech Liga Pro",ids=["22","33"],players=["Test One","Test Two"],
                    issued=(AT-timedelta(hours=3)).isoformat())
        self.env={"GITHUB_RUN_ID":"2",LIVE["czech"]:"synthetic"}
        self.root_ledger=Path("leagues/ledger.json")
    def write(self,path,obj,before_append=None):
        if before_append is not None:r.require(before_append(),"admission_changed")
        f=self.root/path
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_text(json.dumps(obj))
    def refresh(self):pass
    def settle(self,path,at):
        claim=r.load(self.root/r.ROOT/"claims"/path.name)
        out=r.load(self.root/path)
        ledger=r.load(self.root/self.root_ledger)
        if r.reconcile_outcome(ledger,claim,out,at,path.name,self.root):
            self.write(self.root_ledger,ledger)
    def marker(self,covered=("x",),observed=AT,run=None):
        return dict(schema=2,run=run or self.env["GITHUB_RUN_ID"],league={k:dict({field:self.p[field] for field in ("league","start","ids")},issuance_sha256=issuance_proof(self.p)) for k in covered},
                    elite={},days=[DAY],started=observed.isoformat(),at=observed.isoformat())
    def row(self,event=19,ids=(22,33),status="inprogress"):
        return [event,self.p["start"],"Test One","Test Two","Czech Liga Pro Czech Republic",status,
                [1,0],[[11,8]],list(ids)]
    def setup_witnesses(self,earlier=True,apish=True,rows=None):
        self.write(self.root_ledger,{"x":self.p})
        if earlier:record_mov(self.root,self.marker(observed=AT-timedelta(minutes=12),run="1"))
        if apish:
            record_apish(self.root,"8",DAY,AT-timedelta(minutes=8),AT-timedelta(minutes=7),
                         rows if rows is not None else [self.row()],{"x":self.p})
        current=self.marker()
        record_mov(self.root,current)
        return current
    def run_case(self,marker=None,events=None,op=None):
        marker=marker or self.setup_witnesses()
        op=op or Opener(Response(dict(events=[ra_event()] if events is None else events),headers()))
        # Even if the old API.SH function is called by accident, fail this test.
        with patch("ttbt_apish.fetch",side_effect=AssertionError("unexpected duplicate API.SH call")) as ash:
            r.collect(self.root,self,self.env,marker,lambda:AT,op)
            ash.assert_not_called()
        return len(op.calls)
    def test_exact_native_final_settles_and_replay_no_calls(self):
        marker=self.setup_witnesses()
        self.assertEqual(self.run_case(marker),1)
        p=r.load(self.root/self.root_ledger)["x"]
        self.assertEqual(p["score"],[3,0])
        self.assertEqual(p["recodex"],"19")
        self.assertEqual(p["issued"],self.p["issued"])
        self.assertEqual(p["players"],self.p["players"])
        claim=r.load(next((self.root/r.ROOT/"claims").glob("*.json")))
        self.assertEqual(claim["mov_proofs"]["x"]["run"],"1")
        self.assertEqual(claim["mov_proofs"]["x"]["observed"],(AT-timedelta(minutes=12)).isoformat())
        self.assertEqual(claim["apish_proofs"]["x"]["run"],"8")
        self.assertEqual(self.run_case(marker),0)
    def test_reverse_issued_orientation(self):
        self.p["ids"].reverse();self.p["players"].reverse()
        self.assertEqual(self.run_case(),1)
        self.assertEqual(r.load(self.root/self.root_ledger)["x"]["score"],[0,3])
    def test_missing_prior_mov_holds_not_substituted(self):
        self.assertEqual(self.run_case(self.setup_witnesses(earlier=False)),0)
    def test_no_ordinary_apish_witness_does_not_query(self):
        self.assertEqual(self.run_case(self.setup_witnesses(apish=False)),0)
    def test_duplicate_native_apish_fixture_holds(self):
        self.assertEqual(self.run_case(self.setup_witnesses(rows=[self.row(),self.row()])),0)
    def test_apish_missing_or_finished_holds(self):
        for rows in ([],[self.row(status="finished")]):
            self.assertEqual(self.run_case(self.setup_witnesses(rows=rows)),0)
    def test_wrong_recodex_event_is_private(self):
        event=ra_event();event["id"]=20
        self.assertEqual(self.run_case(events=[event]),1)
        self.assertIsNone(r.load(self.root/self.root_ledger)["x"]["score"])
    def test_conflicting_recodex_row_holds(self):
        event=ra_event();event["id"]=20
        self.assertEqual(self.run_case(events=[ra_event(),event]),1)
        self.assertIsNone(r.load(self.root/self.root_ledger)["x"]["score"])
    def test_duplicate_recodex_row_holds(self):
        self.assertEqual(self.run_case(events=[ra_event(),ra_event()]),1)
        self.assertIsNone(r.load(self.root/self.root_ledger)["x"]["score"])
    def test_changed_native_order_holds(self):
        event=ra_event();event["homeTeam"],event["awayTeam"]=event["awayTeam"],event["homeTeam"]
        self.assertEqual(self.run_case(events=[event]),1)
        self.assertIsNone(r.load(self.root/self.root_ledger)["x"]["score"])
    def test_nearest_competing_and_used_fixture_hold(self):
        ledger={"x":self.p,"y":dict(self.p)}
        self.assertIsNone(exact_binding("x",self.p,ledger,[self.row()]))
        ledger["y"].update(start=(AT-timedelta(minutes=40)).isoformat(),score=[3,0],result_start=self.p["start"])
        self.assertIsNone(exact_binding("x",self.p,ledger,[self.row()]))
    def test_missing_outcome_holds_without_repeat(self):
        marker=self.setup_witnesses()
        op=Opener(None)
        with patch.object(op,"open",side_effect=TimeoutError()):
            r.collect(self.root,self,self.env,marker,lambda:AT,op)
        self.assertEqual(len(list((self.root/r.ROOT/"claims").glob("*.json"))),1)
        self.assertEqual(self.run_case(marker),0)
    def test_current_marker_not_persisted_no_call(self):
        self.write(self.root_ledger,{"x":self.p})
        op=Opener(Response(dict(events=[]),headers()))
        with self.assertRaises(r.Stop):
            r.collect(self.root,self,self.env,self.marker(),lambda:AT,op)
        self.assertEqual(op.calls,[])
    def test_moved_target_cannot_reuse_old_marker(self):
        marker=self.setup_witnesses()
        self.p["start"]=(AT-timedelta(minutes=95)).isoformat()
        self.write(self.root_ledger,{"x":self.p})
        self.assertEqual(self.run_case(marker),0)
    def test_mov_stamp_requires_run_digest_days_start_and_identity(self):
        p=dict(self.p,id="x",league="czech")
        good=dict(schema=2,id="x",league="czech",source="mov",status="unresolved",
                  observed=AT.isoformat(),started=AT.isoformat(),target_start=self.p["start"],
                  target_sha256=r.target_proof("x",p),run="1",mov_snapshot_sha256="a"*64,complete_days=[DAY])
        self.assertTrue(r.valid_mov_proof(good,"x",p,AT))
        for field in ("run","mov_snapshot_sha256","complete_days","started","target_start","target_sha256","schema"):
            bad=dict(good);bad.pop(field)
            self.assertFalse(r.valid_mov_proof(bad,"x",p,AT),field)
    def test_young(self):
        self.p["start"]=(AT-timedelta(minutes=74)).isoformat()
        self.assertEqual(self.run_case(),0)
    def test_disabled(self):
        with patch.dict("os.environ",{},clear=True):r.main()
    def test_rebase_only_outcome(self):
        w=r.Writer(self.root,{})
        with patch.object(w,"git",side_effect=["","base","","base",None,str(r.ROOT/"x"),None,r.Stop(),None,None,None,"{}"]) as git:
            w.write(r.ROOT/"x",{})
            self.assertTrue(any(c.args[:2]==("pull","--rebase") for c in git.call_args_list))
    def test_reservation_never_rebases_competing_claim(self):
        w=r.Writer(self.root,{})
        with patch.object(w,"git",side_effect=["","base","","base",None,str(r.ROOT/"x"),None,r.Stop()]) as git:
            with self.assertRaises(r.Stop):
                w.write(r.ROOT/"x",{},before_append=lambda:True)
            self.assertFalse(any(c.args[:2]==("pull","--rebase") for c in git.call_args_list))
    def test_gateway_across_aliases(self):
        c=dict(source="recodex",alias=LIVE["czech"],reserved=AT.isoformat())
        self.write(r.ROOT/"claims"/"a.json",c)
        self.write(r.ROOT/"outcomes"/"a.json",dict(status="complete",claim_sha256=r.digest(c),
                   quota=dict(gateway_left=0,gateway_reset=AT.timestamp()+500)))
        self.assertEqual(r.budget(self.root,LIVE["elite"],AT),0)
        self.assertEqual(r.budget(self.root,LIVE["elite"],AT+timedelta(seconds=501)),50)
    def test_elite_only_no_extra_mov_calls(self):
        import ttbt_moviodds as mov
        self.write(self.root_ledger,{"x":dict(self.p,league="TT Elite Series")})
        # Elite never appears in leagues/ledger; this intentionally exercises an
        # empty league ledger with an official Elite card separately.
        self.write(self.root_ledger,{})
        with patch.dict("os.environ",{"RUNNER_TEMP":str(self.root),"TTBT_SOURCE_RUNNER_ENABLED":"on","GITHUB_RUN_ID":"2"}), patch.object(mov,"elite_open",side_effect=AssertionError("Elite supplement removed")):
            calls=[]
            self.assertEqual(mov.main(self.root,"test",lambda day,key:calls.append(day),lambda:AT),0)
            self.assertEqual(calls,[])
    def test_existing_refresh_records_one_real_fresh_read_without_extra_request(self):
        import ttbt_leagues as L
        folder=self.root/"elite/apish/days";folder.mkdir(parents=True)
        for day in range(24,32):(folder/f"2026-12-{day}.json.gz").touch()
        self.write(Path("elite/apish/state.json"),{"used":{}})
        start=AT-timedelta(minutes=8);end=AT-timedelta(minutes=7)
        event=dict(id=19,start_time=self.p["start"],tournament=dict(name="Czech Liga Pro"),
                   category=dict(name="Czech Republic"),home_team=dict(id=22,name="Test One"),
                   away_team=dict(id=33,name="Test Two"),status="inprogress",
                   raw=dict(homeScore=dict(current=1,period1=11),awayScore=dict(current=0,period1=8)))
        with patch.dict("os.environ",{"TTBT_SOURCE_RUNNER_ENABLED":"on","GITHUB_RUN_ID":"8"}), patch.object(
                L,"day_list",return_value=([event],999)) as day_list, patch.object(L,"timestamp",side_effect=[start,end]):
            self.assertIsNone(L.refresh(self.root,"test",AT,opener=object(),ledger={"x":self.p}))
            self.assertEqual(day_list.call_count,1)
            self.assertTrue(day_list.call_args.kwargs["fresh"])
        packet=r.load(next((self.root/OBS).glob("apish-*.json")))
        self.assertEqual(packet["started"],start.isoformat())
        self.assertEqual(packet["observed"],end.isoformat())
        self.assertEqual(packet["targets"]["x"]["binding"]["event"],"19")
    def test_cup_uses_czech_key_and_native_binding(self):
        self.p["league"]="TT Cup";row=self.row();row[4]="TT Cup Czech Republic"
        marker=self.setup_witnesses(rows=[row])
        event=ra_event();event["tournament"]["name"]="TT Cup"
        op=Opener(Response(dict(events=[event]),headers()))
        self.assertEqual(self.run_case(marker,op=op),1)
        self.assertEqual(op.calls[0].get_header("X-rapidapi-key"),"synthetic")
        self.assertEqual(r.load(self.root/self.root_ledger)["x"]["score"],[3,0])
    def test_changed_observation_bytes_hold(self):
        marker=self.setup_witnesses()
        path=next((self.root/OBS).glob("apish-*.json"))
        packet=r.load(path);packet["observed"]=AT.isoformat();path.write_text(json.dumps(packet))
        op=Opener(Response(dict(events=[]),headers()))
        with self.assertRaises(ValueError):
            r.collect(self.root,self,self.env,marker,lambda:AT,op)
        self.assertEqual(op.calls,[])
    def saved_final_without_settlement(self):
        marker=self.setup_witnesses()
        with patch.object(self,"settle",return_value=None):
            self.assertEqual(self.run_case(marker),1)
        self.assertIsNone(r.load(self.root/self.root_ledger)["x"]["score"])
        return marker

    def test_provider_free_replay_after_lost_ledger_write(self):
        marker=self.saved_final_without_settlement()
        with patch.object(r,"build_opener",side_effect=AssertionError("replay may not open transport")):
            r.replay_saved(self.root,self,lambda:AT+timedelta(minutes=1))
        p=r.load(self.root/self.root_ledger)["x"]
        self.assertEqual(p["score"],[3,0])
        self.assertEqual(p["settled"],(AT+timedelta(minutes=1)).isoformat())
        self.assertEqual(p["recodex_observed"],AT.isoformat())
        self.assertEqual(p["issued"],self.p["issued"])
        before=(self.root/self.root_ledger).read_bytes()
        r.replay_saved(self.root,self,lambda:AT+timedelta(minutes=2))
        self.assertEqual(before,(self.root/self.root_ledger).read_bytes())

    def test_replay_changed_issued_time_or_prediction_holds(self):
        marker=self.saved_final_without_settlement()
        for changes in (dict(issued=(AT-timedelta(hours=2)).isoformat()),dict(probability=0.95),
                        dict(players=["Other One","Test Two"]),dict(ids=["23","33"]),dict(start=(AT-timedelta(minutes=91)).isoformat())):
            self.write(self.root_ledger,{"x":dict(self.p,**changes)})
            before=(self.root/self.root_ledger).read_bytes()
            r.replay_saved(self.root,self,lambda:AT+timedelta(minutes=1))
            self.assertEqual(before,(self.root/self.root_ledger).read_bytes())

    def test_replay_no_overwrite_of_terminal_or_excluded(self):
        self.saved_final_without_settlement()
        for changes in (dict(score=[0,3],settled=AT.isoformat()),dict(excluded=True)):
            self.write(self.root_ledger,{"x":dict(self.p,**changes)})
            before=(self.root/self.root_ledger).read_bytes()
            r.replay_saved(self.root,self,lambda:AT+timedelta(minutes=1))
            self.assertEqual(before,(self.root/self.root_ledger).read_bytes())

    def test_replay_tampered_result_and_missing_original_witness_hold(self):
        self.saved_final_without_settlement()
        path=next((self.root/r.ROOT/"outcomes").glob("*.json"))
        before=path.read_bytes();packet=r.load(path);packet["receipts"][0]["candidate_score"]=[0,3]
        path.write_text(json.dumps(packet))
        r.replay_saved(self.root,self,lambda:AT+timedelta(minutes=1))
        self.assertIsNone(r.load(self.root/self.root_ledger)["x"]["score"])
        path.write_bytes(before)
        prior=next(p for p in (self.root/OBS).glob("mov-*.json") if r.load(p)["run"]=="1")
        prior.unlink()
        r.replay_saved(self.root,self,lambda:AT+timedelta(minutes=1))
        self.assertIsNone(r.load(self.root/self.root_ledger)["x"]["score"])

    def test_replay_second_unknown_claim_holds(self):
        self.saved_final_without_settlement()
        original=r.load(next((self.root/r.ROOT/"claims").glob("*.json")))
        self.write(r.ROOT/"claims"/"second.json",dict(original,run="999"))
        r.replay_saved(self.root,self,lambda:AT+timedelta(minutes=1))
        self.assertIsNone(r.load(self.root/self.root_ledger)["x"]["score"])

    def test_replay_from_collect_makes_no_repeat_provider_call(self):
        marker=self.saved_final_without_settlement()
        self.assertEqual(self.run_case(marker),0)
        self.assertEqual(r.load(self.root/self.root_ledger)["x"]["score"],[3,0])

    def test_real_mov_marker_persisted(self):
        import ttbt_moviodds as mov
        self.write(self.root_ledger,{"x":self.p})
        with patch.dict("os.environ",{"RUNNER_TEMP":str(self.root),"TTBT_SOURCE_RUNNER_ENABLED":"on","GITHUB_RUN_ID":"2"}):
            self.assertEqual(mov.main(self.root,"test",lambda day,key:dict(state="complete",results=[]),lambda:AT),0)
        marker=r.load(self.root/"mov-covered.json")
        packet=r.load(next((self.root/OBS).glob("mov-*.json")))
        self.assertEqual(packet["marker"],marker)

if __name__=="__main__":unittest.main()
