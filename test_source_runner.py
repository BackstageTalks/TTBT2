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
def snapshot(*picks, receipts=()):
    return dict(schema="tt-normalized-queue-v1",complete=True,as_of=AT.isoformat(),picks=list(picks),receipts=list(receipts))
def rec(src,k='x',league='czech',ago=2,status='unresolved'):
    return dict(id=k,league=league,source=src,observed=(AT-timedelta(minutes=ago)).isoformat(),status=status)
def proof(s,source='mov',alias='MOV',left=None,**extra):
    cap=r.PROVIDER_CAPS[source]
    return dict(schema='tt-orchestration-proof-v1',source=source,alias=alias,
                fingerprint=r.fingerprint(KEY),snapshot_sha256=r.digest(s),
                exclusive_consumer_verified=True,free_no_overage=True,all_billable_caps_verified=True,
                account_sha256='a'*64,limit=cap,remaining=cap if left is None else left,
                observed=AT.isoformat(),reset=(AT+timedelta(hours=1)).isoformat(),**extra)
def rp(s,alias=LIVE['czech'],**extra):
    return proof(s,'recodex',alias,hard50_verified=True,gateway_limit=500000,gateway_remaining=499999,
        gateway_reset=(AT+timedelta(hours=2)).isoformat(),**extra)
