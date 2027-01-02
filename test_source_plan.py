import unittest
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from ttbt_source_plan import *

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
def pick(k='x', league='czech', minutes=80, **extra):
    return dict(id=k, league=league, start=(NOW-timedelta(minutes=minutes)).isoformat(), **extra)
def receipt(source, minutes, k='x', league='czech', status='unresolved'):
    return dict(id=k, league=league, observed=(NOW-timedelta(minutes=minutes)).isoformat(), source=source, status=status)
def action(picks, receipts):
    return plan(picks, receipts, NOW)['actions']

class TestSourcePlan(unittest.TestCase):
    def test_exact_partition(self):
        self.assertEqual(len(LIVE),3)
        self.assertEqual(len(HISTORY),6)
        self.assertEqual(set(LIVE.values()) | set(HISTORY),set(ALIASES))
        self.assertFalse(set(LIVE.values()) & set(HISTORY))
        for a in ALIASES:
            self.assertTrue(role_allowed('matchstat','detail',a))
            self.assertTrue(role_allowed('matchstat','history',a))
            self.assertEqual(role_allowed('recodex','history',a),a in HISTORY)
        self.assertFalse(role_allowed('recodex','live',LIVE['elite'],'setka'))
        self.assertEqual(LIVE['czech'],LIVE[CATEGORY_ROLE['ttcup']])
    def test_no_due(self):
        self.assertEqual(action([pick(minutes=14),pick('y',score=[3,1])],[]),[])
    def test_one_mov_day_across_leagues(self):
        a=action([pick(),pick('y','setka')],[])
        self.assertEqual([(r['source'],r['events']) for r in a],[('mov',2)])
    def test_no_blind_repeat(self):
        self.assertEqual(action([pick(minutes=60)],[receipt('mov',29)]),[])
        self.assertEqual(action([pick(minutes=60)],[receipt('mov',30)])[0]['source'],'mov')
    def test_after_75_and_mov_first(self):
        self.assertEqual(action([pick(minutes=74)],[receipt('mov',2)]),[])
        self.assertEqual(action([pick(minutes=75)],[receipt('mov',2)])[0]['source'],'apish')
        self.assertEqual(action([pick(minutes=80)],[])[0]['source'],'mov')
    def test_recodex_after_both(self):
        a=action([pick(),pick('y','ttcup')],[receipt('mov',10),receipt('apish',2),
             receipt('mov',10,'y','ttcup'),receipt('apish',2,'y','ttcup')])
        self.assertEqual(a,[dict(source='recodex',day='2027-01-01',category=1369,alias=LIVE['czech'],events=2)])
        self.assertEqual(action([pick()],[receipt('apish',2)]),[])
    def test_conflict_pending_final_held(self):
        for s in ('conflict','final','pending','failed'):
            self.assertEqual(action([pick()],[receipt('mov',2,status=s)]),[])
    def test_no_recodex_repeat(self):
        self.assertEqual(action([pick()],[receipt('mov',10),receipt('apish',3),receipt('recodex',1)])[0]['source'],'control')
    def test_bad_receipt(self):
        for r in (receipt('mov',-1),receipt('mov',1,league='setka')):
            with self.assertRaises(ValueError): action([pick()],[r])
    def test_duplicate_identity(self):
        with self.assertRaises(ValueError): action([pick(),pick()],[])
    def test_midnight(self):
        n = datetime(2027,1,1,0,20,tzinfo=timezone.utc)
        p = dict(id='x',league='elite',start='2026-12-31T23:40:00+00:00')
        self.assertEqual({a['day'] for a in plan([p],[],n)['actions']},{'2026-12-31','2027-01-01'})
    def test_quota(self):
        a=LIVE['czech']; p=Proof(a,'acct','recodex',50,NOW+timedelta(hours=1),
            NOW-timedelta(minutes=1),True,True)
        def cap(ps, cs=(), alias=a, n=NOW):
            return capacity(ps,cs,n,'recodex','live',alias,'czech')
        c=dict(provider='recodex',account='acct',alias=a,state='complete',
            reset=p.reset,reserved=NOW-timedelta(days=1))
        self.assertEqual(cap([p]),50)
        self.assertEqual(cap([p],[c]*50),0)
        self.assertEqual(cap([p],[dict(c,state='pending')]),0)
        self.assertEqual(cap([p],[dict(c,reserved=NOW)]),49)
        self.assertEqual(cap([p,replace(p,alias=HISTORY[0])]),0)
        self.assertEqual(cap([replace(p,observed=NOW-timedelta(minutes=4))]),0)
        self.assertEqual(cap([replace(p,no_other_billed_quota=False)]),0)
        self.assertEqual(cap([p],alias=HISTORY[0]),0)
        self.assertEqual(cap([p],n=p.reset),0)

if __name__ == '__main__': unittest.main()
