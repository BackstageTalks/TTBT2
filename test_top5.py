import unittest
from datetime import datetime,timezone,timedelta
from ttbt_top5 import LOW,OLD,books,freeze,summary


class Top5(unittest.TestCase):
    def test_timing_and_roi(self):
        now = datetime.now(timezone.utc)
        start = (now+timedelta(hours=1)).isoformat()
        cards,forecasts = {},{}
        for i in range(30):
            cards[i] = [i,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()]
            q = dict(provider='Pulse',bookmaker='Niké SK',observed=now.isoformat(),odds=[2,1.4])
            forecasts[i] = dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),
                                match_a=.45-i/100,quotes=[q])
        b = freeze([],forecasts,cards,now)
        self.assertEqual(list(b[0]['picks']),[29,28])
        self.assertEqual(len(freeze(b,forecasts,cards,now)),1)
        self.assertFalse(freeze([],forecasts,cards,now+timedelta(minutes=11)))
        self.assertIsNone(summary(b,cards,now)['roi'])
        later = now+timedelta(hours=2)
        cards[29][4:] = [3,0,'','final','B','A',later.isoformat()]
        self.assertAlmostEqual(summary(b,cards,later)['roi'],.4)
        cards[28][4:] = [3,0,'','final','A','B',later.isoformat()]
        self.assertAlmostEqual(summary(b,cards,later)['roi'],-.3)
        cards[28][8] = 'Z'
        self.assertEqual(summary(b,cards,later)['n'],1)

    def test_only_the_morning_batch_has_no_notice(self):
        # UTC, one hour behind Bratislava in winter
        for hour,added in ((4,True),(5,False),(7,False),(8,True),(14,True),(23,True)):
            now = datetime(2026,12,22,hour,tzinfo=timezone.utc)
            start = (now+timedelta(minutes=30)).isoformat()
            cards = {0:[0,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()]}
            q = dict(provider='Pulse',bookmaker='Niké SK',observed=now.isoformat(),odds=[1.5,2.4])
            fs = {0:dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=.8,quotes=[q])}
            with self.subTest(hour=hour):
                self.assertEqual(freeze([],fs,cards,now,True)[0]['picks'][0]['added'],added)

    def test_every_qualifying_match_is_added(self):
        from ttbt_top5 import daily_summary
        now = datetime(2026,12,22,7,tzinfo=timezone.utc)
        cards,fs = {},{}
        def add(i,prob,price=1.5,hours=1):
            start = (now+timedelta(hours=hours)).isoformat()
            cards[i] = [i,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()]
            q = dict(provider='Pulse',bookmaker='Niké SK',observed=now.isoformat(),odds=[price,2])
            fs[i] = dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=prob,quotes=[q])
        add(0,.61); add(1,.70); add(2,.59); add(3,.90,1.49); add(4,.80,hours=22)
        b = freeze([],fs,cards,now,True,OLD)
        # Below 60 %, below 1.50 and tomorrow are out.
        self.assertEqual(list(b[0]['picks']),[1,0])
        for i in range(10,30):
            add(i,.62)
        freeze(b,fs,cards,now,True,OLD)
        picks = [p for x in b for p in x['picks'].values()]
        self.assertEqual([p['rank'] for p in picks],list(range(1,23)))
        self.assertEqual([p['added'] for p in picks],[False]*2+[True]*20)
        self.assertEqual(len(freeze(b,fs,cards,now,True,OLD)),2)
        r = daily_summary(b,cards,now)
        self.assertEqual([r[k]['today'] for k in ('3','5','all')],[3,5,22])

    def test_the_narrow_offer(self):
        now = datetime(2026,12,23,8,tzinfo=timezone.utc)
        start = (now+timedelta(hours=1)).isoformat()
        rows = {'pick':(.72,[1.40,2.75]),'other side':(.28,[2.75,1.40]),'model':(.71,[1.45,2.6]),
                'odds':(.90,[1.39,2.8]),'market':(.80,[1.60,2.2])}
        cards = {i:[i,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()] for i in rows}
        fs = {i:dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=p,
                     quotes=[dict(provider='Pulse',bookmaker='Niké SK',observed=now.isoformat(),odds=o)]) for i,(p,o) in rows.items()}
        self.assertFalse(freeze([],fs,cards,now,True))    # nothing reaches the TOP floor of 1.50
        b = freeze([],fs,cards,now,True,LOW)
        self.assertEqual(set(b[0]['picks']),{'pick','other side'})
        # A price that moves into the rule later still counts.
        later = now+timedelta(minutes=30)
        fs['odds']['quotes'].append(dict(provider='Pulse',bookmaker='Tipsport SK',observed=later.isoformat(),odds=[1.42,2.7]))
        self.assertEqual(list(freeze(b,fs,cards,later,True,LOW)[1]['picks']),['odds'])
        # Another bookmaker may lower the mean to 1.40, for a pick of the former rule only to 1.50.
        new = b[0]['picks']['pick']
        old = dict(new,price=1.52,quote=dict(new['quote'],odds=[1.52,2.4]))
        old.pop('floor')
        q = dict(provider='Pulse',bookmaker='Fortuna SK',observed=later.isoformat(),odds=[1.44,2.6])
        books(new,[q],now.isoformat(),later); books(old,[q],now.isoformat(),later)
        self.assertEqual((new['price'],old['price'],old['skipped']),(1.42,1.52,['Fortuna SK']))

    def test_the_former_rule_continues_privately(self):
        import json,tempfile
        from pathlib import Path
        from ttbt_top5 import NAME,update
        now = datetime(2026,12,23,8,tzinfo=timezone.utc)
        start = (now+timedelta(hours=1)).isoformat()
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); folder = root/NAME; folder.mkdir()
            cards = {i:[i,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()] for i in 'xyztw'}
            f = lambda p,o:dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=p,
                                quotes=[dict(provider='Pulse',bookmaker='Niké SK',observed=now.isoformat(),odds=o)])
            issued = dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),side=0,probability=.61,price=1.6,rank=1,
                          quote=dict(provider='Pulse',bookmaker='Niké SK',observed=now.isoformat(),odds=[1.6,2.2]))
            (root/'official.json').write_text(json.dumps(cards))
            (folder/'forecasts.json').write_text(json.dumps(dict(x=f(.61,[1.6,2.2]),y=f(.62,[1.6,2.2]),z=f(.75,[1.42,2.7]),t=f(.75,[1.50,2.4]),w=f(.75,[1.6,2.2]))))
            (folder/'daily150.json').write_text(json.dumps([dict(frozen='2026-12-22T19:27:00+00:00',eligible=['x'],picks=dict(x=issued))]))
            update(root,now)
            read = lambda n:[i for b in json.loads((folder/n).read_text()) for i in b['picks']]
            self.assertEqual([sorted(read(n)) for n in ('daily150.json','old-rule.json','rule-140.json','rule-wide.json')],
                             [['t','x'],['t','w','x','y'],['t','x','z'],['t','w']])
            score = json.loads((folder/'rule-score.json').read_text())['rules']
            self.assertEqual([score[k]['pending'] for k in ('p72-m60-o150','p72-m60-o140','p60-o150','p72-m50-o150')],[0,2,3,0])    # the last two rules count from later

    def test_the_offer_runs_from_six_to_six(self):
        from ttbt_top5 import local_day
        # 05:59 and 06:00 in Bratislava, in winter and in summer.
        self.assertEqual([str(local_day(t)) for t in ('2026-12-23T04:59:00+00:00','2026-12-23T05:00:00+00:00','2026-07-23T03:59:00+00:00')],
                         ['2026-12-22','2026-12-23','2026-07-22'])

    def test_price_that_reaches_the_floor_later_is_added(self):
        now = datetime(2026,12,22,8,tzinfo=timezone.utc)
        start = (now+timedelta(hours=3)).isoformat()
        cards = {0:[0,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()]}
        q = lambda price,at: dict(provider='Pulse',bookmaker='Niké SK',observed=at.isoformat(),odds=[price,2])
        f = dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=.65,quotes=[q(1.45,now)])
        b = freeze([],{0:f},cards,now,True,OLD)
        self.assertFalse(b)
        later = now+timedelta(hours=1)
        f['quotes'].append(q(1.55,later))
        self.assertEqual(freeze(b,{0:f},cards,later,True,OLD)[0]['picks'][0]['price'],1.55)

    def test_public_wide_cutover_and_exact_gates(self):
        from ttbt_top5 import PUBLIC_WIDE,PUBLIC_WIDE_SWITCH,RULE,WIDE,public_rule
        self.assertIs(public_rule(PUBLIC_WIDE_SWITCH-timedelta(seconds=1)),RULE)
        self.assertIs(public_rule(PUBLIC_WIDE_SWITCH),PUBLIC_WIDE)
        self.assertEqual((RULE['market'],LOW['market'],WIDE['market']),(.60,.60,.50))
        now = PUBLIC_WIDE_SWITCH+timedelta(minutes=11)
        start = (now+timedelta(hours=1)).isoformat()
        cards,fs = {},{}
        def add(i,p,odds,book='Niké SK',source='https://www.nike.sk/tipovanie/zapas/123',at=None):
            cards[i] = [i,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()]
            fs[i] = dict(start=start,players=['a','b'],ids=['A','B'],issued=(PUBLIC_WIDE_SWITCH-timedelta(hours=1)).isoformat(),
                         match_a=p,quotes=[dict(provider='Pulse',bookmaker=book,observed=(at or now).isoformat(),odds=odds,source=source)])
        add('exact',.72,[1.50,1.50])
        add('wide',.75,[1.70,2.1])
        add('other',.28,[1.81,1.70],book='Fortuna SK',source='https://www.ifortuna.sk/stavkovanie/stolny-tenis/tt-elite/zapas')
        add('price',.80,[1.49,2.4])
        add('probability',.7199,[1.70,2.1])
        add('market',.80,[1.70,1.69])
        add('czech',.85,[1.70,2.1],book='Tipsport',source='https://www.tipsport.cz/kurzy/zapas/123')
        add('wrong',.90,[1.70,2.1],source='https://www.nike.sk.example/tipovanie/zapas/123')
        add('missing',.90,[1.70,2.1],source=None)
        add('past',.90,[1.70,2.1],at=PUBLIC_WIDE_SWITCH-timedelta(seconds=1))
        add('stale',.90,[1.70,2.1],at=now-timedelta(minutes=10,seconds=1))
        add('future',.90,[1.70,2.1],at=now+timedelta(seconds=1))
        self.assertEqual(freeze([],fs,cards,PUBLIC_WIDE_SWITCH-timedelta(seconds=1),True,PUBLIC_WIDE),[])
        b=freeze([],fs,cards,now,True,public_rule(now))
        self.assertEqual(set(b[0]['picks']),{'exact','wide','other'})
        self.assertEqual(b[0]['rule'],PUBLIC_WIDE['name'])
        self.assertEqual(b[0]['picks']['exact']['price'],1.50)
        self.assertEqual(b[0]['picks']['other']['side'],1)
        self.assertEqual(b[0]['picks']['wide']['books'][0]['price'],1.70)
        self.assertIn('czech',freeze([],fs,cards,now,True,WIDE)[0]['picks'])
        self.assertNotIn('wide',set(p for batch in freeze([],fs,cards,now,True,RULE) for p in batch['picks']))

    def test_public_wide_no_retrofill_or_price_mutation(self):
        import copy
        from ttbt_top5 import PUBLIC_WIDE,PUBLIC_WIDE_SWITCH
        now=PUBLIC_WIDE_SWITCH+timedelta(minutes=10); start=(now+timedelta(hours=2)).isoformat()
        cards={0:[0,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()]}
        def q(price,at,book='Niké SK',source='https://www.nike.sk/tipovanie/zapas/123'):
            return dict(provider='Pulse',bookmaker=book,observed=at.isoformat(),odds=[price,2.1],source=source)
        f=dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=.75,quotes=[q(1.49,now)])
        b=freeze([],{0:f},cards,now,True,PUBLIC_WIDE)
        self.assertEqual(b,[])
        later=now+timedelta(minutes=30)
        f['quotes'].append(q(1.70,later))
        freeze(b,{0:f},cards,later,True,PUBLIC_WIDE)
        self.assertEqual(b[0]['picks'][0]['price'],1.70)
        original=copy.deepcopy(b)
        future=later+timedelta(minutes=5)
        f['quotes'] += [q(2.0,future),q(1.90,future,'Tipsport','https://www.tipsport.cz/kurzy/zapas/123'),
                        q(1.80,future,'Fortuna SK','https://www.ifortuna.sk/stavkovanie/stolny-tenis/tt/zapas')]
        books(b[0]['picks'][0],f['quotes'],b[0]['frozen'],future)
        freeze(b,{0:f},cards,future,True,PUBLIC_WIDE)
        self.assertEqual(b,original)
        from ttbt_display import project
        from ttbt_top5 import betting_day,daily_summary
        board=project(dict(generated=future.isoformat(),daily150=daily_summary(b,cards,future)),betting_day(future))
        self.assertEqual(len(board['items']),1)
        row=board['items'][0]
        self.assertEqual((row['price'],row['book'],row['observed']),(1.70,'Niké SK',later.isoformat()))
        self.assertEqual(row['books'],[dict(book='Niké SK',price=1.70)])

    def test_public_wide_score_groups_and_prior_contracts(self):
        import json,tempfile
        from pathlib import Path
        from ttbt_top5 import NAME,update,RULE,WIDE,PUBLIC_WIDE,PUBLIC_WIDE_SWITCH
        now=PUBLIC_WIDE_SWITCH+timedelta(minutes=10); start=(now+timedelta(hours=1)).isoformat()
        previous=now-timedelta(days=1); prev_start=(previous+timedelta(hours=1)).isoformat()
        def f(odds,book,source):
            return dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=.75,
                         quotes=[dict(provider='Pulse',bookmaker=book,source=source,observed=now.isoformat(),odds=odds)])
        fresh={'sk':f([1.7,2.1],'Niké SK','https://www.nike.sk/tipovanie/zapas/123'),
               'cz':f([1.7,2.1],'Tipsport','https://www.tipsport.cz/kurzy/zapas/321')}
        cards={i:[i,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()] for i in fresh}
        cards['legacy']=['legacy',prev_start,'a','b',3,1,'','final','A','B',(previous+timedelta(hours=2)).isoformat()]
        legacy=dict(frozen=previous.isoformat(),eligible=['legacy'],picks={'legacy':dict(start=prev_start,
            players=['a','b'],ids=['A','B'],issued=previous.isoformat(),side=0,probability=.8,price=1.6,rank=1,
            quote=dict(provider='Pulse',bookmaker='Niké SK',observed=previous.isoformat(),odds=[1.6,2.4]))})
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); folder=root/NAME; folder.mkdir()
            (root/'official.json').write_text(json.dumps(cards))
            (folder/'forecasts.json').write_text(json.dumps(fresh))
            (folder/'history.json').write_text(json.dumps({'cards':{}}))
            (folder/'daily150.json').write_text(json.dumps([legacy]))
            for name in ('old-rule.json','rule-140.json','rule-wide.json'):
                (folder/name).write_text('[]')
            update(root,now)
            read=lambda file:json.loads((folder/file).read_text())
            issued=read('daily150.json')
            self.assertEqual(issued[0],legacy)
            self.assertEqual(list(issued[1]['picks']),['sk'])
            self.assertEqual(issued[1]['rule'],PUBLIC_WIDE['name'])
            self.assertEqual(set(read('rule-wide.json')[0]['picks']),{'sk','cz'})
            score=read('rule-score.json')['rules']
            self.assertEqual(score[RULE['name']]['n'],1)
            self.assertEqual(score[PUBLIC_WIDE['name']]['pending'],1)
            self.assertEqual(score[WIDE['name']]['pending'],2)
            self.assertEqual(set(read('links.json')['rules']),set(score))
            update(root,now+timedelta(minutes=1))
            self.assertEqual(read('daily150.json'),issued)

    def test_final_model_decides_from_the_switch(self):
        import json,tempfile
        from pathlib import Path
        from unittest.mock import patch
        from ttbt_top5 import FINAL,FINAL_LOW,FINAL_SWITCH,NAME,PUBLIC_WIDE,public_rule,update
        self.assertIs(public_rule(FINAL_SWITCH-timedelta(seconds=1)),PUBLIC_WIDE)
        self.assertIs(public_rule(FINAL_SWITCH),FINAL)
        self.assertEqual((FINAL['probability'],FINAL['market'],FINAL['odds']),(.60,.50,1.50))
        self.assertEqual((PUBLIC_WIDE['probability'],FINAL_LOW['probability']),(.72,.72))    # LOCKS keeps 72 %
        now = FINAL_SWITCH+timedelta(minutes=10); start = (now+timedelta(hours=1)).isoformat()
        def f(p,odds):
            return dict(start=start,players=['a','b'],ids=['A','B'],issued=now.isoformat(),match_a=p,
                        quotes=[dict(provider='Pulse',bookmaker='Niké SK',source='https://www.nike.sk/tipovanie/zapas/1',observed=now.isoformat(),odds=odds)])
        fs = {'v3':f(.80,[1.7,2.1]),'v5':f(.60,[1.7,2.1]),'turned':f(.80,[2.1,1.7]),'low':f(.5,[1.42,2.75]),'unrated':f(.9,[1.7,2.1]),'mid':f(.5,[1.42,2.75])}
        chance = {'v3':.5999,'v5':.60,'turned':.20,'low':.76,'mid':.70}
        cards = {i:[i,start,'a','b',None,None,'','scheduled','A','B',now.isoformat()] for i in fs}
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); folder = root/NAME; folder.mkdir()
            (root/'official.json').write_text(json.dumps(cards))
            (folder/'forecasts.json').write_text(json.dumps(fs))
            (folder/'history.json').write_text(json.dumps({'cards':{}}))
            for name in ('daily150.json','old-rule.json','rule-140.json','rule-wide.json'):
                (folder/name).write_text('[]')
            read = lambda n:json.loads((folder/n).read_text())
            with patch('ttbt_elite_v5.predict',side_effect=ValueError):    # no silent return to V3
                update(root,now)
            self.assertEqual((read('daily150.json'),read('rule-140.json')),([],[]))
            self.assertTrue(read('rule-wide.json'))
            with patch('ttbt_elite_v5.predict',return_value=chance):
                update(root,now)
                first = (folder/'daily150.json').read_bytes()
                update(root,now+timedelta(minutes=1))
            self.assertEqual((folder/'daily150.json').read_bytes(),first)
            batch, = read('daily150.json')
            self.assertEqual({i:(p['side'],p['model'],p['rule']) for i,p in batch['picks'].items()},
                             {'v5':(0,'elite-v5-01',FINAL['name']),'turned':(1,'elite-v5-01',FINAL['name'])})
            self.assertEqual(batch['picks']['v5']['probability'],.60)
            low, = read('rule-140.json')
            self.assertEqual((low['rule'],list(low['picks']),low['picks']['low']['model']),(FINAL_LOW['name'],['low'],'elite-v5-01'))
            self.assertEqual({i for b in read('rule-wide.json') for i in b['picks']},{'v3','unrated'})    # V3 goes on privately
            score = read('rule-score.json')['rules']
            self.assertEqual((score[FINAL['name']]['pending'],score[FINAL_LOW['name']]['pending'],score[PUBLIC_WIDE['name']]['pending']),(2,1,0))
            self.assertEqual(read('forecasts.json'),fs)

    def test_books_mean_is_pre_match_and_stable(self):
        from ttbt_top5 import books
        now = datetime(2026,12,22,8,tzinfo=timezone.utc)
        def q(book,price,minutes,provider='Pulse'):
            return dict(provider=provider,bookmaker=book,observed=(now+timedelta(minutes=minutes)).isoformat(),odds=[2.2,price])
        first = q('Niké SK',1.70,-1)
        p = dict(start=(now+timedelta(hours=1)).isoformat(),issued=(now-timedelta(hours=1)).isoformat(),
                 side=1,price=1.70,quote=first)
        books(p,[first],now.isoformat(),now)
        self.assertEqual((p['price'],len(p['books'])),(1.70,1))
        quotes = [first,q('Niké SK',1.40,20),q('Fortuna SK',1.61,20),q('Fortuna SK',1.9,25),q('Tipsport SK',1.05,25)]
        books(p,quotes,now.isoformat(),now)
        self.assertEqual(len(p['books']),1)
        for _ in range(2):
            books(p,quotes,now.isoformat(),now+timedelta(minutes=30))
            self.assertEqual((p['price'],[b['book'] for b in p['books']]),(1.66,['Niké SK','Fortuna SK']))
        # A skipped bookmaker cannot return with a better price.
        books(p,quotes+[q('Tipsport SK',1.9,35)],now.isoformat(),now+timedelta(minutes=40))
        self.assertEqual((p['price'],p['skipped']),(1.66,['Tipsport SK']))
        p.pop('skipped')
        books(p,quotes+[q('Tipsport SK',1.8,30)],now.isoformat(),now+timedelta(hours=1))
        self.assertEqual(len(p['books']),2)


if __name__=='__main__':
    unittest.main()
