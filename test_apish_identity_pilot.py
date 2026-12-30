import copy
import datetime as dt
import json
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
import ttbt_apish_identity_pilot as m

DAY=m.DATES[0]
NOW=dt.datetime(2026,12,30,12,tzinfo=dt.timezone.utc)

def sample(day=DAY, mid=111):
    start=dt.datetime.fromisoformat(day+'T11:00:00+00:00')
    archive=[mid,start.isoformat(),'A Test','B Test','Czech Liga Pro Czech Republic','finished',[3,1],[[11,7],[9,11],[11,8],[11,6]]]
    h={'current':3,'period1':11,'period2':9,'period3':11,'period4':11}
    a={'current':1,'period1':7,'period2':11,'period3':8,'period4':6}
    event={'id':mid,'start_time':start.isoformat(),'sport':'table-tennis','status':'finished',
           'home_team':{'id':222,'name':'A Test'},'away_team':{'id':333,'name':'B Test'},
           'home_score':3,'away_score':1,'tournament':{'name':'Czech Liga Pro'},'category':{'name':'Czech Republic'},
           'raw':{'id':mid,'startTimestamp':int(start.timestamp()),'status':{'type':'finished'},
                  'homeTeam':{'id':222,'name':'A Test'},'awayTeam':{'id':333,'name':'B Test'},'homeScore':h,'awayScore':a}}
    return archive,event

def payload(day=DAY,mid=111,balance=100):
    archive,e=sample(day,mid)
    return {'date':day,'utc_offset':0,'count':1,'credits_used':1,'events':[e]}, {'x-credits-used':'1','x-credits-remaining':str(balance-1)}, {mid:('Czech Liga Pro',archive)}

