import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from test_elite_v4 import A,B,NOW,card
from ttbt_elite_v5 import VERSION
from ttbt_overview import report,update
from ttbt_rich import NAME,save

START = NOW+timedelta(hours=2)
LATER = START+timedelta(hours=1)


def quote(odds,minutes,book='Niké SK'):
    return dict(provider='Pulse',bookmaker=book,observed=(NOW+timedelta(minutes=minutes)).isoformat(),odds=odds)


class Overview(unittest.TestCase):
    def setUp(self):
        self.p = dict(start=START.isoformat(),ids=[A,B],players=['a','b'],v3_a=.8,v5_a=.75,v6_a=.74,v7_a=.6,
                      odds=[1.5,2.6],linked=True,bookmaker='Niké SK',observed=NOW.isoformat())
        self.f = dict(start=START.isoformat(),ids=[A,B],quotes=[quote([1.5,2.6],0)])
        self.done = {'x':card('x',START,score=[3,1])}

    def run_report(self,now=LATER):
        return report({'x':self.p},{'x':self.f},self.done,now)

    def test_results_and_agreement(self):
        r = self.run_report()
        self.assertEqual({m:v['n'] for m,v in r['models'].items()},dict(v3=1,v5=1,v6=1,v7=1,market=1))
        self.assertEqual({g:(v['issued'],v['roi']) for g,v in r['picks'].items()},
                         dict(v3=(1,.5),v5=(1,.5),v6=(1,.5),v7=(0,None),v3_v5_agree=(1,.5),v3_alone=(0,None)))
        self.p['v5_a'] = .7
        r = self.run_report()
        self.assertEqual((r['picks']['v3_v5_agree']['n'],r['picks']['v3_alone']['n']),(0,1))

    def test_fixtures_without_every_model_are_left_out(self):
        self.p.pop('v7_a')
        self.assertEqual(self.run_report()['fixtures'],0)

    def test_price_movement(self):
        # Another bookmaker and a price seen after the start do not count.
        self.f['quotes'] += [quote([1.4,2.9],60),quote([1.45,2.7],30),quote([1.2,4.],90,'Tipsport'),quote([1.1,6.],121)]
        r = self.run_report()
        self.assertAlmostEqual(r['picks']['v3']['price_gain']['mean'],1.5/1.4-1)
        to = {m:r['models'][m]['price_moves_to_model'] for m in ('v3','v7')}
        self.assertAlmostEqual(to['v3']['mean'],2.9/4.3-2.6/4.1)
        self.assertAlmostEqual(to['v7']['mean'],-to['v3']['mean'])    # .60 is below the first price
        self.assertEqual((to['v3']['right'],to['v7']['right']),(1,0))

    def test_no_movement_before_the_start_or_without_a_second_price(self):
        self.assertEqual(self.run_report()['models']['v3']['price_moves_to_model']['n'],0)
        self.f['quotes'].append(quote([1.4,2.9],60))
        self.assertEqual(self.run_report(START-timedelta(minutes=1))['models']['v3']['price_moves_to_model']['n'],0)

    def test_public_wide_report_is_separate_from_private_shadow(self):
        from ttbt_overview import page
        from ttbt_top5 import RULE,WIDE,PUBLIC_WIDE
        data=dict(generated='2026-12-26T05:10:00Z',fixtures=0,models={},picks={})
        rules={RULE['name']:dict(n=2,hit=.5,roi=-.1),
               PUBLIC_WIDE['name']:dict(n=3,hit=2/3,roi=.2),
               WIDE['name']:dict(n=4,hit=.75,roi=.3)}
        body=page(data,rules,{})
        self.assertIn('| verejné, kurz od 1,50, od 24. decembra | 2 |',body)
        self.assertIn('| verejné, kurz od 1,50 a trh aspoň 50 % (nové) | 3 |',body)
        self.assertIn('| kurz od 1,50 a trh aspoň 50 %, súkromne od 24. decembra | 4 |',body)
        self.assertNotIn('(nové)',page(data,{RULE['name']:rules[RULE['name']]},{}))

    def test_files(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root/NAME).mkdir()
            update(root,LATER)    # nothing saved yet
            (root/VERSION).mkdir()
            for path,data in ((root/VERSION/'shadow.json',{'x':self.p}),(root/NAME/'forecasts.json',{'x':self.f}),
                              (root/'official.json',self.done)):
                save(path,data)
            before = {p:p.read_bytes() for p in root.rglob('*.json') if p.name!='overview.json'}
            update(root,LATER)
            self.assertEqual({p:p.read_bytes() for p in before},before)
            text = (root/'PREHLAD.md').read_text(encoding='utf8')
            self.assertIn('| V3 | 1 | 1 | 100,0 % | +50,0 % | – | 0 |',text)
            self.assertEqual(json.loads((root/'overview.json').read_text(encoding='utf8'))['fixtures'],1)


if __name__=='__main__':
    unittest.main()
