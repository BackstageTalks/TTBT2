import datetime as dt
import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from test_elite_live import card
from ttbt_apish import history,ODDS_URL,TRIAL_DAY,URL,compact,pairs,run,same,trial_report,winner_price
from ttbt_ledger import load
from ttbt_rich import NAME,save

NOW = dt.datetime(2026,12,22,12,tzinfo=dt.timezone.utc)


class Reply(io.BytesIO):
    headers = {'x-credits-remaining':'900'}


class Opener:
    def __init__(self,days,error=None):
        self.days,self.error,self.calls = days,error,[]
    def open(self,request,timeout):
        self.calls.append((request.full_url,request.headers))
        if self.error:
            raise self.error
        day = request.full_url.split('date=')[1][:10]
        return Reply(json.dumps(dict(events=self.days.get(day,[]))).encode())


def final(i,start,a='Jan Alpha',b='Karel Beta'):
    r = card(i)
    r[1:4],r[4:6],r[7] = [start,a,b],[3,1],'final'
    return r


def event(i,start,home,away,score,points,league='TT Elite Series'):
    side = lambda n:dict(current=score[n],**{f'period{k+1}':p[n] for k,p in enumerate(points)})
    return dict(id=i,start_time=start,status='finished',home_team=dict(name=home),away_team=dict(name=away),home_score=score[0],
                away_score=score[1],tournament=dict(name=league),raw=dict(homeScore=side(0),awayScore=side(1)))

SETS = [[11,5],[9,11],[12,10],[11,7]]
FLIP = [p[::-1] for p in SETS]


