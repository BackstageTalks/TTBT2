import tempfile
import unittest
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
import ttbt_elite_v4 as v4
import ttbt_elite_v5 as v5
import ttbt_elite_v8 as v8
from ttbt import UTC
from ttbt_rich import NAME,load,save

NOW = datetime(2026,12,22,12,tzinfo=UTC)
A,B = 'official-elite:1','official-elite:2'


def card(uid,start,a=A,b=B,score=None,seen=None):
    return [uid,start.isoformat(),a,b,*(score or [None,None]),'TT Elite Series',
            'final' if score else 'scheduled',a,b,(seen or start+timedelta(minutes=40)).isoformat(),'url']


class V4(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # Deliberately fabricated weights/trees; no training data or fit results in the test clone.
        models = self.root/"synthetic_models"
        models.mkdir()
        definitions = [(v4,"MODEL",dict(weights=[.01]*25)),
                       (v5,"MODEL",dict(weights=[.15]*4,half_lives=list(v5.HALF_LIVES),ridge=v5.RIDGE)),
                       (v5,"PRICED",dict(weights=[.15]*5)),
                       (v5,"JOINT",dict(weights=[.15]*6)),
                       (v8,"MODEL",dict(weights=[.15]*6,half_lives=list(v5.HALF_LIVES),
                            ridge=[v5.RIDGE,v8.POINT_RIDGE],trees=[[[0,0.,1,2],[-.2],[.2]]]))]
        for module,attr,model in definitions:
            path = models/f"{module.__name__}-{attr}.json"
            save(path,model)
            patcher = patch.object(module,attr,path)
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.root/NAME).mkdir()
        self.cards = {}
        for i in range(40):
            a,b = (A,B) if i%2 else (B,A)
            s = [3,1] if a==A else [1,3]
            t = NOW-timedelta(days=3+i//4,minutes=30*(i%4))
            self.cards[f'h{i}'] = card(f'h{i}',t,a,b,s)
        self.start = NOW+timedelta(hours=1)
        self.cards['x'] = card('x',self.start,seen=NOW)
        q = dict(provider='Pulse',bookmaker='Niké SK',observed=(NOW-timedelta(minutes=1)).isoformat(),odds=[1.6,2.2])
        self.forecast = dict(start=self.start.isoformat(),ids=[A,B],players=['a','b'],match_a=.65,quotes=[q])
        self.write()

    def write(self,forecasts=None):
        save(self.root/'official.json',self.cards)
        for n in ('points','margins'):
            save(self.root/(n+'.json'),{})
        save(self.root/NAME/'history.json',dict(cards={},scores={}))
        save(self.root/NAME/'forecasts.json',forecasts or {'x':self.forecast})

    def run_at(self,now):
        with patch.object(v4,'timestamp',return_value=now):
            v4.shadow(self.root,now)
        return load(self.root/v4.VERSION/'shadow.json')

    def test_symmetry(self):
        model = load(v4.MODEL)
        x = [.1*i-1 for i in range(25)]
        self.assertEqual(len(model['weights']),25)
        self.assertAlmostEqual(v4.infer(x,model)+v4.infer([-i for i in x],model),1)

    def test_frozen_once_and_v3_untouched(self):
        before = (self.root/NAME/'forecasts.json').read_bytes()
        first = self.run_at(NOW)
        self.assertEqual(set(first),{'x'})
        self.assertGreater(first['x']['v4_a'],.5)
        self.assertEqual(first['x']['v3_a'],.65)
        self.assertEqual(self.run_at(NOW+timedelta(minutes=5)),first)
        self.assertEqual((self.root/NAME/'forecasts.json').read_bytes(),before)

    def test_no_price_or_started(self):
        self.write({'x':dict(self.forecast,quotes=[])})
        self.assertEqual(self.run_at(NOW),{})
        self.write()
        self.assertEqual(self.run_at(self.start),{})

    def test_same_day_result_counts_only_when_received(self):
        base = v4.predict(self.root,{'x':self.forecast},NOW)['x']
        played = NOW-timedelta(hours=2)
        self.cards['t'] = card('t',played,B,'official-elite:3',[0,3],NOW-timedelta(hours=1))
        self.write()
        self.assertNotEqual(v4.predict(self.root,{'x':self.forecast},NOW)['x'],base)
        self.cards['t'] = card('t',played,B,'official-elite:3',[0,3],NOW+timedelta(minutes=1))
        self.write()
        self.assertEqual(v4.predict(self.root,{'x':self.forecast},NOW)['x'],base)

    def test_unplayed_fixture_is_not_a_result(self):
        late = dict(self.forecast,start=(NOW+timedelta(hours=6)).isoformat())
        alone = v4.predict(self.root,{'y':late},NOW)['y']
        self.assertEqual(v4.predict(self.root,{'x':self.forecast,'y':late},NOW)['y'],alone)

    def test_score(self):
        p = dict(start=self.start.isoformat(),ids=[A,B],v3_a=.65,v4_a=.7,odds=[1.6,2.2])
        done = {'x':card('x',self.start,score=[3,0])}
        r = v4.score({'x':p},done)
        self.assertAlmostEqual(r['picks']['v4']['roi'],.6)
        self.assertEqual(r['shared_picks'],1)
        self.assertIsNone(r['passed'])
        self.assertLess(r['paired']['v4']['logloss'],r['paired']['v3']['logloss'])
        with patch.object(v4,'REVIEW',1):
            self.assertTrue(v4.score({'x':p},done)['passed'])
        self.assertEqual(v4.score({'x':p},{})['picks']['v3']['n'],0)


if __name__=='__main__':
    unittest.main()
