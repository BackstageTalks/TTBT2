import unittest
from copy import deepcopy
from datetime import date
from ttbt_display import project


class Display(unittest.TestCase):
    def test_only_current_public_fields(self):
        item = dict(start='2026-12-23T04:15:00+00:00',players=['a','b'],rank=1,score=[3,1],
                    side=1,probability=.65,price=1.8,status='lost',ids=['xx','yy'],
                    quote=dict(observed='2026-12-22T22:00:00+00:00',bookmaker='Niké SK'))
        data = dict(generated=item['start'],daily150={'5':{'items':[item]}})
        self.assertFalse(project(data,date(2026,12,23))['items'])
        row = project(data,date(2026,12,22))['items'][0]
        self.assertNotIn('ids',row)
        self.assertNotIn('quote',row)
        self.assertEqual(row['score'],[3,1])

    def test_past_days_and_exclusion(self):
        item = dict(start='2026-12-22T12:15:00+00:00',players=['a','b'],rank=1,score=None,
                    side=1,probability=.65,price=1.8,status='excluded',ids=['xx','yy'],
                    quote=dict(observed='2026-12-22T10:00:00+00:00',bookmaker='Niké SK'))
        data=dict(generated=item['start'],daily150={'5':{'items':[item]},'3':{'items':[item]}})
        history=project(data,date(2026,12,23))['history']
        self.assertEqual(len(history['2026-12-22']),1)
        self.assertTrue(history['2026-12-22'][0]['excluded'])
        self.assertFalse(project(data,date(2027,12,23))['history'])

    def test_added_and_books(self):
        item = dict(start='2026-12-22T12:15:00+00:00',players=['a','b'],rank=6,score=None,
                    side=1,probability=.65,price=1.66,status='pending',ids=['xx','yy'],added=True,
                    books=[dict(book='Niké SK',price=1.7,observed='x'),dict(book='Fortuna SK',price=1.61,observed='x')],
                    quote=dict(observed='2026-12-22T10:00:00+00:00',bookmaker='Niké SK'))
        row=project(dict(generated=item['start'],daily150={'5':{'items':[]},'all':{'items':[item]}}),date(2026,12,22))['items'][0]
        self.assertTrue(row['added'])
        self.assertEqual(row['books'],[dict(book='Niké SK',price=1.7),dict(book='Fortuna SK',price=1.61)])

    def test_winners(self):
        item = dict(start='2026-12-23T04:15:00+00:00',players=['a','b'],rank=1,score=[3,1],side=0,probability=.8,
                    status='won',ids=['xx','yy'],issued='x',frozen='2026-12-22T09:00:00+00:00',books=[])
        data = dict(generated=item['start'],daily150={'5':{'items':[]}},winners=dict(items=[item]))
        self.assertEqual(project(data,date(2026,12,23))['winners'],{'2026-12-22':[dict(
            start=item['start'],players=['a','b'],rank=1,score=[3,1],side=0,probability=.8,books=[],observed=item['frozen'])]})
        proof = dict(book='Niké SK',price=1.4,observed='2026-12-22T08:59:00+00:00')
        kept = dict(data,winners=dict(items=[dict(item,books=[dict(book=proof['book'],price=proof['price'])],receipt=dict(proof,source='x'))]))
        self.assertEqual(project(kept,date(2026,12,23))['winners']['2026-12-22'][0]['yield_quote'],proof)
        # TOP took the match later, maybe on the other side: the issued row and its loss stay.
        pick = dict(item,side=1-item['side'],price=1.6,quote=dict(observed=item['start'],bookmaker='Niké SK'))
        both = dict(data,daily150={'5':{'items':[pick]}})
        self.assertEqual(project(both,date(2026,12,23))['winners'],project(data,date(2026,12,23))['winners'])
        del data['winners']
        self.assertEqual(project(data,date(2026,12,23))['winners'],{})

    def test_invalid_optional_receipt_does_not_prevent_board_projection(self):
        item = dict(start='2026-12-23T15:00:00Z',players=['a','b'],rank=1,score=None,
                    side=0,probability=.8,status='pending',frozen='2026-12-23T09:00:00Z',
                    books=[dict(book='Niké SK',price=1.4)])
        stamp='2026-12-23T12:00:00Z'
        receipt=dict(book='Niké SK',price=1.4,observed=stamp)
        for q in (dict(receipt,observed='2026-12-23T12:00:01Z'),
                  dict(receipt,observed=item['start']),dict(receipt,observed='2026-12-23T08:49:59Z'),
                  dict(receipt,price=1.5),dict(receipt,book='Tipsport'),{},None,{'book':'Niké SK'}):
            stored=dict(item,receipt=q)
            data=dict(generated=stamp,daily150={'5':{'items':[]}},winners=dict(items=[stored]))
            before=deepcopy(data)
            row=project(data,date(2026,12,23))['winners']['2026-12-23'][0]
            self.assertNotIn('yield_quote',row,q)
            self.assertEqual(row['books'],item['books'])
            self.assertEqual(data,before)
        data=dict(generated=stamp,daily150={'5':{'items':[]}},winners=dict(items=[dict(item,receipt=receipt)]))
        self.assertEqual(project(data,date(2026,12,23))['winners']['2026-12-23'][0]['yield_quote'],receipt)

    def test_settlement_scope(self):
        from datetime import timedelta
        from ttbt_settle_display import pending,parse_time
        from test_elite_live import card
        r = card(1)
        p = dict(start=r[1],ids=r[8:10])
        args = ([dict(picks={r[0]:p})],{r[0]:r})
        start = parse_time(r[1])
        self.assertFalse(pending(*args,start))
        self.assertTrue(pending(*args,start+timedelta(minutes=20)))
        self.assertFalse(pending(*args,start+timedelta(days=4)))
        r[7]='final'
        self.assertFalse(pending(*args,start+timedelta(minutes=20)))

    def test_upcoming_refresh_scope(self):
        from datetime import timedelta
        from ttbt_settle_display import upcoming,parse_time
        from test_elite_live import card
        r = card(1)
        start = parse_time(r[1])
        f = lambda prob: {r[0]:dict(start=r[1],ids=r[8:10],match_a=prob)}
        self.assertTrue(upcoming(f(.35),{r[0]:r},start-timedelta(hours=5)))
        self.assertFalse(upcoming(f(.55),{r[0]:r},start-timedelta(hours=5)))
        self.assertFalse(upcoming(f(.65),{r[0]:r},start-timedelta(hours=7)))
        self.assertFalse(upcoming(f(.65),{r[0]:r},start))