class Apish(unittest.TestCase):
    def test_names(self):
        for a,b in (('Zrčál F.','Fiktos Zrcal'),('Karel Beta','Beta Karel'),('Xłoveko K.','Kryxvo Xloveko')):
            self.assertTrue(same(a,b),(a,b))
        for a,b in (('Beta J.','Karel Beta'),('Beta','Karel Beta'),('Karel Beta','Karol Beta'),('Alpha K.','Karel Beta')):
            self.assertFalse(same(a,b),(a,b))

    def test_pairs_need_one_event_with_the_same_result(self):
        r = final(1,'2026-08-01T10:00:00+00:00')
        rows = lambda *e:[compact(x) for x in e]
        good = event(1,'2026-08-01T10:20:00Z','Beta K.','Alpha J.',[1,3],FLIP)
        self.assertEqual(pairs(rows(good),{r[0]:r}),{r[0]:SETS})
        for bad in (event(1,'2026-08-01T13:00:00Z','Beta K.','Alpha J.',[1,3],FLIP),
                    event(1,'2026-08-01T10:20:00Z','Beta K.','Alpha J.',[3,1],SETS),
                    event(1,'2026-08-01T10:20:00Z','Beta K.','Alpha J.',[3,1],FLIP),
                    event(1,'2026-08-01T10:20:00Z','Beta K.','Alpha J.',[1,3],FLIP,'TT Cup'),
                    event(1,'2026-08-01T10:20:00Z','Beta K.','Alpha J.',[1,3],FLIP[:3])):
            self.assertEqual(pairs(rows(bad),{r[0]:r}),{})
        self.assertEqual(pairs(rows(good,dict(good,id=2)),{r[0]:r}),{})
        again = final(2,'2026-08-01T10:50:00+00:00')
        self.assertEqual(pairs(rows(good),{r[0]:r,again[0]:again}),{})
        again[1] = '2026-08-01T12:00:00+00:00'
        self.assertEqual(pairs(rows(good),{again[0]:again,r[0]:r}),{r[0]:SETS})

    def state(self,tmp):
        root = Path(tmp)
        (root/NAME).mkdir()
        cards = {r[0]:r for r in (final(1,'2026-11-20T10:00:00+00:00'),final(2,'2026-08-01T10:00:00+00:00'),final(3,'2026-08-02T10:00:00+00:00'))}
        save(root/NAME/'history.json',dict(cards=cards,scores={card(1)[0]:SETS}))
        for name in ('official','points','margins'):
            save(root/(name+'.json'),{})
        return root

    def test_proof_then_backfill_newest_first(self):
        ok = lambda day:[event(1,day+'T10:00:00Z','Jan Alpha','Karel Beta',[3,1],SETS)]
        with tempfile.TemporaryDirectory() as tmp:
            root = self.state(tmp)
            net = Opener({d:ok(d) for d in ('2026-11-20','2026-08-01','2026-08-02')})
            self.assertEqual(run(root,'k',0,NOW,net),'ok')
            self.assertTrue(load(root/'apish/state.json')['proof']['passed'])
            self.assertEqual(run(root,'k',1,NOW,net),'ok')
            self.assertEqual(run(root,'k',9,NOW,net),'ok')
            self.assertEqual(run(root,'k',9,NOW,net),'ok')
            self.assertEqual([c[0].split('date=')[1][:10] for c in net.calls],['2026-11-20','2026-08-02','2026-08-01'])
            self.assertTrue(net.calls[0][0].startswith(URL) and 'top=20' in net.calls[0][0])
            self.assertEqual(load(root/'apish/points.json'),{card(2)[0]:SETS,card(3)[0]:SETS})
            self.assertEqual(load(root/'apish/state.json')['used'],{'2026-12':3})

    def test_the_proof_day_is_paid_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.state(tmp)
            archive = load(root/NAME/'history.json')
            extra = final(4,'2026-11-20T15:00:00+00:00','Adam Gama','Petr Delta')
            archive['cards'][extra[0]] = extra
            save(root/NAME/'history.json',archive)
            net = Opener({'2026-11-20':[event(1,'2026-11-20T10:00:00Z','Jan Alpha','Karel Beta',[3,1],SETS),
                                        event(4,'2026-11-20T15:00:00Z','Adam Gama','Petr Delta',[3,1],SETS)]})
            self.assertEqual((run(root,'k',1,NOW,net),len(net.calls)),('ok',1))
            self.assertEqual(load(root/'apish/points.json'),{extra[0]:SETS})

    def test_incomplete_days_are_read_again_within_limits(self):
        def tournament(day,n):
            return [event(i,f'{day}T{10+i}:00:00Z','Jan Alpha','Karel Beta',[3,1],SETS) for i in range(n)]
        with tempfile.TemporaryDirectory() as tmp:
            root = self.state(tmp)
            archive = load(root/NAME/'history.json')
            archive['cards'] = {k:r for k,r in archive['cards'].items() if r[1]>='2026-11'}
            days = ['2026-08-01','2026-08-02','2026-08-03']
            for n,day in enumerate(days):
                for i in range(5):
                    r = final(10+n*10+i,f'{day}T{10+i}:00:00+00:00')
                    archive['cards'][r[0]] = r
            save(root/NAME/'history.json',archive)
            net = Opener({'2026-11-20':tournament('2026-11-20',1),days[0]:tournament(days[0],5),days[1]:tournament(days[1],2)})
            status = lambda:{d:(v['status'],v['tries']) for d,v in load(root/'apish/state.json')['days'].items()}
            self.assertEqual(run(root,'k',9,NOW,net),'ok')
            self.assertEqual(status(),{days[0]:('complete',1),days[1]:('partial',1),days[2]:('empty',1)})
            kept = load(root/'apish/points.json')
            self.assertEqual(len(kept),7)
            # The source has filled up meanwhile; stored points stay as they were.
            net.days[days[1]] = tournament(days[1],5)
            net.days[days[1]][0]['raw']['homeScore']['period1'] = 13
            run(root,'k',9,NOW,net)
            self.assertIn('fresh=1',net.calls[-1][0])
            self.assertEqual(status()[days[1]],('complete',2))
            now = load(root/'apish/points.json')
            self.assertEqual((len(now),{k:now[k] for k in kept}),(10,kept))
            run(root,'k',9,NOW,net)
            calls = len(net.calls)
            run(root,'k',9,NOW,net)
            self.assertEqual((status()[days[2]],len(net.calls)),(('empty',3),calls))
            self.assertEqual(calls,7)    # proof 1, three days, two and one repeated
            self.assertEqual(load(root/'apish/state.json')['used'],{'2026-12':7})

    def test_three_empty_days_stop_the_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.state(tmp)
            archive = load(root/NAME/'history.json')
            for i in range(4,9):
                r = final(i,f'2026-08-0{i}T10:00:00+00:00')
                archive['cards'][r[0]] = r
            save(root/NAME/'history.json',archive)
            net = Opener({'2026-11-20':[event(1,'2026-11-20T10:00:00Z','Jan Alpha','Karel Beta',[3,1],SETS)]})
            self.assertEqual((run(root,'k',9,NOW,net),len(net.calls)),('three incomplete days in a row',4))

    def test_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.state(tmp)
            wrong = [event(1,'2026-11-20T10:00:00Z','Jan Alpha','Karel Beta',[3,1],[[11,6],*SETS[1:]])]
            net = Opener({'2026-11-20':wrong})
            self.assertEqual(run(root,'k',9,NOW,net),'source not proven')
            self.assertEqual((len(net.calls),load(root/'apish/points.json')),(1,{}))
            # A later try of the proof reads the stored day and pays nothing.
            self.assertEqual((run(root,'k',9,NOW,net),len(net.calls)),('source not proven',1))
            (root/'apish/days/2026-11-20.json.gz').unlink()
            net = Opener({},HTTPError('u',402,'',{},None))
            self.assertEqual((run(root,'k',9,NOW,net),len(net.calls)),('HTTP 402',1))
            save(root/'apish/state.json',dict(used={'2026-12':1000},proof=dict(passed=True),days={}))
            net = Opener({})
            self.assertEqual((run(root,'k',9,NOW,net),net.calls),('monthly limit',[]))


