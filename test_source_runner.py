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
        status=dict(type='finished'),homeTeam=dict(id=22,name='A A'),awayTeam=dict(id=33,name='B B'),
        homeScore=dict(current=3,period1=11,period2=11,period3=11),
        awayScore=dict(current=0,period1=5,period2=6,period3=8))
def headers():
    h=Message()
    for prefix, vals in [('x-ratelimit-requests-',(50,49,3600)),('x-ratelimit-rapid-free-plans-hard-limit-',(500000,499998,7200))]:
        for suffix,val in zip(('limit','remaining','reset'),vals):h[prefix+suffix]=str(val)
    return h
import tempfile
class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"leagues").mkdir()
        self.p=dict(pick(),league="Czech Liga Pro",ids=["1","2"],players=["Test One","Test Two"])
        self.env={"GITHUB_RUN_ID":"1","ASH_L":"fake",LIVE["czech"]:"synthetic"}
    def write(self,path,obj):
        f=self.root/path
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_text(json.dumps(obj))
    def marker(self,covered=("x",),observed=AT):
        return dict(schema=2,run=self.env["GITHUB_RUN_ID"],league={k:{field:self.p[field] for field in ("league","start","ids")} for k in covered},
                    elite={},days=[DAY],started=observed.isoformat(),at=observed.isoformat())
    def run_case(self,covered=("x",),observed=AT):
        self.write(Path("leagues/ledger.json"),{"x":self.p})
        op=Opener(Response(dict(events=[ra_event()]),headers()))
        with patch.object(r,"ash_fetch",return_value=([],998)) as ash:
            r.collect(self.root,self,self.env,self.marker(covered,observed),lambda:observed,op)
        return ash.call_count,len(op.calls)
    def test_chain(self):
        self.assertEqual(self.run_case(),(1,1))
        self.assertEqual(self.run_case(),(0,0))
    def test_unresolved_apish_receipt_survives_new_mov_and_recodex_wait(self):
        key=LIVE["czech"]
        self.env.pop(key)
        self.assertEqual(self.run_case(),(1,0))
        self.env[key]="synthetic"
        self.env["GITHUB_RUN_ID"]="2"
        later=AT+timedelta(minutes=10)
        self.assertEqual(self.run_case(observed=later),(0,1))
        claims=[r.load(f) for f in (self.root/r.ROOT/"claims").glob("*.json")]
        rec=next(c for c in claims if c["source"]=="recodex")
        self.assertEqual(rec["mov_proofs"]["x"]["observed"],AT.isoformat())
        self.assertEqual(rec["mov_proofs"]["x"]["run"],"1")
        self.assertEqual(rec["target_proofs"]["x"],r.target_proof("x",self.p))
    def test_unstamped_older_mov_cannot_authorize_recodex(self):
        day=lambda hm:datetime.fromisoformat("2027-01-01T"+hm+":00+00:00")
        current=day("11:55")
        self.p["start"]=day("09:30").isoformat()
        self.write(Path("leagues/ledger.json"),{"x":self.p})
        proof=r.target_proof("x",self.p)
        old_mov=dict(id="x",league="czech",source="mov",status="unresolved",
                     observed=day("11:00").isoformat(),target_sha256=proof)
        claim=dict(schema="tt-orchestration-claim-v2",run="1",source="apish",alias="ASH_L",
                   reserved=day("11:17").isoformat(),targets=["x"],target_proofs={"x":proof},
                   mov_proofs={"x":old_mov})
        receipt=dict(id="x",league="czech",source="apish",status="unresolved",
                     observed=day("11:18").isoformat(),target_sha256=proof)
        self.write(r.ROOT/"claims"/"unstamped.json",claim)
        self.write(r.ROOT/"outcomes"/"unstamped.json",
                   dict(status="complete",claim_sha256=r.digest(claim),receipts=[receipt]))
        self.env["GITHUB_RUN_ID"]="2"
        op=Opener(Response(dict(events=[]),headers()))
        with patch.object(r,"ash_fetch") as ash:
            r.collect(self.root,self,self.env,self.marker(observed=current),lambda:current,op)
            ash.assert_not_called()
        self.assertEqual(op.calls,[])
        current_pick=dict(self.p,id="x",league="czech")
        self.assertEqual(r.historic_receipts(self.root,[current_pick],current)[0]["status"],"pending")

    def test_mov_stamp_requires_run_digest_days_start_and_identity(self):
        p=dict(self.p,id="x",league="czech")
        good=dict(schema=2,id="x",league="czech",source="mov",status="unresolved",
                  observed=AT.isoformat(),started=AT.isoformat(),target_start=self.p["start"],
                  target_sha256=r.target_proof("x",p),run="1",mov_snapshot_sha256="a"*64,complete_days=[DAY])
        self.assertTrue(r.valid_mov_proof(good,"x",p,AT))
        for field in ("run","mov_snapshot_sha256","complete_days","started","target_start","target_sha256","schema"):
            bad=dict(good);bad.pop(field)
            self.assertFalse(r.valid_mov_proof(bad,"x",p,AT),field)
        for changes in (dict(run="invalid"),dict(mov_snapshot_sha256="x"*64),
                        dict(complete_days=["2026-12-31"]),dict(target_start=(AT-timedelta(minutes=91)).isoformat()),
                        dict(started=(AT+timedelta(seconds=1)).isoformat())):
            self.assertFalse(r.valid_mov_proof(dict(good,**changes),"x",p,AT))
    def test_missing_outcome_holds_without_repeat(self):
        self.env.pop(LIVE["czech"])
        self.assertEqual(self.run_case(),(1,0))
        next((self.root/r.ROOT/"outcomes").glob("*.json")).unlink()
        self.env["GITHUB_RUN_ID"]="2"
        self.assertEqual(self.run_case(observed=AT+timedelta(minutes=10)),(0,0))
    def test_moved_target_cannot_reuse_old_mov_marker(self):
        self.write(Path("leagues/ledger.json"),{"x":self.p})
        marker=self.marker()
        self.p["start"]=(AT-timedelta(minutes=95)).isoformat()
        self.write(Path("leagues/ledger.json"),{"x":self.p})
        with patch.object(r,"ash_fetch") as ash:
            r.collect(self.root,self,self.env,marker,lambda:AT)
            ash.assert_not_called()
    def test_no_mov(self):
        self.assertEqual(self.run_case([]),(0,0))
    def test_young(self):
        self.p["start"]=(AT-timedelta(minutes=74)).isoformat()
        self.assertEqual(self.run_case(),(0,0))
    def test_final(self):
        self.p["score"]=[3,0]
        self.assertEqual(self.run_case(),(0,0))
    def test_pending(self):
        self.write(r.ROOT/"claims"/"a.json",dict(reserved=AT.isoformat(),alias=LIVE["czech"]))
        self.assertEqual(r.budget(self.root,LIVE["czech"],AT),49)
    def test_disabled(self):
        with patch.dict("os.environ",{},clear=True):r.main()
    def test_rebase(self):
        w=r.Writer(self.root,{})
        with patch.object(w,"git",side_effect=["","base","","base",None,str(r.ROOT/"x"),None,r.Stop(),None,None,None,"{}"]) as git:
            w.write(r.ROOT/"x",{})
            self.assertTrue(any(c.args[:2]==("pull","--rebase") for c in git.call_args_list))
    def test_gateway_across_aliases(self):
        c=dict(source="recodex",alias=LIVE["czech"],reserved=AT.isoformat())
        self.write(r.ROOT/"claims"/"a.json",c)
        self.write(r.ROOT/"outcomes"/"a.json",dict(status="complete",claim_sha256=r.digest(c),
                   quota=dict(gateway_left=0,gateway_reset=AT.timestamp()+500)))
        self.assertEqual(r.budget(self.root,LIVE["elite"],AT),0)
        self.assertEqual(r.budget(self.root,LIVE["elite"],AT+timedelta(seconds=501)),50)
    def elite(self,minutes=90):
        from ttbt_settle_display import NAME,SOURCE
        uid="official-elite:7:1"
        start=(AT-timedelta(minutes=minutes)).isoformat()
        card=[uid,start,"Adam Alfa","Boris Beta",None,None,"TT Elite Series","scheduled","a","b",start,SOURCE+"7"]
        self.write(Path("elite/official.json"),{uid:card})
        p=dict(start=start,ids=["a","b"],players=card[2:4],source=card[11],issued=(AT-timedelta(hours=5)).isoformat())
        self.write(Path("elite")/NAME/"daily150.json",[dict(picks={uid:p})])
        self.write(Path("elite")/NAME/"winners.json",{uid:p})
        self.write(Path("elite/independent/test.json"),{uid:p})
        return card

    def mov(self,rows=()):
        import ttbt_moviodds as mov
        with patch.dict("os.environ",{"RUNNER_TEMP":str(self.root),"TTBT_SOURCE_RUNNER_ENABLED":"on","GITHUB_RUN_ID":self.env["GITHUB_RUN_ID"]}):
            self.assertEqual(mov.main(self.root,"test",lambda day,key:dict(state="complete",results=rows),lambda:AT),0)
        return r.load(self.root/"mov-covered.json")

    def test_elite_only_deduplicates_and_routes_poland(self):
        card=self.elite()
        snap=self.mov()
        self.assertEqual(list(snap["elite"]),[card[0]])
        self.env[LIVE["elite"]]="elite-key"
        op=Opener(Response(dict(events=[]),headers()))
        with patch.object(r,"ash_fetch",return_value=([],990)) as api:
            r.collect(self.root,self,self.env,snap,lambda:AT,op)
        self.assertEqual(api.call_count,1)
        self.assertEqual(len(op.calls),1)
        self.assertIn("/category/1340/",op.calls[0].full_url)
        self.assertEqual(op.calls[0].get_header("X-rapidapi-key"),"elite-key")
        self.assertEqual(r.load(self.root/"elite/official.json")[card[0]],card)

    def test_elite_mov_final_stays_private(self):
        card=self.elite()
        snap=self.mov([dict(fixture_id=12,league=card[6],home=card[2],away=card[3],status="finished",
                            finished_at=(AT-timedelta(minutes=60)).isoformat(),periods=[dict(score="11-8")]*3)])
        with patch.object(r,"ash_fetch") as api:
            r.collect(self.root,self,self.env,snap,lambda:AT)
            api.assert_not_called()
        outcome=r.load(next((self.root/r.ROOT/"outcomes").glob("*.json")))
        self.assertEqual(outcome["receipts"][0]["candidate_score"],[3,0])
        self.assertFalse(outcome["canonical_ready"])
        self.assertEqual(r.load(self.root/"elite/official.json")[card[0]],card)

    def test_elite_official_settled_after_mov(self):
        card=self.elite()
        snap=self.mov()
        card[7]="final"
        self.write(Path("elite/official.json"),{card[0]:card})
        with patch.object(r,"ash_fetch") as api:
            r.collect(self.root,self,self.env,snap,lambda:AT)
            api.assert_not_called()

    def test_elite_74_minutes_waits(self):
        self.elite(74)
        snap=self.mov()
        with patch.object(r,"ash_fetch") as api:
            r.collect(self.root,self,self.env,snap,lambda:AT)
            api.assert_not_called()

    def test_elite_and_czech_separate_keys(self):
        self.elite()
        self.write(Path("leagues/ledger.json"),{"x":dict(self.p,ids=["1","2"],players=["Test One","Test Two"])})
        snap=self.mov()
        self.env[LIVE["elite"]]="elite-key"
        op=Opener(Response(dict(events=[]),headers()))
        with patch.object(r,"ash_fetch",return_value=([],990)) as api, patch.object(
                op,"open",side_effect=[TimeoutError(),op.response]) as get:
            r.collect(self.root,self,self.env,snap,lambda:AT,op)
        self.assertEqual(api.call_count,1)
        self.assertEqual(get.call_count,2)
        self.assertEqual({call.args[0].get_header("X-rapidapi-key") for call in get.call_args_list},{"elite-key","synthetic"})
    def test_elite_api_candidate_stops_recodex(self):
        card=self.elite()
        self.env[LIVE["elite"]]="elite-key"
        snap=self.mov()
        event=dict(id=19,start_time=card[1],tournament=dict(name=card[6]),category=dict(name="Poland"),
                   home_team=dict(id=31,name=card[2]),away_team=dict(id=33,name=card[3]),status="finished",
                   raw=dict(homeScore=dict(current=3,period1=11,period2=11,period3=11),
                            awayScore=dict(current=0,period1=5,period2=6,period3=8)))
        op=Opener(Response(dict(events=[]),headers()))
        with patch.object(r,"ash_fetch",return_value=([event],985)):
            r.collect(self.root,self,self.env,snap,lambda:AT,op)
        self.assertEqual(op.calls,[])
        outcome=r.load(next((self.root/r.ROOT/"outcomes").glob("*.json")))
        self.assertEqual(outcome["receipts"][0]["candidate_events"],["19"])
        self.assertFalse(outcome["canonical_ready"])

    def test_elite_denial_blocks_only_its_alias_until_reset(self):
        from urllib.error import HTTPError
        self.elite()
        self.env[LIVE["elite"]]="elite-key"
        snap=self.mov()
        op=Opener(None)
        with patch.object(r,"ash_fetch",return_value=([],985)), patch.object(
                op,"open",side_effect=HTTPError("test",429,"",headers(),None)):
            r.collect(self.root,self,self.env,snap,lambda:AT,op)
        self.assertEqual(r.budget(self.root,LIVE["elite"],AT),0)
        self.assertEqual(r.budget(self.root,LIVE["czech"],AT),50)
        self.assertEqual(r.budget(self.root,LIVE["elite"],AT+timedelta(seconds=3601)),49)