class Writer:
    def __init__(self):self.writes=[]
    def write(self,path,obj):self.writes.append((path,obj))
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
class TestRunner(unittest.TestCase):
    def execute(self,s,p,source='mov',category=None,opener=None,writer=None):
        writer=writer or Writer()
        with patch.object(r,'claims',return_value=iter(())):
            result=r.run(Path('state'),writer,s,p,KEY,'123',source,DAY,category,opener,lambda:AT)
        return writer,result
    def test_mov_one_read_after_durable_claim(self):
        s=snapshot(pick()); p=proof(s)
        op=Opener(Response(dict(count=0,results=[]))); writer=Writer()
        real=op.open
        def read(*a,**k):
            self.assertEqual(len(writer.writes),1)
            self.assertIn('claims',str(writer.writes[0][0]))
            return real(*a,**k)
        op.open=read
        w,result=self.execute(s,p,opener=op,writer=writer)
        self.assertEqual(result['attempted'],1)
        self.assertEqual(len(op.calls),1)
        self.assertEqual(w.writes[1][1]['receipts'][0]['status'],'unresolved')
        self.assertFalse(w.writes[1][1]['canonical_ready'])
    def test_no_due_no_call(self):
        s=snapshot(); op=Opener(Response({}))
        with self.assertRaises(r.Stop):self.execute(s,proof(s),opener=op)
        self.assertFalse(op.calls)
    def test_failed_claim_no_call(self):
        s=snapshot(pick()); op=Opener(Response({})); w=Writer()
        with patch.object(w,'write',side_effect=r.Stop('cas')):
            with self.assertRaises(r.Stop):self.execute(s,proof(s),opener=op,writer=w)
        self.assertFalse(op.calls)
    def test_wrong_role_no_call(self):
        s=snapshot(pick(),receipts=[rec('mov',ago=10),rec('apish',ago=1)])
        op=Opener(Response({}))
        with self.assertRaises(r.Stop):self.execute(s,rp(s,alias='RAPIDAPI_KEY_D'),'recodex',1369,op)
        self.assertFalse(op.calls)
    def test_no_proof_or_exclusive(self):
        s=snapshot(pick());op=Opener(Response({}));p=proof(s)
        p['exclusive_consumer_verified']=False
        with self.assertRaises(r.Stop):self.execute(s,p,opener=op)
        self.assertFalse(op.calls)
    def test_mismatch_header_holds_claim(self):
        s=snapshot(pick(),receipts=[rec('mov',ago=10),rec('apish',ago=1)])
        op=Opener(Response(dict(events=[ra_event()])))
        w=Writer()
        with self.assertRaises(r.Stop):self.execute(s,rp(s),'recodex',1369,op,w)
        self.assertEqual(len(w.writes),1)
        self.assertEqual(len(op.calls),1)
    def test_recodex_exact_native_shadow(self):
        p=pick();p['bindings']={'recodex':dict(event='19',verified=True,start=p['start'],
            provider_league='Czech Liga Pro',ordered_provider_players=['22','33'],sides=[1,0])}
        s=snapshot(p,receipts=[rec('mov',ago=10),rec('apish',ago=1)])
        op=Opener(Response(dict(events=[ra_event()]),headers()))
        w,result=self.execute(s,rp(s),'recodex',1369,op)
        self.assertEqual(result['final_candidates'],1)
        self.assertEqual(w.writes[1][1]['receipts'][0]['candidate_score'],[0,3])
        self.assertIn('/1369/events/1/1/2027',op.calls[0].full_url)
    def test_missing_native_identity_not_settled(self):
        s=snapshot(pick(),receipts=[rec('mov',ago=10),rec('apish',ago=1)])
        w,result=self.execute(s,rp(s),'recodex',1369,Opener(Response(dict(events=[ra_event()]),headers())))
        self.assertEqual(result['final_candidates'],0)
    def test_wrong_native_identity_conflict(self):
        p=pick();p['bindings']={'recodex':dict(event='19',verified=True,start=p['start'],
            provider_league='Czech Liga Pro',ordered_provider_players=['22','44'],sides=[0,1])}
        s=snapshot(p,receipts=[rec('mov',ago=10),rec('apish',ago=1)])
        w,result=self.execute(s,rp(s),'recodex',1369,Opener(Response(dict(events=[ra_event()]),headers())))
        self.assertEqual(w.writes[1][1]['receipts'][0]['status'],'conflict')
    def test_real_apish_adapter_mock(self):
        p=pick();s=snapshot(p,receipts=[rec('mov',ago=10)])
        # Existing adapter shape; no HTTP occurs in this test patch.
        with patch.object(r,'ash_fetch',return_value=([],999)) as read:
            w,result=self.execute(s,proof(s,'apish','ASH_L'),'apish')
            read.assert_called_once()
            self.assertEqual(result['attempted'],1)
    def test_same_day_cooldown(self):
        old=snapshot(pick('old'));p=proof(old)
        with patch.object(r,'claims',return_value=iter(())):
            c=r.reserve(Path('state'),Writer(),old,p,dict(source='mov',day=DAY,category=None,targets=['old']),KEY,AT,'1')
        outcome=dict(observed=AT.isoformat(),remaining=4999)
        s=snapshot(pick('new'))
        with patch.object(r,'claims',return_value=iter([(c,outcome)])):
            with self.assertRaises(r.Stop):
                r.reserve(Path('state'),Writer(),s,proof(s),dict(source='mov',day=DAY,category=None,targets=['new']),KEY,AT,'2')
    def test_active_legacy_guard(self):
        env=dict(GITHUB_REPOSITORY='BackstageTalks/TTBT2',GITHUB_REF='refs/heads/main',
            GITHUB_EVENT_NAME='workflow_dispatch',GITHUB_RUN_ATTEMPT='1',DATA_REPO='BackstageTalks/TTBT',
            SPORT_SPLIT_ENABLED='on',TTBT_SOURCE_RUNNER_ENABLED='on',TTBT_SOURCE_EXCLUSIVE_VERIFIED='on',
            OWNER_APPROVAL='OWNER_APPROVED_TT_SHADOW_RESULT_RUNNER',SPORT_DATA_TOKEN='fake',
            APPROVED_MAIN_SHA='f'*40,GITHUB_SHA='f'*40,TTBT_DAILY='enabled')
        with self.assertRaises(r.Stop):r.guard(env)
        env['TTBT_DAILY']='disabled';r.guard(env)
    def test_disabled_cli(self):
        with patch.dict('os.environ',{'TTBT_SOURCE_RUNNER_ENABLED':'off'}):
            self.assertEqual(r.main(['--source','mov','--day',DAY]),0)

if __name__=='__main__':unittest.main()
