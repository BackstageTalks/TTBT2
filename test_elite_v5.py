import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import ttbt_elite_live as live
import ttbt_elite_v5 as v5
from test_elite_v4 import A,B,NOW,V4,card
from ttbt_links import unlinked
from ttbt_rich import NAME,load,save

C = 'official-elite:3'


class V5(unittest.TestCase):
    setUp,write = V4.setUp,V4.write

    def run_at(self,now):
        with patch.object(v5,'timestamp',return_value=now):
            v5.shadow(self.root,now)
        return load(self.root/v5.VERSION/'shadow.json')

    def test_solver(self):
        x = v5.solve([[4.],[1.,3.],[0.,1.,2.]],[1.,2.,3.])
        for got,want in zip((4*x[0]+x[1],x[0]+3*x[1]+x[2],x[1]+2*x[2]),(1,2,3)):
            self.assertAlmostEqual(got,want)

    def test_ratings_link_groups(self):
        # C never met A, but beat B more clearly than A did.
        r = v5.ratings({(A,B):6.,(B,A):4.,(C,B):8.,(B,C):2.})
        self.assertGreater(r[C],r[A])
        self.assertGreater(r[A],r[B])
        self.assertAlmostEqual(sum(r.values()),0,places=3)

    def test_model_is_symmetric(self):
        model = load(v5.MODEL)
        self.assertEqual(model['half_lives'],list(v5.HALF_LIVES))
        self.assertEqual(model['ridge'],v5.RIDGE)
        ab = v5.predict(self.root,{'x':self.forecast},NOW)['x']
        ba = v5.predict(self.root,{'x':dict(self.forecast,ids=[B,A])},NOW)['x']
        self.assertGreater(ab,.5)
        self.assertAlmostEqual(ab+ba,1)

    def test_frozen_once_and_v3_untouched(self):
        before = (self.root/NAME/'forecasts.json').read_bytes()
        first = self.run_at(NOW)
        self.assertEqual((set(first),first['x']['v3_a'],first['x']['linked']),({'x'},.65,True))
        self.assertEqual(self.run_at(NOW+timedelta(minutes=5)),first)
        self.assertEqual((self.root/NAME/'forecasts.json').read_bytes(),before)

    def test_only_earlier_days_received_by_now(self):
        base = v5.predict(self.root,{'x':self.forecast},NOW)['x']
        def after(played,seen):
            self.cards['t'] = card('t',played,A,B,[0,3],seen)
            self.write()
            return v5.predict(self.root,{'x':self.forecast},NOW)['x']
        yesterday = NOW-timedelta(days=1)
        self.assertEqual(after(NOW-timedelta(hours=2),NOW-timedelta(hours=1)),base)
        self.assertEqual(after(yesterday,NOW+timedelta(minutes=1)),base)
        self.assertLess(after(yesterday,NOW-timedelta(hours=1)),base)

    def test_score(self):
        p = dict(start=self.start.isoformat(),ids=[A,B],v3_a=.75,v5_a=.8,odds=[1.5,2.6],linked=True)
        done = {'x':card('x',self.start,score=[3,0])}
        r = v5.score({'x':p},done)
        self.assertEqual([r['picks'][k]['roi'] for k in ('v3','v5')],[.5,.5])
        self.assertIsNone(r['passed'])
        with patch.object(v5,'REVIEW',1):
            self.assertTrue(v5.score({'x':p},done)['passed'])
        r = v5.score({'x':dict(p,linked=False)},done)
        self.assertEqual([r['picks'][k]['n'] for k in ('v3','v5','v3_unlinked','v5_unlinked')],[1]*4)


    def test_v6_adds_the_price_and_is_symmetric(self):
        model = load(v5.PRICED)
        self.assertEqual(len(model['weights']),5)
        x = [.3,.2,.1,.4]
        q = v5.with_price(x,[1.5,2.6],model)
        self.assertAlmostEqual(q+v5.with_price([-v for v in x],[2.6,1.5],model),1)
        self.assertGreater(q,v5.with_price(x,[1.8,2.0],model))
        first = self.run_at(NOW)['x']
        x = v5.inputs(self.root,{'x':self.forecast},NOW)['x']
        self.assertAlmostEqual(first['v6_a'],v5.with_price(x,first['odds'],model))
        self.assertAlmostEqual(first['v5_a'],v5.predict(self.root,{'x':self.forecast},NOW)['x'])

    def test_v7_adds_v3_and_is_symmetric(self):
        model = load(v5.JOINT)
        self.assertEqual(len(model['weights']),6)
        x = [.3,.2,.1,.4]
        q = v5.joint(.7,x,[1.5,2.6],model)
        self.assertAlmostEqual(q+v5.joint(.3,[-v for v in x],[2.6,1.5],model),1)
        self.assertGreater(q,v5.joint(.6,x,[1.5,2.6],model))
        self.assertLess(v5.joint(1.,x,[1.5,2.6],model),1)
        first = self.run_at(NOW)['x']
        x = v5.inputs(self.root,{'x':self.forecast},NOW)['x']
        self.assertAlmostEqual(first['v7_a'],v5.joint(first['v3_a'],x,first['odds'],model))

    def test_score_v7(self):
        p = dict(start=self.start.isoformat(),ids=[A,B],v3_a=.75,v5_a=.7,v6_a=.75,odds=[1.5,2.6],linked=True)
        done = {'x':card('x',self.start,score=[3,0])}
        # Issued before V7: V6 counts, V7 does not.
        r = v5.score({'x':p},done)
        self.assertEqual((r['v6']['paired']['v6']['n'],r['v7']['paired']['v7']['n']),(1,0))
        with patch.object(v5,'REVIEW_PRICED',1):
            for q,passed in ((.8,True),(.74,False)):
                self.assertIs(v5.score({'x':dict(p,v7_a=q)},done)['v7']['passed'],passed)

    def test_score_v6(self):
        p = dict(start=self.start.isoformat(),ids=[A,B],v3_a=.75,v5_a=.7,odds=[1.5,2.6],linked=True)
        done = {'x':card('x',self.start,score=[3,0])}
        self.assertEqual(v5.score({'x':p},done)['v6']['paired']['v6']['n'],0)    # issued before V6
        for q,passed in ((.8,True),(.65,False),(.6,False)):
            with patch.object(v5,'REVIEW_PRICED',1):
                self.assertIs(v5.score({'x':dict(p,v6_a=q)},done)['v6']['passed'],passed)
        # Better on average than the price, but not beyond chance.
        two = {'x':dict(p,v6_a=.8),'y':dict(p,v6_a=.64)}
        with patch.object(v5,'REVIEW_PRICED',2):
            self.assertFalse(v5.score(two,dict(done,y=card('y',self.start,score=[3,0])))['v6']['passed'])
        r = v5.score({'x':dict(p,v6_a=.8)},done)['v6']
        self.assertEqual((r['passed'],r['picks']),(None,dict(n=1,hit=1.,roi=.5)))


