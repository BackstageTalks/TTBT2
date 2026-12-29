import unittest
from datetime import datetime,timedelta,timezone
from ttbt_winners import DAILY,books,report
import ttbt_winners as winners

NOW = datetime(2026,12,23,9,tzinfo=timezone.utc)


def freeze(prior,forecasts,cards,now,apart=lambda rows:set()):
    return winners.freeze(prior,forecasts,cards,now,lambda rows:{i:p['match_a'] for i,p in rows.items()},apart)


def data(probabilities,start=NOW+timedelta(hours=2)):
    forecasts,cards = {},{}
    for n,x in enumerate(probabilities):
        i,at,ids = f'm{n}',(start+timedelta(minutes=5*n)).isoformat(),[f'a{n}',f'b{n}']
        forecasts[i] = dict(start=at,ids=ids,players=['A','B'],match_a=x,issued=(NOW-timedelta(hours=3)).isoformat(),quotes=[])
        cards[i] = [i,at,'A','B',None,None,None,'scheduled',*ids,NOW.isoformat(),'']
    return forecasts,cards


class Winners(unittest.TestCase):
    def test_surest_first_and_daily_limit(self):
        f,c = data([.73,.10,.719,.80]+[.75]*12)
        picks = freeze({},f,c,NOW)
        self.assertEqual(len(picks),DAILY)
        self.assertEqual(list(picks)[:2],['m1','m3'])
        self.assertEqual((picks['m1']['side'],picks['m1']['rank']),(1,1))
        self.assertAlmostEqual(picks['m1']['probability'],.90)
        self.assertNotIn('m2',picks)
        self.assertEqual(len(freeze(picks,f,c,NOW+timedelta(minutes=30))),DAILY)

    def test_later_run_only_fills(self):
        f,c = data([.8,.9])
        picks = freeze({},{'m0':f['m0']},c,NOW)
        first = dict(picks['m0'])
        picks = freeze(picks,f,c,NOW+timedelta(minutes=30))
        self.assertEqual(picks['m0'],first)
        self.assertEqual(picks['m1']['rank'],2)

    def test_not_started_unlinked_or_of_another_day(self):
        f,c = data([.8])
        self.assertFalse(freeze({},f,c,NOW,lambda rows:set(rows)))
        self.assertFalse(freeze({},f,c,NOW+timedelta(hours=2)))
        self.assertFalse(freeze({},*data([.8],NOW+timedelta(hours=21)),NOW))    # 07:00 of the next betting day
        self.assertFalse(freeze({},*data([.8],NOW+timedelta(hours=19)),NOW))    # 05:00 is today, but too late for prices
        self.assertTrue(freeze({},*data([.8],NOW+timedelta(hours=11,minutes=30)),NOW))     # 21:30
        self.assertFalse(freeze({},*data([.8],NOW+timedelta(hours=11,minutes=35)),NOW))

    def test_two_predictions_a_player_across_runs(self):
        f,c = data([.95,.94,.93,.80])
        for i in ('m0','m1','m2'):
            f[i]['ids'][1] = c[i][9] = 'weak'
        self.assertEqual(list(freeze({},f,c,NOW)),['m0','m1','m3'])
        first = freeze({},{'m0':f['m0'],'m1':f['m1']},c,NOW)
        self.assertEqual(list(freeze(first,f,c,NOW+timedelta(minutes=30))),['m0','m1','m3'])

    def test_first_price_before_kickoff(self):
        f,c = data([.2])
        p = freeze({},f,c,NOW)['m0']
        q = lambda hours,odds,book='Niké SK':dict(provider='Pulse',bookmaker=book,odds=[3,odds],observed=(NOW+timedelta(hours=hours)).isoformat())
        books(p,[q(1,1.2),q(.5,1.3),q(3,1.4,'Tipsport')],NOW+timedelta(hours=4))
        self.assertEqual(p['books'],[dict(book='Niké SK',price=1.3)])

    def test_receipt_is_the_fresh_slovak_price_at_the_freeze_or_the_first_before_kickoff(self):
        f,c = data([.2])
        q = lambda minutes,odds=1.3,book='Niké SK',**kw:dict(dict(provider='Pulse',bookmaker=book,odds=[3,odds],
                                                                 observed=(NOW+timedelta(minutes=minutes)).isoformat()),**kw)
        def kept(*quotes,after=60):
            p = freeze({},f,c,NOW)['m0']
            p['issued'] = (NOW-timedelta(hours=1)).isoformat()
            books(p,quotes,NOW+timedelta(minutes=after))
            for _ in range(2):    # once kept, later prices change nothing
                winners.receipt(p,quotes,NOW+timedelta(minutes=after))
                quotes = [*quotes,q(-10,9.9,'Fortuna SK')]
            return p.get('receipt')
        good = dict(book='Niké SK',price=1.3,observed=(NOW-timedelta(minutes=2)).isoformat())
        self.assertEqual(kept(q(-2)),good)
        self.assertEqual(kept(q(0,1.5),q(-2),q(-1,1.4,'Fortuna SK')),good)
        self.assertEqual(kept(q(-10),after=0)['price'],1.3)
        self.assertEqual(kept(q(5,1.4),q(1),q(-2,book='Tipsport')),dict(book='Niké SK',price=1.3,observed=(NOW+timedelta(minutes=1)).isoformat()))
        start = f['m0']['start']
        for late in (dict(q(1),observed=start),q(-11),q(-2,book='Tipsport'),q(-61),q(-2,provider='other')):
            self.assertIsNone(kept(late),late)
        self.assertIsNone(kept(q(-30,1.6),q(-2)))    # the saved first price is older and different

    def test_v5_decides_not_the_forecast(self):
        f,c = data([.9,.55,.8])
        rate = lambda rows:{'m0':.6,'m1':.1}    # m2 cannot be rated
        self.assertEqual({i:(p['side'],round(p['probability'],2),p['model']) for i,p in
                          winners.freeze({},f,c,NOW,rate).items()},{'m1':(1,.9,'elite-v5-01')})
        self.assertEqual(f['m1']['match_a'],.55)

    def test_picks_below_the_top_floor_come_on_top_of_the_limit(self):
        f,c = data([.9]*12)
        low = {i:dict(f[i],side=0,probability=.74,price=1.45) for i in ('m0','m8','m9')}
        picks = winners.add_low(freeze({},f,c,NOW),low,{'m9':{}},c,NOW)
        self.assertEqual((len(picks),picks['m8']['rank'],picks['m8']['low']),(DAILY+1,DAILY+1,True))
        self.assertNotIn('price',picks['m8'])
        early = winners.add_low({},low,{},c,NOW)    # they do not use up the ten
        self.assertEqual(len(freeze(early,f,c,NOW)),DAILY+2)
        self.assertEqual([p['rank'] for p in early.values()],list(range(1,DAILY+3)))
        self.assertFalse(winners.add_low({},low,{},c,NOW+timedelta(hours=4)))

    def test_low_pick_keeps_the_model_that_chose_it(self):
        f,c = data([.74,.75])
        low = {'m0':dict(f['m0'],side=0,probability=.74,price=1.45,model='elite-v5-01'),'m1':dict(f['m1'],side=0,probability=.75,price=1.45)}
        picks = winners.add_low({},low,{},c,NOW)
        self.assertEqual([picks[i]['model'] for i in ('m0','m1')],['elite-v5-01','elite-v3-01'])

    def test_low_pick_needs_the_current_fixture(self):
        f,c = data([.9])
        low = {'m0':dict(f['m0'],side=0,probability=.74)}
        start = f['m0']['start']
        self.assertTrue(winners.add_low({},low,{},c,NOW))
        self.assertFalse(winners.add_low({},low,{},c,datetime.fromisoformat(start)-timedelta(minutes=4)))
        self.assertFalse(winners.add_low({},low,{},{},NOW))
        for at,value in ((1,(NOW+timedelta(days=1)).isoformat()),(7,'final'),(7,'cancelled'),(8,'other')):
            changed = {'m0':[*c['m0'][:at],value,*c['m0'][at+1:]]}
            self.assertFalse(winners.add_low({},low,{},changed,NOW),(at,value))

    def test_top_picks_are_left_out(self):
        f,c = data([.9,.8])
        rate = lambda rows:{i:p['match_a'] for i,p in rows.items()}
        self.assertEqual(list(winners.freeze({},f,c,NOW,rate,top={'m0'})),['m1'])

    def test_report(self):
        f,c = data([.8,.2,.9])
        picks = freeze({},f,c,NOW)
        late = NOW+timedelta(hours=5)
        for i,score in (('m0',(3,1)),('m1',(3,0))):
            c[i][4:6],c[i][7],c[i][10] = score,'final',late.isoformat()
        r = report(picks,c,late)
        self.assertEqual((r['n'],r['wins'],r['pending'],r['hit']),(2,1,1,.5))


if __name__=='__main__':
    unittest.main()
