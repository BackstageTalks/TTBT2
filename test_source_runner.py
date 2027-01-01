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
        self.p=dict(pick(),league="Czech Liga Pro")
        self.env={"GITHUB_RUN_ID":"1","ASH_L":"fake",LIVE["czech"]:"synthetic"}
    def write(self,path,obj):
        f=self.root/path
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_text(json.dumps(obj))
    def run_case(self,covered=("x",)):
        self.write(Path("leagues/ledger.json"),{"x":self.p})
        op=Opener(Response(dict(events=[ra_event()]),headers()))
        with patch.object(r,"ash_fetch",return_value=([],998)) as ash:
            r.collect(self.root,self,self.env,covered,lambda:AT,op)
        return ash.call_count,len(op.calls)
    def test_chain(self):
        self.assertEqual(self.run_case(),(1,1))
        self.assertEqual(self.run_case(),(0,0))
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