class Links(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root/NAME).mkdir()
        save(self.root/NAME/'history.json',dict(cards={},scores={}))
        self.cards = {}

    def play(self,a,b,days=3):
        i = str(len(self.cards))
        self.cards[i] = card(i,NOW-timedelta(days=days),a,b,[3,0])

    def check(self):
        f = {'x':dict(start=(NOW+timedelta(hours=1)).isoformat(),ids=[A,B])}
        return bool(unlinked(self.root,f,self.cards,NOW))

    def test_groups(self):
        for i in range(10,20):
            self.play(A,f'official-elite:{i}')
            self.play(B,f'official-elite:{i+8}')
        self.assertTrue(self.check())            # 2 of 10 opponents shared
        self.play(B,'official-elite:10')
        self.play(A,'official-elite:20')
        self.assertFalse(self.check())           # 4 of 11

    def test_meeting_links_for_45_days(self):
        self.assertTrue(self.check())
        self.play(A,B,46)
        self.assertTrue(self.check())
        self.play(A,B,45)
        self.assertFalse(self.check())

    def test_they_are_offered_and_only_measured(self):
        from ttbt_top5 import daily_summary,update
        start = NOW+timedelta(hours=1)
        q = dict(provider='Pulse',bookmaker='Niké SK',observed=NOW.isoformat(),odds=[1.55,2.6])
        self.cards['x'] = card('x',start,seen=NOW)
        save(self.root/'official.json',self.cards)
        save(self.root/NAME/'forecasts.json',{'x':dict(start=start.isoformat(),ids=[A,B],players=['a','b'],
                                                       match_a=.8,issued=NOW.isoformat(),quotes=[q])})
        read = lambda n:load(self.root/NAME/n)
        with patch('ttbt_top5.unlinked',side_effect=ValueError):    # a failure leaves the offer alone
            update(self.root,NOW)
        self.assertFalse((self.root/NAME/'links.json').exists())
        offer = read('daily150.json')
        self.assertEqual([list(b['picks']) for b in offer],[['x']])
        self.assertNotIn('linked',json.dumps(daily_summary(offer,self.cards,NOW)))    # never published
        update(self.root,NOW)
        self.assertEqual((read('daily150.json'),read('links.json')['linked']),(offer,{'x':False}))
        # The mark stays as issued although the pair has met since, and the result counts once.
        self.play(A,B)
        self.cards['x'] = card('x',start,score=[3,0])
        save(self.root/'official.json',self.cards)
        update(self.root,NOW+timedelta(hours=3))
        report = read('links.json')
        self.assertEqual(report['linked'],{'x':False})
        for rule in report['rules'].values():
            self.assertEqual((rule['linked']['n'],rule['unlinked']['n'],rule['unlinked']['roi']),(0,1,.55))


class Names(unittest.TestCase):
    def ingest(self,**change):
        r = card('t',NOW-timedelta(days=1),score=[3,0])
        c = dict(id=r[0],time=NOW-timedelta(days=1),name_a='Jan Alpha',name_b='Karel Beta',score=(3,0),
                 player_a_id=A,player_b_id=B,observed=NOW,source='url',points=(),margins=())
        r[2:4] = 'Alpha Jan','Karel Beta'
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            save(t/'official.json',{'t':r})
            for n in ('day-1','event-1'):
                (t/(n+'.html')).write_text('x')
            with patch.object(live,'list_tournaments',return_value={'1':1}), \
                 patch.object(live,'parse_tournament',return_value=[SimpleNamespace(**dict(c,**change))]):
                return live.ingest(t,t)

    def test_swapped_name_is_the_same_result(self):
        self.assertEqual(self.ingest()['t'][2],'Alpha Jan')

    def test_changed_score_or_player_still_stops(self):
        for change in (dict(score=(3,1)),dict(player_a_id=C),dict(time=NOW)):
            with self.subTest(change), self.assertRaises(ValueError):
                self.ingest(**change)


if __name__=='__main__':
    unittest.main()