def market(home=1.5,away=2.5,winner='1',**change):
    side = lambda n,d,f:dict(name=n,decimal=d,initial_fractional=f,winning=n==winner)
    return dict(dict(name='Full time',period='Full-time',is_live=False,line=None,
                     choices=[side('1',home,'3/5'),side('2',away,'11/8')]),**change)


class OddsOpener(Opener):
    def __init__(self,days,answer):
        super().__init__(days)
        self.answer = answer
    def open(self,request,timeout):
        if not request.full_url.startswith(ODDS_URL):
            return super().open(request,timeout)
        self.calls.append((request.full_url,request.headers))
        body = self.answer(request.full_url.split('event_id=')[1])
        if body is None:
            raise HTTPError('u',404,'',{},None)
        return Reply(json.dumps(body).encode())


class Odds(unittest.TestCase):
    RECENT = '2026-12-20'

    def test_price_follows_the_official_player_order(self):
        p = winner_price(dict(markets=[market()]),False)
        self.assertEqual((p['last'],p['first'],p['won']),([1.5,2.5],[1.6,2.375],[True,False]))
        p = winner_price(dict(markets=[market()]),True)
        self.assertEqual((p['last'],p['won']),([2.5,1.5],[False,True]))

    def test_only_one_clear_match_price_before_the_start(self):
        good = market()
        self.assertIsNotNone(winner_price(dict(markets=[good,market(period='1st set'),market(is_live=True),market(line='3.5')]),False))
        for bad in ([],[good,good],[market(is_live=None)],[market(home=1.01,away=1.02)],[market(home=None)],
                    [dict(good,choices=good['choices']+[dict(name='X',decimal=9)])]):
            self.assertIsNone(winner_price(dict(markets=bad),False))
        self.assertIsNone(winner_price(None,False))

    def test_report(self):
        row = dict(day='a',won_a=True,pulse=[1.5,2.5],price=winner_price(dict(markets=[market()]),False))
        other = dict(row,day='b',pulse=None)
        r = trial_report([row,other])
        self.assertTrue(r['passed'])
        self.assertEqual(r['gap_from_pulse']['last'],dict(n=1,mean=0))
        for rows in ([],[row],[row,dict(other,won_a=False)],[row,dict(other,price=None)],[row]*8+[dict(other,price=None)]):
            self.assertFalse(trial_report(rows)['passed'])

    def start(self,tmp):
        """Six finals a day. The recent ones carry an own Pulse price."""
        root = Path(tmp)
        (root/NAME).mkdir()
        cards,days,forecasts,n = {},{},{},0
        for day in ('2026-11-20',TRIAL_DAY,self.RECENT):
            for i in range(6):
                n += 1
                r = final(n,f'{day}T{10+i}:00:00+00:00')
                cards[r[0]] = r
                days.setdefault(day,[]).append(event(n,f'{day}T{10+i}:00:00Z','Jan Alpha','Karel Beta',[3,1],SETS))
                if day==self.RECENT:
                    forecasts[r[0]] = dict(ids=r[8:10],quotes=[dict(provider='Pulse',bookmaker='Niké SK',
                        observed=f'{day}T09:00:00+00:00',odds=[1.52,2.45])])
        save(root/NAME/'history.json',dict(cards=cards,scores={u:SETS for u,r in cards.items() if r[1]<'2026-11-21' and r[1]>='2026-11-20'}))
        save(root/NAME/'forecasts.json',forecasts)
        for name in ('official','points','margins'):
            save(root/(name+'.json'),{})
        return root,days

    def test_trial_costs_ten_credits_once_and_fills_no_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root,days = self.start(tmp)
            net = OddsOpener(days,lambda i:dict(markets=[market()]))
            self.assertEqual(run(root,'k',50,NOW,net,trial=True),'ok')
            self.assertEqual((len(net.calls),load(root/'apish/state.json')['used']),(10,{'2026-12':10}))
            saved = load(root/'apish/odds-trial.json')
            self.assertEqual(saved['report']['priced_by_day'],{TRIAL_DAY:3,self.RECENT:4})
            self.assertTrue(saved['report']['passed'])
            self.assertEqual(saved['report']['gap_from_pulse']['last']['n'],4)
            self.assertEqual(load(root/'apish/points.json'),{})
            self.assertEqual((run(root,'k',50,NOW,net,trial=True),len(net.calls)),('ok',10))

    def test_missing_odds_are_an_answer_and_other_errors_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root,days = self.start(tmp)
            net = OddsOpener(days,lambda i:None)
            self.assertEqual(run(root,'k',0,NOW,net,trial=True),'ok')
            r = load(root/'apish/odds-trial.json')['report']
            self.assertEqual((r['asked'],r['priced'],r['passed']),(7,0,False))
        with tempfile.TemporaryDirectory() as tmp:
            root,days = self.start(tmp)
            def refuse(i):
                raise HTTPError('u',402,'',{},None)
            net = OddsOpener(days,refuse)
            self.assertEqual((run(root,'k',0,NOW,net,trial=True),len(net.calls)),('HTTP 402',3))
            self.assertFalse((root/'apish/odds-trial.json').exists())


    def test_history(self):
        ok = lambda day:[dict(event(1,day+'T10:00:00Z','Jan Alpha','Karel Beta',[3,1],SETS),home_team=dict(id=7,name='Jan Alpha'))]
        day = lambda n:dt.date(2026,6,n)
        with tempfile.TemporaryDirectory() as tmp:
            root = Apish.state(self,tmp)
            net = Opener({str(day(n)):ok(str(day(n))) for n in range(8,16)})
            self.assertEqual((history(root,'k',day(14),day(15),NOW,net),net.calls),('source not proven',[]))
            save(root/'apish/state.json',dict(used={},proof=dict(passed=True),days={}))
            self.assertEqual(history(root,'k',day(14),day(15),NOW,net),'ok')
            self.assertEqual(history(root,'k',day(14),day(15),NOW,net),'ok')
            self.assertEqual(len(net.calls),2)    # stored days are free
            row = json.loads(gzip.decompress((root/'apish/days/2026-06-15.json.gz').read_bytes()))[0]
            self.assertEqual(row[7:],[SETS,[7,None]])
            self.assertEqual(history(root,'k',day(1),day(13),NOW,net),'three days in a row without TT Elite')
            state = load(root/'apish/state.json')
            self.assertEqual((state['used'],state['left']),({'2026-12':12},900))
            gap = Opener({f'2026-05-{n:02}':ok(f'2026-05-{n:02}') for n in range(1,8)})
            self.assertEqual(history(root,'k',dt.date(2026,5,1),dt.date(2026,5,10),NOW,gap),'three days in a row without TT Elite')
            self.assertEqual(len(gap.calls),5)    # a usable day later in the batch does not hide the gap
            save(root/'apish/state.json',state)
            net2 = Opener({f'2026-04-{n:02}':ok(f'2026-04-{n:02}') for n in (1,2,3,4,5,7,9)})
            for n in (9,7):
                history(root,'k',dt.date(2026,4,n),dt.date(2026,4,n),NOW,net2)
            self.assertEqual(history(root,'k',dt.date(2026,4,1),dt.date(2026,4,10),NOW,net2),'ok')
            self.assertEqual(len(net2.calls),10)    # stored days between empty ones break the gap
            save(root/'apish/state.json',state)
            with self.assertRaises(ValueError):
                history(root,'k',day(1),NOW.date(),NOW,net)
            save(root/'apish/state.json',dict(state,used={'2026-12':999}))
            self.assertEqual(history(root,'k',day(1),day(3),NOW,net),'monthly limit')
            self.assertEqual(len(net.calls),13)
            save(root/'apish/state.json',dict(state,used={}))
            bad = Opener({},HTTPError('u',402,'',{},None))
            self.assertEqual((history(root,'k',dt.date(2026,1,1),dt.date(2026,1,20),NOW,bad),len(bad.calls)),('HTTP 402',5))


if __name__=='__main__':
    unittest.main()
