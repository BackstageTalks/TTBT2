import unittest
from datetime import timedelta
from unittest.mock import patch
import ttbt_elite_v5 as v5
import ttbt_elite_v8 as v8
from test_elite_v4 import A,B,NOW,V4,card
from ttbt_rich import NAME,load,save


class V8(unittest.TestCase):
    setUp,write = V4.setUp,V4.write

    def test_point_cutoff(self):
        day = NOW.date()
        end = v5.midnight(day)
        m = v8.Match('late',day-timedelta(days=1),A,B,3,0,None,None)
        for minutes,expected in [(30,False),(59,False),(60,True)]:
            start = end-timedelta(minutes=minutes)
            self.assertEqual(v8.points_ready(start,end),expected)
            weights = v8.point_weights([(m,start)],{'late':(start,[(11,5)]*3)},day,30)
            self.assertEqual(bool(weights),expected)

    def run_at(self,now):
        with patch.object(v8,'timestamp',return_value=now):
            v8.shadow(self.root,now)
        return load(self.root/v8.VERSION/'shadow.json')

    def test_totals_need_matching_sets(self):
        self.assertEqual(v8.totals([(11,5),(9,11),(11,8),(11,9)],3,1),(42,33))
        self.assertIsNone(v8.totals([(11,5)],3,0))
        self.assertIsNone(v8.totals([],3,0))

    def test_model_is_symmetric_and_uses_the_price(self):
        model = load(v8.MODEL)
        self.assertEqual((model['half_lives'],len(model['weights'])),(list(v5.HALF_LIVES),6))
        self.assertEqual(model['ridge'],[v5.RIDGE,v8.POINT_RIDGE])
        x = [.05*i-.6 for i in range(27)]
        q = v8.infer(x,[1.5,2.6],model)
        self.assertAlmostEqual(q+v8.infer([-v for v in x],[2.6,1.5],model),1)
        self.assertGreater(q,v8.infer(x,[1.8,2.0],model))

    def test_inputs(self):
        x = v8.inputs(self.root,{'x':self.forecast},NOW)['x']
        self.assertEqual(len(x),27)
        self.assertEqual(x[20:24],v5.inputs(self.root,{'x':self.forecast},NOW)['x'])
        self.assertEqual(x[24:],[0.]*3)            # no points known
        swapped = v8.inputs(self.root,{'x':dict(self.forecast,ids=[B,A])},NOW)['x']
        for p,q in zip(x,swapped):
            self.assertAlmostEqual(p,-q,places=6)

    def test_points_rate_players(self):
        for i,c in self.cards.items():
            if i!='x':
                n = c[4]+c[5]
                save(self.root/'points.json',dict(load(self.root/'points.json'),**{i:[16]*n}))
                save(self.root/'margins.json',dict(load(self.root/'margins.json'),
                     **{i:[6 if c[4]>c[5] else -6]*3+[-6 if c[4]>c[5] else 6] if n==4 else []}))
                if c[4]<c[5]:                      # the loser won the first set
                    save(self.root/'margins.json',dict(load(self.root/'margins.json'),**{i:[6,-6,-6,-6]}))
                else:
                    save(self.root/'margins.json',dict(load(self.root/'margins.json'),**{i:[-6,6,6,6]}))
        x = v8.inputs(self.root,{'x':self.forecast},NOW)['x']
        self.assertTrue(all(v>0 for v in x[24:]))

    def test_only_results_received_by_now(self):
        base = v8.inputs(self.root,{'x':self.forecast},NOW)['x']
        self.cards['t'] = card('t',NOW-timedelta(days=2),A,B,[0,3],NOW+timedelta(minutes=1))
        self.write()
        self.assertEqual(v8.inputs(self.root,{'x':self.forecast},NOW)['x'],base)

    def test_frozen_once_and_others_untouched(self):
        before = (self.root/NAME/'forecasts.json').read_bytes()
        first = self.run_at(NOW)
        self.assertEqual(set(first),{'x'})
        x = v8.inputs(self.root,{'x':self.forecast},NOW)['x']
        self.assertAlmostEqual(first['x']['v8_a'],v8.infer(x,first['x']['odds'],load(v8.MODEL)))
        self.assertEqual(self.run_at(NOW+timedelta(minutes=5)),first)
        self.assertEqual((self.root/NAME/'forecasts.json').read_bytes(),before)
        self.assertFalse((self.root/v5.VERSION).exists())
        self.assertEqual(self.run_at(self.start),first)

    def test_score_on_the_same_price_only(self):
        p = dict(start=self.start.isoformat(),ids=[A,B],odds=[1.5,2.6])
        done = {'x':card('x',self.start,score=[3,0])}
        for odds,n in (([1.5,2.6],1),([1.6,2.4],0)):
            r = v8.score({'x':dict(p,v8_a=.8)},{'x':dict(p,odds=odds,v7_a=.7)},done)
            self.assertEqual((r['issued'],r['paired']['v8']['n'],r['version'],r['passed']),(1,n,v8.VERSION,None))


if __name__=='__main__':
    unittest.main()
