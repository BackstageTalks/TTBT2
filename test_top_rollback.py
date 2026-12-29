import copy
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from ttbt_top5 import (FINAL,FINAL_LOW,RESTORED,RESTORE_SWITCH,V5_SHADOW,
                       NAME,public_rule,update,freeze,daily_summary,betting_day)
from ttbt_display import project


class TopRollback(unittest.TestCase):
    def test_owner_cutover_and_entrypoint(self):
        before=RESTORE_SWITCH-timedelta(seconds=1)
        now=RESTORE_SWITCH+timedelta(minutes=1)
        start=(now+timedelta(hours=1)).isoformat()
        self.assertIs(public_rule(before),FINAL)
        self.assertIs(public_rule(RESTORE_SWITCH),RESTORED)
        self.assertEqual((RESTORED['probability'],RESTORED['market'],RESTORED['odds']),(.72,.50,1.50))
        def f(p,odds,book='Niké SK',source='https://www.nike.sk/tipovanie/zapas/1',at=now):
            return dict(start=start,players=['a','b'],ids=['A','B'],issued=before.isoformat(),match_a=p,
                        quotes=[dict(provider='Pulse',bookmaker=book,source=source,observed=at.isoformat(),odds=odds)])
        fs={'prior':f(.83,[1.7,2.1],at=before),
            'late_prior':f(.83,[1.7,2.1]),
            'v3':f(.72,[1.5,1.5]),'v5':f(.7199,[1.7,2.1]),'low':f(.5,[1.42,2.75]),
            'price':f(.81,[1.49,2.4]),'market':f(.81,[1.7,1.69]),
            'cz':f(.81,[1.7,2.1],'Tipsport','https://www.tipsport.cz/kurzy/zapas/1'),
            'precut':f(.81,[1.7,2.1],at=before)}
        chance={'prior':.8,'late_prior':.8,'v3':.61,'v5':.70,'low':.76}
        cards={i:[i,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()] for i in fs}
        old=freeze([],{'prior':dict(fs['prior'],match_a=.8,model='elite-v5-01')},cards,before,True,FINAL)
        self.assertEqual(list(old[0]['picks']),['prior'])
        # Same already-issued fixture gets a new, otherwise qualifying SK quote.
        # Neither restored TOP nor prospective shadow may count it again.
        fs['prior']['quotes'].extend(f(.83,[1.7,2.1])['quotes'])
        # Old main may still issue FINAL after the decision but before deployment.
        # It is pre-rollout, and must remain excluded from both prospective cohorts.
        old=freeze(old,{'late_prior':dict(fs['late_prior'],match_a=.8,model='elite-v5-01')},cards,now,True,FINAL)
        self.assertEqual(list(old[1]['picks']),['late_prior'])
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); folder=root/NAME; folder.mkdir()
            (root/'official.json').write_text(json.dumps(cards))
            (folder/'forecasts.json').write_text(json.dumps(fs))
            (folder/'history.json').write_text(json.dumps({'cards':{}}))
            (folder/'daily150.json').write_text(json.dumps(old))
            for n in ('old-rule.json','rule-140.json','rule-wide.json'):
                (folder/n).write_text('[]')
            read=lambda n:json.loads((folder/n).read_text())
            with patch('ttbt_elite_v5.predict',return_value=chance) as predict:
                update(root,now,eligible_quotes={i:p['quotes'] for i,p in fs.items()})
                self.assertEqual(predict.call_count,1) # existing lower-floor V5 prediction reused
                first=read('daily150.json')
                self.assertEqual(first[0],old[0])
                self.assertEqual(first[:2],old)
                self.assertEqual(len(first),3)
                self.assertEqual(list(first[2]['picks']),['v3'])
                self.assertEqual(first[2]['rule'],RESTORED['name'])
                self.assertEqual(first[2]['picks']['v3']['rank'],3)
                self.assertEqual(first[2]['picks']['v3']['probability'],.72)
                self.assertEqual(first[2]['picks']['v3']['price'],1.50)
                self.assertEqual(list(read('rule-140.json')[0]['picks']),['low'])
                self.assertEqual(read('rule-140.json')[0]['picks']['low']['model'],'elite-v5-01')
                shadow=read('rule-v5-shadow.json')
                self.assertEqual(set(shadow[0]['picks']),{'v3','v5'})
                self.assertEqual(shadow[0]['rule'],V5_SHADOW['name'])
                self.assertEqual(sorted(p['rank'] for p in shadow[0]['picks'].values()),[3,4])
                self.assertTrue(all(p['model']=='elite-v5-01' for p in shadow[0]['picks'].values()))
                score=read('rule-score.json')['rules']
                self.assertEqual([score[r['name']]['pending'] for r in (FINAL,RESTORED,V5_SHADOW,FINAL_LOW)],[2,1,2,1])
                projected=project(dict(generated=now.isoformat(),daily150=daily_summary(first,cards,now)),betting_day(now))
                self.assertEqual(len(projected['items']),3)
                update(root,now+timedelta(minutes=1),eligible_quotes={i:p['quotes'] for i,p in fs.items()})
            self.assertEqual(read('daily150.json'),first)
            self.assertEqual(read('rule-v5-shadow.json'),shadow)
            self.assertEqual(read('forecasts.json'),fs)

    def test_comparator_preserves_remaining_daily_cap(self):
        now=RESTORE_SWITCH+timedelta(minutes=1)
        start=(now+timedelta(hours=1)).isoformat()
        f=dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=.8,
               quotes=[dict(provider='Pulse',bookmaker='Niké SK',source='https://www.nike.sk/tipovanie/zapas/1',observed=now.isoformat(),odds=[1.6,2.4])])
        fs={'a':f,'b':f}
        cards={i:[i,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()] for i in fs}
        self.assertEqual(freeze([],fs,cards,now,True,V5_SHADOW,daily_taken_offset=100),[])
        batch,=freeze([],fs,cards,now,True,V5_SHADOW,daily_taken_offset=99)
        self.assertEqual(len(batch['picks']),1)
        self.assertEqual(next(iter(batch['picks'].values()))['rank'],100)

    def test_v5_unavailable_does_not_block_restored_top(self):
        now=RESTORE_SWITCH+timedelta(minutes=1); start=(now+timedelta(hours=1)).isoformat()
        fs={'a':dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=.8,
                     quotes=[dict(provider='Pulse',bookmaker='Niké SK',source='https://www.nike.sk/tipovanie/zapas/1',observed=now.isoformat(),odds=[1.6,2.4])])}
        cards={'a':['a',start,'a','b',None,None,'','scheduled','A','B',now.isoformat()]}
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); folder=root/NAME; folder.mkdir()
            (root/'official.json').write_text(json.dumps(cards))
            (folder/'forecasts.json').write_text(json.dumps(fs))
            with patch('ttbt_elite_v5.predict',side_effect=ValueError):
                update(root,now)
            read=lambda n:json.loads((folder/n).read_text())
            self.assertEqual(list(read('daily150.json')[0]['picks']),['a'])
            self.assertEqual(read('rule-140.json'),[])
            self.assertEqual(read('rule-v5-shadow.json'),[])


if __name__=='__main__':
    unittest.main()
