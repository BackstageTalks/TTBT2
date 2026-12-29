"""Owner-approved TT-only equivalent contract, with actual source retained."""
import copy
import unittest
from datetime import timedelta

from ttbt_display import project
from ttbt_tipsport import validate,BOOK
from test_tipsport import event
from ttbt_top5 import (TIPS_EQUIVALENCE_SWITCH,RESTORED,V5_SHADOW,freeze,
                       verified_sk_quote,daily_summary,betting_day,books)


class TipsportEquivalence(unittest.TestCase):
    def setUp(self):
        self.now=TIPS_EQUIVALENCE_SWITCH+timedelta(minutes=1)
        self.start=(self.now+timedelta(hours=1)).isoformat()
        captured=validate(event(self.start,self.now.isoformat()),self.now)
        self.assertIsNotNone(captured)
        self.q=dict(provider='Pulse',bookmaker=BOOK,source=captured['source'],
                    odds=captured['odds'],observed=captured['observed'])

    def test_exact_collector_contract_only(self):
        self.assertTrue(verified_sk_quote(self.q))
        self.assertEqual(self.q['source'],'https://www.tipsport.cz/kurzy/zapas/stolni-tenis-a-b/99000007')
        for change in (
                dict(observed=(TIPS_EQUIVALENCE_SWITCH-timedelta(seconds=1)).isoformat()),
                dict(bookmaker='Tipsport SK'),dict(bookmaker='Other CZ'),dict(provider='Other'),
                dict(source='https://www.tipsport.sk/kurzy/zapas/stolni-tenis-a-b/99000007'),
                dict(source='https://www.tipsport.cz.example/kurzy/zapas/stolni-tenis-a-b/99000007'),
                dict(source='https://www.tipsport.cz@evil.example/kurzy/zapas/stolni-tenis-a-b/99000007'),
                dict(source='http://www.tipsport.cz/kurzy/zapas/stolni-tenis-a-b/99000007'),
                dict(source='https://www.tipsport.cz/kurzy/zapas/99000007'),
                dict(source=self.q['source']+'/extra'),dict(source=self.q['source']+'?x=1'),
                dict(source=self.q['source']+'#fragment'),dict(observed=None)):
            self.assertFalse(verified_sk_quote(dict(self.q,**change)),change)

    def test_public_top_and_private_comparator_use_same_quote_contract(self):
        now=self.now
        def row(p,odds,**q):
            return dict(start=self.start,players=['a','b'],ids=['A','B'],
                        issued=TIPS_EQUIVALENCE_SWITCH.isoformat(),match_a=p,
                        quotes=[dict(self.q,odds=odds,**q)])
        fs={'yes':row(.72,[1.5,1.5]),'prob':row(.7199,[1.8,2.4]),
            'price':row(.8,[1.49,2.4]),'market':row(.8,[1.8,1.79]),
            'foreign':row(.8,[1.8,2.4],source='https://www.tipsport.cz.example/kurzy/zapas/index/123'),
            'future':row(.8,[1.8,2.4],observed=(now+timedelta(seconds=1)).isoformat())}
        cards={i:[i,self.start,'a','b',None,None,'','scheduled','A','B',now.isoformat()] for i in fs}
        public=freeze([],fs,cards,now,True,RESTORED)
        self.assertEqual(list(public[0]['picks']),['yes'])
        p=public[0]['picks']['yes']
        self.assertEqual((p['quote']['bookmaker'],p['quote']['source'],p['price']),
                         ('Tipsport',self.q['source'],1.50))
        self.assertEqual(p['books'][0]['book'],'Tipsport')
        board=project(dict(generated=now.isoformat(),daily150=daily_summary(public,cards,now)),betting_day(now))
        self.assertEqual(board['items'][0]['book'],'Tipsport')
        self.assertEqual(board['items'][0]['books'],[dict(book='Tipsport',price=1.5)])
        self.assertNotIn('source',board['items'][0]) # existing display schema intentionally strips source
        original=copy.deepcopy(public)
        books(p,[dict(self.q,odds=[2.5,1.5])],public[0]['frozen'],now+timedelta(minutes=1))
        freeze(public,{'yes':fs['yes']},cards,now+timedelta(minutes=1),True,RESTORED)
        self.assertEqual(public,original)
        v5={i:dict(p,model='elite-v5-01') for i,p in fs.items()}
        shadow=freeze([],v5,cards,now,True,V5_SHADOW)
        self.assertEqual(set(shadow[0]['picks']),{'yes','prob'}) # existing raw 60% comparator unchanged
        self.assertEqual(shadow[0]['picks']['yes']['quote']['source'],self.q['source'])


if __name__=='__main__':
    unittest.main()