class IdentityPilot(unittest.TestCase):
    def test_exact_native_ids(self):
        a,e=sample(); out=m.proof_event(e,a)
        self.assertEqual((out['source_home_id'],out['source_away_id']),(222,333));self.assertFalse(out['canonical_ready'])
    def test_reject_swapped_raw_ids(self):
        a,e=sample();e['raw']['homeTeam']['id']=333
        with self.assertRaises(Exception):m.proof_event(e,a)
    def test_reject_raw_time_changed(self):
        a,e=sample();e['raw']['startTimestamp']+=1
        with self.assertRaises(Exception):m.proof_event(e,a)
    def test_reject_changed_name(self):
        a,e=sample();e['home_team']['name']='A. Test'
        with self.assertRaises(Exception):m.proof_event(e,a)
    def test_reject_changed_score(self):
        a,e=sample();e['home_score']=2
        with self.assertRaises(Exception):m.proof_event(e,a)
    def test_reject_changed_points(self):
        a,e=sample();e['raw']['homeScore']['period1']=10
        with self.assertRaises(Exception):m.proof_event(e,a)
    def test_reject_raw_score_conflict(self):
        a,e=sample();e['raw']['homeScore']['current']=2
        with self.assertRaises(Exception):m.proof_event(e,a)
    def test_reject_extra_point_period(self):
        a,e=sample();e['raw']['homeScore']['period5']=2
        with self.assertRaises(Exception):m.proof_event(e,a)
    def test_reject_missing_id(self):
        a,e=sample();e['away_team']['id']=None
        with self.assertRaises(Exception):m.proof_event(e,a)
    def test_exact_payload(self):
        b,h,a=payload();p,s=m.verify(b,h,DAY,100,a);self.assertEqual((len(p),s['verified']),(1,1))
    def test_reject_partial_payload(self):
        b,h,a=payload();b['events']=[];b['count']=0
        p,summary=m.verify(b,h,DAY,100,a);self.assertEqual(summary['missing'],1);self.assertFalse(summary['complete']);self.assertEqual(p,[])
    def test_reject_more_pages(self):
        b,h,a=payload();b['hasMore']=True
        p,summary=m.verify(b,h,DAY,100,a);self.assertFalse(summary['complete']);self.assertEqual(len(p),1)
    def test_reject_mismatch_balance(self):
        b,h,a=payload();h['x-credits-remaining']='98'
        with self.assertRaises(Exception):m.verify(b,h,DAY,100,a)
    def test_reject_extra_charge(self):
        b,h,a=payload();b['credits_used']=2
        with self.assertRaises(Exception):m.verify(b,h,DAY,100,a)
    def test_reject_duplicate_event(self):
        b,h,a=payload();b['events']*=2;b['count']=2
        p,summary=m.verify(b,h,DAY,100,a);self.assertFalse(summary['complete']);self.assertEqual(summary['held'],1);self.assertFalse(p)
    def test_reject_wrong_utc_day(self):
        b,h,a=payload();b['date']='2026-07-02'
        with self.assertRaises(Exception):m.verify(b,h,DAY,100,a)
    def test_collection_exact_three_calls_and_receipt(self):
        fixtures=[payload(d,111+i,100-i) for i,d in enumerate(m.DATES)]
        originals={d:f[2] for d,f in zip(m.DATES,fixtures)}
        with tempfile.TemporaryDirectory() as t, patch.object(m,'original',return_value=originals), patch.object(m,'response',side_effect=[f[:2] for f in fixtures]) as req, patch.object(m,'durable_receipt'):
            root=Path(t);self.seed(root)
            m.collect(root,object(),'fake',NOW)
            self.assertEqual(req.call_count,3)
            self.assertEqual(json.loads((root/m.RECEIPT).read_text())['status'],'complete')
            self.assertEqual(len(json.loads((root/m.RESULT).read_text())['rows']),3)
            with self.assertRaises(Exception):m.collect(root,object(),'fake',NOW)
            self.assertEqual(req.call_count,3)
    def test_stop_on_http_failures_without_retry(self):
        for status in (401,403,429):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as t, patch.object(m,'original',return_value={d:payload(d)[2] for d in m.DATES}), patch.object(m,'response',side_effect=HTTPError('https://invalid',status,'fake',{},None)) as req, patch.object(m,'durable_receipt'):
                root=Path(t);self.seed(root)
                with self.assertRaises(Exception):m.collect(root,object(),'fake',NOW)
                self.assertEqual(req.call_count,1)
                self.assertEqual(json.loads((root/m.RECEIPT).read_text())['status'],'stopped');self.assertFalse((root/m.RESULT).exists())
    def test_reserved_previous_day_denies(self):
        with tempfile.TemporaryDirectory() as t, patch.object(m,'original',return_value={}), patch.object(m,'response') as req:
            root=Path(t);self.seed(root)
            with self.assertRaises(Exception):m.collect(root,object(),'fake',NOW+dt.timedelta(days=1))
            req.assert_not_called()
    def test_reserve_once_with_account_proof(self):
        with tempfile.TemporaryDirectory() as t, patch.object(m,'original',return_value={}), patch.object(m,'balance',return_value=100) as acc:
            root=Path(t);p=root/'elite/apish/state.json';p.parent.mkdir(parents=True);p.write_text('{"proof":{"passed":true}}')
            m.reserve(root,object(),'fake',NOW);acc.assert_called_once()
            self.assertEqual(json.loads((root/m.RECEIPT).read_text())['max_credits'],3)
            with self.assertRaises(Exception):m.reserve(root,object(),'fake',NOW)
            self.assertEqual(acc.call_count,1)
    def test_same_name_distinct_native_ids_not_identity_merge(self):
        a, e = sample(mid=111)
        a2,e2=sample(mid=112)
        e2['home_team']['id']=444;e2['raw']['homeTeam']['id']=444
        b,h,_=payload();b['events']=[e,e2];b['count']=2
        original={111:('Czech Liga Pro',a),112:('Czech Liga Pro',a2)}
        facts,summary=m.verify(b,h,DAY,100,original)
        self.assertTrue(summary['complete']);self.assertEqual({f['source_home_id'] for f in facts},{222,444})
        for f in facts:f['day']=DAY
        self.assertEqual(m.alias_counts(facts,{DAY:original})['ambiguous_name_labels'],1)
    def test_partial_day_keeps_prior_and_current_verified_evidence(self):
        f1=payload(m.DATES[0],111,100);f2=payload(m.DATES[1],112,99)
        a3,e3=sample(m.DATES[1],113);a4,e4=sample(m.DATES[1],114)
        e4['raw']['homeTeam']['id']=999  # mismatched native ID is held, not recovered
        f2[0]['events'].append(e4);f2[0]['count']=2
        f2[2][113]=('Czech Liga Pro',a3);f2[2][114]=('Czech Liga Pro',a4)
        originals={m.DATES[0]:f1[2],m.DATES[1]:f2[2],m.DATES[2]:payload(m.DATES[2])[2]}
        with tempfile.TemporaryDirectory() as t,patch.object(m,'original',return_value=originals),patch.object(m,'durable_receipt'),patch.object(m,'response',side_effect=[f1[:2],f2[:2]]) as req:
            root=Path(t);self.seed(root)
            with self.assertRaises(Exception):m.collect(root,object(),'fake',NOW)
            self.assertEqual(req.call_count,2)
            r=json.loads((root/m.RECEIPT).read_text());result=json.loads((root/m.RESULT).read_text())
            self.assertEqual(r['status'],'stopped');self.assertEqual(len(r['completed']),1)
            self.assertEqual((r['attempts'][1]['verified'],r['attempts'][1]['missing'],r['attempts'][1]['held']),(1,1,1))
            self.assertFalse(result['complete']);self.assertFalse(result['canonical_ready']);self.assertEqual({v['event'] for v in result['rows']},{111,112})
    def test_earlier_evidence_persists_on_later_quota_failure(self):
        f1=payload(m.DATES[0],111,100);f2=payload(m.DATES[1],112,99);f2[1]['x-credits-remaining']='93'
        originals={m.DATES[0]:f1[2],m.DATES[1]:f2[2],m.DATES[2]:payload(m.DATES[2])[2]}
        with tempfile.TemporaryDirectory() as t,patch.object(m,'original',return_value=originals),patch.object(m,'durable_receipt'),patch.object(m,'response',side_effect=[f1[:2],f2[:2]]) as req:
            root=Path(t);self.seed(root)
            with self.assertRaises(Exception):m.collect(root,object(),'fake',NOW)
            self.assertEqual(req.call_count,2)
            r=json.loads((root/m.RECEIPT).read_text());result=json.loads((root/m.RESULT).read_text())
            self.assertEqual(r['attempts'][1]['held'],1);self.assertEqual(len(result['rows']),1)
    def test_durable_receipt_exact_tracked_readback(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);self.seed(root)
            def git(*args):return subprocess.run(['git','-C',t,*args],check=True,capture_output=True).stdout
            git('init','-q');git('config','user.name','Synthetic');git('config','user.email','synthetic@example.invalid')
            git('add',m.RECEIPT.as_posix());git('commit','-qm','reserve');git('fetch','.','HEAD')
            m.durable_receipt(root)
            (root/m.RECEIPT).write_text('{}')
            with self.assertRaises(Exception):m.durable_receipt(root)
    def test_untracked_receipt_denies_charge(self):
        with tempfile.TemporaryDirectory() as t,patch.object(m,'original',return_value={}),patch.object(m,'response') as req:
            root=Path(t);self.seed(root)
            with self.assertRaises(Exception):m.collect(root,object(),'fake',NOW)
            req.assert_not_called()
    def seed(self,root):
        p=root/m.RECEIPT;p.parent.mkdir(parents=True);p.write_text(json.dumps({'days':list(m.DATES),'max_credits':3,'free_before':100,'reserved_at':NOW.isoformat(),'status':'reserved','completed':[]}))

if __name__=='__main__':unittest.main()
