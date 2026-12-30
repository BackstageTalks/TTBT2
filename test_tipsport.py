import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError,URLError
import test_nike
from test_pulse_daily import FakeOpen
from ttbt import parse_time
from ttbt_keys import board
from ttbt_ledger import load
from ttbt_rich import NAME,save,quotes
from ttbt_tipsport import BOOK,plain,validate


def event(start,seen,home='Betą Karl',away='Alpha Jan'):
    # Invented event with the provider field schema.
    sel = lambda side,name,odds,i: dict(canonicalOutcome=side,rawName=name,odds=odds,isActive=True,selectionId=str(i))
    winner = dict(canonicalMarket='MATCH_RESULT',rawName='Vítěz zápasu',period='FULL_TIME',isActive=True,marketId='77',
                  selections=[sel('HOME',home.split()[0],1.8,1),sel('AWAY','J.'+away.split()[0],2.1,2)])
    first = dict(winner,canonicalMarket='GAME_WINNER',period='FIRST_SET',marketId='78')
    return dict(eventId='99000007',home=home,away=away,league='TT Elite Series',live=False,sport='table_tennis',
                slug='/kurzy/zapas/stolni-tenis-a-b/99000007',startTime=start,updatedAt=seen,markets=[winner,first])


class Tipsport(unittest.TestCase):
    def setUp(self):
        self.base = test_nike.Nike()
        self.base.setUp()
        self.p = next(iter(self.base.p.values()))
        self.seen = self.base.data['observed_utc']
        self.r = event(self.p['start'],self.seen)

    def test_prices_follow_the_official_order(self):
        self.assertEqual(plain('Zrčál Fiktoš'),'Zrcal Fiktos')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/NAME).mkdir()
            self.p['quotes'] = []
            c = next(iter(self.base.cards.values()))
            names = [' '.join(reversed(x.split())) for x in c[2:4]]
            self.r = event(self.p['start'],self.seen,home=names[1],away=names[0])
            self.r['markets'][0]['selections'][1]['rawName'] = names[0].split()[0]
            save(root/NAME/'forecasts.json',self.base.p)
            save(root/NAME/'score.json',{})
            save(root/'official.json',self.base.cards)
            data = dict(observed_utc=self.seen,body=dict(total=1,events=[self.r]))
            quotes(root,self.base.now,receipt=data,validate=validate,book=BOOK)
            bucket = next(iter(load(root/"coverage.json").values()))
            self.assertEqual(bucket["tipsport"]["paired"], 1)
            q = next(iter(load(root/NAME/'forecasts.json').values()))['quotes']
            self.assertEqual([(x['bookmaker'],x['odds']) for x in q],[(BOOK,[2.1,1.8])])

    def test_rejects(self):
        seen = parse_time(self.seen)
        self.assertTrue(validate(self.r,seen))
        for change in (dict(live=True),dict(slug='/kurzy/zapas/x/1'),dict(league='TT Cup'),dict(markets=self.r['markets'][1:]),
                       dict(markets=self.r['markets']*2)):
            self.assertFalse(validate({**self.r,**change},seen),change)
        self.r['markets'][0]['selections'][0]['rawName'] = 'Nobody'
        self.assertFalse(validate(self.r,seen))
        self.r = event(self.p['start'],self.seen)
        self.r['markets'][0]['selections'][0]['isActive'] = False
        self.assertFalse(validate(self.r,seen))

    def read(self,replies,book='tipsport'):
        body = dict(total=1,events=[self.r if book=='tipsport' else self.base.r])
        net,waits = FakeOpen(*(r or body for r in replies)),[]
        with tempfile.TemporaryDirectory() as tmp:
            manifest,path,used = board(Path(tmp),dict(PULSE_PRO='paid',PULSE_M='nike-key',PULSE_BT='tipsport-key'),book,net,pause=waits.append)
            self.assertEqual((Path(tmp)/'spent').read_text(),f'{book} {used}\n')
            return manifest['status'],path.exists(),used,net.calls,waits

    def test_own_key_of_each_bookmaker(self):
        status,saved,used,calls,waits = self.read([None])
        self.assertEqual((status,saved,used,waits),('complete',True,1,[]))
        self.assertIn('/api/tipsport/table-tennis/leagues/TT%20Elite%20Series/events',calls[0][0])
        self.assertEqual(calls[0][1].get('X-secret'),'tipsport-key')
        self.assertEqual(self.read([None],'nike')[3][0][1].get('X-secret'),'nike-key')
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError,'exactly one'):
            net = FakeOpen()
            board(Path(tmp),dict(PULSE_PRO='paid',PULSE_M='nike-key'),'tipsport',net)    # no borrowing
        self.assertEqual(net.calls,[])

    def test_one_more_try_after_a_minute(self):
        for error in (URLError('down'),HTTPError('https://x',503,'',{},None),HTTPError('https://x',429,'',{},None)):
            self.assertEqual([self.read([error,None],'nike')[i] for i in (0,1,2,4)],['complete',True,2,[61]])
        status,saved,used,_,waits = self.read([HTTPError('https://x',429,'',{},None)]*2,'nike')
        self.assertEqual((status,saved,used,waits),('stopped_http',False,2,[61]))
        for code in (401,403):
            self.assertEqual([self.read([HTTPError('https://x',code,'',{},None)],'nike')[i] for i in (0,2,4)],['stopped_http',1,[]])


if __name__=='__main__':
    unittest.main()
