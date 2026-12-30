"""Synthetic, offline execution of the reserved Fortuna collection and issuance paths."""
import os
import runpy
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

import ttbt_fortuna
import ttbt_ledger
import ttbt_pulse_daily
from test_pulse_daily import FakeOpen
from test_pulsescore import fixture
from ttbt_budget import record, RUN, allowed
from ttbt_issue_guard import prepare, issue, MARKER
from ttbt_rich import NAME, save
from ttbt_ledger import load
from ttbt_top5 import RESTORED, V5_SHADOW
from ttbt_settle_display import SOURCE


class WorkflowSlot(unittest.TestCase):
    def test_explicit_slot_and_private_archive_are_isolated(self):
        workflows=Path(__file__).parent/'.github'/'workflows'
        for name in ('daily','hourly'):
            data=(workflows/(name+'.yml')).read_text()
            self.assertIn('options: [auto, nike, tipsport, fortuna]' if name == 'daily' else 'options: [auto, nike, tipsport, fortuna, setka, setka-results, setka-ua, setka-ua-results, setka-md, setka-md-results]',data)
            self.assertIn('default: auto',data)
            self.assertLess(data.index('python3 ttbt_issue_guard.py'),data.index('python3 ttbt_offer_totals.py state'))
            self.assertIn('python3 ttbt_offer_totals.py state || echo',data)
            for marker in ('fortuna-partial-board','fortuna-archive-degraded','fortuna-ambiguous-link'):
                line=next(l for l in data.splitlines() if marker in l)
                self.assertIn('>&3',line)
        daily=(workflows/'daily.yml').read_text()
        self.assertIn('test "$BOOK" != fortuna || python3 ttbt_fortuna.py || touch board-failed',daily)


class FortunaSlots(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        here = Path.cwd()
        os.chdir(tmp)
        stack.callback(os.chdir, here)
        self.stack = stack
        self.now = datetime(2026,12,29,15,10,tzinfo=timezone.utc)
        self.local_day = self.now.astimezone(ttbt_pulse_daily.TZ).date().isoformat()
        self.root, self.temp = Path('state'), Path('capture')
        self.elite = self.root/'elite'
        self.folder = self.elite/NAME
        self.folder.mkdir(parents=True)
        (self.root/'claims').mkdir()
        self.temp.mkdir()
        self.env = dict(BOOK='fortuna',PULSE_B='synthetic-key',GITHUB_RUN_ID='999')
        stack.enter_context(patch.dict(os.environ,self.env,clear=True))
        stack.enter_context(patch.object(ttbt_pulse_daily,'timestamp',return_value=self.now))
        stack.enter_context(patch.object(ttbt_fortuna,'timestamp',return_value=self.now))
        stack.enter_context(patch('ttbt_elite_v5.predict',side_effect=lambda r,p,n:{i:.81 for i in p}))
        stack.enter_context(patch('ttbt_winners.unlinked',return_value=set()))
        # Old market archive can run independently with synthetic history.
        for path, data in ((self.root/'history.json',{}),(self.elite/'history.json',{}),
                           (self.folder/'history.json',{'cards':{}}),(self.folder/'score.json',{})):
            save(path,data)
        reports = tmp/'reports'
        reports.mkdir()
        ttbt_ledger.write_once(reports/'czech-top.json',{'train_2024':{str(k):{'points':73,'sets':4,'over_3_5':.5} for k in range(5,9)}})
        stack.enter_context(patch.object(ttbt_ledger,'REPORTS',reports))
        self.cards, self.forecasts = {}, {}

    def add(self,i,prob=.80,odds=(1.61,2.7),ahead=30,reverse=False,**updates):
        uid=f'official-elite:23:{i}'
        start=(self.now+timedelta(minutes=ahead)).isoformat()
        players=[f'Aa Test{i}',f'Bb Dummy{i}']
        names=[f'Test{i} A.',f'Dummy{i} B.']
        ids=[f'official-elite:player-{i}-a',f'official-elite:player-{i}-b']
        self.cards[uid]=[uid,start,*players,None,None,'TT Elite Series','scheduled',*ids,self.now.isoformat(),SOURCE+'23']
        self.forecasts[uid]=dict(start=start,players=players,ids=ids,match_a=prob,
                                 issued=(self.now-timedelta(minutes=1)).isoformat(),quotes=[])
        g=fixture()
        if reverse:
            names,odds=names[::-1],odds[::-1]
        g.update(eventId=f'ufo:mtch:test-{i}',betradarId=str(100+i),league='TT Elite Series',
                 home=names[0],away=names[1],startTime=start,updatedAt=self.now.isoformat(),**updates)
        away,home=g['markets'][0]['selections']
        home.update(rawName=names[0],odds=odds[0])
        away.update(rawName=names[1],odds=odds[1])
        return uid,g

    def write(self):
        self.cards['official-elite:23:100']=['official-elite:23:100',
            '2026-12-24T10:00:00+00:00','Aa Sample','Bb Example',3,1,'TT Elite Series','final',
            'official-elite:previous-a','official-elite:previous-b','2026-12-24T11:00:00+00:00',SOURCE+'23']
        save(self.elite/'official.json',self.cards)
        save(self.folder/'forecasts.json',self.forecasts)

    def claim(self,slot):
        os.environ['SLOT']=slot
        self.claim_path=self.root/'claims'/slot
        self.claim_path.write_text(self.env['GITHUB_RUN_ID'])
        self.assertTrue(allowed(self.root/'claims',slot,'fortuna'))
        self.assertEqual(RUN,2)

    def fake_board(self,*replies):
        opener=FakeOpen(*replies)
        waits=[]
        real_capture=ttbt_pulse_daily.capture
        def capture(folder,env,**kw):
            kw.update(opener=opener,now=lambda:self.now,pause=lambda _:None)
            return real_capture(folder,env,**kw)
        self.stack.enter_context(patch('ttbt_keys.capture',side_effect=capture))
        # Registered default pause is time.sleep; patch board wrappers to preserve the same path but no delay.
        from ttbt_keys import board
        def fast_board(*args,**kw):
            kw['pause']=waits.append
            return board(*args,**kw)
        self.stack.enter_context(patch('ttbt_fortuna.board',side_effect=fast_board))
        self.stack.enter_context(patch('ttbt_keys.board',side_effect=fast_board))
        return opener,waits

    def hourly(self,refresh=True):
        self.claim(self.local_day+'-h1610')
        if refresh:
            # The rows are past the reuse window, this run confirms them.
            path,cards=self.elite/'official.json',load(self.elite/'official.json')
            def seen(at):
                save(path,{i:[*c[:10],at.isoformat(),c[11]] if c[7]=='scheduled' else c for i,c in cards.items()})
            seen(self.now-timedelta(minutes=90))
            self.stack.enter_context(patch('ttbt_settle_display.collect',side_effect=lambda *_:seen(self.now)))
        with self.assertRaises(SystemExit) as result:
            runpy.run_module('ttbt_hourly',run_name='__main__')
        self.assertEqual(result.exception.code,0)

    def daily(self):
        self.claim(self.local_day+'-2')
        prepare(self.elite,self.temp,self.now,self.now,book='fortuna')
        # The real daily preceding command is a no-provider operation for explicit Fortuna.
        runpy.run_module('ttbt_run',run_name='__main__')
        with self.assertRaises(SystemExit) as result:
            runpy.run_module('ttbt_fortuna',run_name='__main__')
        self.assertEqual(result.exception.code,0)

    def verify_calls(self,opener,count):
        self.assertEqual(len(opener.calls),count)
        for url,headers,_ in opener.calls:
            self.assertIn('/api/fortuna-sk/table-tennis/leagues/TT%20Elite%20Series/events',url)
            self.assertEqual(headers['X-secret'],self.env['PULSE_B'])
        log=self.temp/'spent'
        self.assertEqual(log.read_text(),f'fortuna {count}\n')
        self.assertTrue(record(self.root/'claims',os.environ['SLOT'],'fortuna',log))
        self.assertEqual(load(Path(str(self.claim_path)+'.calls'))['calls'],count)

    def scenario(self,entry):
        good,a=self.add(1,reverse=True)
        low,b=self.add(2,prob=.60,odds=(1.45,2.8))
        self.stack.enter_context(patch('ttbt_winners.unlinked',return_value={low}))
        market,c=self.add(3,odds=(2.0,1.8))
        invalid,d=self.add(4)
        d['markets'][0]['isActive']=False
        soon,e=self.add(5,ahead=2)
        started,f=self.add(6,ahead=-1,live=True)
        old,g=self.add(7,odds=(1.9,2.1))
        g['markets']=[]  # unchanged previously issued public pick
        self.write()
        # Save an already-issued, immutable V3 contract (no new quotes from this run).
        p=self.forecasts[old]
        q=dict(provider='Pulse',bookmaker='Niké SK',observed=p['issued'],source='https://www.nike.sk/tipovanie/zapas/1',odds=[1.6,2.7])
        batch=dict(frozen=p['issued'],eligible=[old],rule=RESTORED['name'],picks={old:dict(
            start=p['start'],players=p['players'],ids=p['ids'],issued=p['issued'],side=0,probability=.8,quote=q,price=1.6,
            rule=RESTORED['name'],floor=1.5,rank=1,added=True,books=[dict(book=q['bookmaker'],price=1.6,observed=q['observed'])])})
        save(self.folder/'daily150.json',[batch])
        events=[a,b,c,d,e,f,g]
        opener,waits=self.fake_board(dict(events=events,total=len(events)))
        entry()
        self.verify_calls(opener,1)
        self.assertEqual(waits,[])
        self.assertTrue((self.temp/MARKER).exists())
        result=issue(self.elite,self.temp,self.now)
        self.assertGreater(result['priced'],0)
        public=load(self.folder/'daily150.json')
        self.assertEqual(public[0],batch)
        self.assertEqual(set(public[1]['picks']),{good})
        pick=public[1]['picks'][good]
        self.assertEqual((pick['rule'],pick['price'],pick['quote']['bookmaker'],pick['quote']['odds']),
                         (RESTORED['name'],1.61,'Fortuna SK',[1.61,2.7]))
        self.assertEqual(pick['quote']['observed'],self.now.isoformat())
        self.assertTrue(pick['quote']['source'].startswith('https://www.ifortuna.sk/stavkovanie/stolny-tenis/'))
        shadow=load(self.folder/'rule-v5-shadow.json')
        self.assertEqual(set(shadow[0]['picks']),{good})
        self.assertEqual(shadow[0]['rule'],V5_SHADOW['name'])
        locks=load(self.folder/'winners.json')
        self.assertNotIn(good,locks)
        self.assertTrue(locks[low]['low'])
        self.assertEqual(locks[low]['receipt']['book'],'Fortuna SK')
        self.assertFalse(load(self.folder/'forecasts.json')[invalid]['quotes'])
        self.assertFalse(load(self.folder/'forecasts.json')[started]['quotes'])
        self.assertEqual(len(list(self.elite.glob('issues/*/*.json'))),1)
        self.assertEqual(load(next(iter(self.elite.glob('issues/*/*.json'))))['top'],[])
        self.assertNotIn(soon,[i for b in public for i in b['picks']])
        # A replay of this proof/quote cohort leaves the frozen public ledger intact.
        issue(self.elite,self.temp,self.now)
        self.assertEqual(load(self.folder/'daily150.json'),public)

    def test_hourly_entrypoint_and_guard(self):
        self.scenario(self.hourly)

    def test_daily_entrypoint_and_guard(self):
        self.scenario(self.daily)

    def test_private_archive_failure_does_not_discard_verified_prices(self):
        good,g=self.add(1)
        self.write()
        opener,_=self.fake_board(dict(events=[g],total=1))
        with patch.object(ttbt_fortuna,'publish',side_effect=ValueError('cold history')):
            self.hourly()
        self.verify_calls(opener,1)
        self.assertEqual(issue(self.elite,self.temp,self.now)['priced'],1)
        self.assertIn(good,load(self.folder/'daily150.json')[0]['picks'])
        self.assertTrue((self.temp/'fortuna-archive-degraded').exists())

    def test_distinct_native_events_for_same_official_id_never_issue_ambiguous_prices(self):
        ambiguous,g=self.add(1,odds=(1.61,2.7))
        good,h=self.add(2,odds=(1.7,2.5))
        other={**g,'eventId':'ufo:mtch:test-duplicate','betradarId':'99999'}
        # Distinct native IDs and a second valid price pair; normalizer alone does not quarantine.
        import copy
        other=copy.deepcopy(other)
        other['markets'][0]['selections'][1]['odds']=1.8
        self.write()
        opener,_=self.fake_board(dict(events=[g,other,h],total=3))
        self.hourly()
        self.verify_calls(opener,1)
        self.assertEqual(issue(self.elite,self.temp,self.now)['priced'],1)
        self.assertFalse(load(self.folder/'forecasts.json')[ambiguous]['quotes'])
        self.assertEqual(set(load(self.folder/'daily150.json')[0]['picks']),{good})
        self.assertTrue((self.temp/'fortuna-ambiguous-link').exists())
        self.assertFalse(list(self.elite.glob('issues/*/*.json')))

    def test_partial_board_is_one_request_without_followup(self):
        self.add(1)
        self.write()
        opener,_=self.fake_board(dict(events=[],page=1,limit=30,hasNextPage=True))
        self.hourly()
        self.verify_calls(opener,1)
        self.assertEqual(issue(self.elite,self.temp,self.now)['priced'],0)
        self.assertTrue((self.temp/'fortuna-partial-board').exists())

    def test_hourly_no_fresh_forecast_spends_zero(self):
        self.add(1,ahead=2)
        self.write()
        opener,_=self.fake_board()
        self.hourly()
        self.verify_calls(opener,0)
        self.assertFalse((self.temp/MARKER).exists())
        self.assertEqual(issue(self.elite,self.temp,self.now),dict(official=0,priced=0))

    def test_hourly_does_not_price_a_held_tournament_from_fresh_cache(self):
        self.add(1)
        self.write()
        save(self.elite/'official-quarantine.json',{'schema':1,'tournaments':{'23':'POINTS_CONFLICT'}})
        opener,_=self.fake_board()
        self.hourly(refresh=False)
        self.verify_calls(opener,0)
        self.assertFalse((self.temp/MARKER).exists())
        self.assertEqual(issue(self.elite,self.temp,self.now),dict(official=0,priced=0))

    def test_daily_without_claim_or_proof_refuses_before_request(self):
        self.add(1)
        self.write()
        opener,_=self.fake_board()
        os.environ['SLOT']=self.local_day+'-2'
        with self.assertRaises(OSError):
            ttbt_fortuna.daily_slot(self.root,self.temp,os.environ,self.now)
        self.claim(os.environ['SLOT'])
        with self.assertRaises(OSError):
            ttbt_fortuna.daily_slot(self.root,self.temp,os.environ,self.now)
        prepare(self.elite,self.temp,self.now,self.now,book='fortuna')
        with self.assertRaises(ValueError):
            ttbt_fortuna.daily_slot(self.root,self.temp,os.environ,self.now+timedelta(minutes=13))
        self.assertFalse(opener.calls)

    def test_daily_stale_target_rechecked_before_payment(self):
        self.add(1,ahead=6)
        self.write()
        self.claim(self.local_day+'-2')
        self.assertTrue(prepare(self.elite,self.temp,self.now,self.now,book='fortuna'))
        opener,_=self.fake_board(dict(events=[],total=0))
        # Proof remains within twelve minutes, but kickoff is now exactly two minutes away.
        self.assertTrue(ttbt_fortuna.daily_slot(self.root,self.temp,os.environ,self.now+timedelta(minutes=4)))
        self.verify_calls(opener,0)
        self.assertFalse((self.temp/'unhealthy').exists())

    def test_failed_auth_stops_and_does_not_issue_top(self):
        self.add(1)
        self.write()
        opener,waits=self.fake_board(HTTPError('https://example.invalid',403,'',{},None))
        self.claim(self.local_day+'-h1610')
        self.stack.enter_context(patch('ttbt_settle_display.collect'))
        with self.assertRaisesRegex(ValueError,'board unavailable'):
            runpy.run_module('ttbt_hourly',run_name='__main__')
        self.verify_calls(opener,1)
        self.assertFalse(waits)
        self.assertEqual(issue(self.elite,self.temp,self.now,price_failed=True)['priced'],0)
        self.assertFalse((self.folder/'daily150.json').exists())

    def test_retry_uses_the_same_book_and_never_issues_conflicting_board(self):
        _,g=self.add(1)
        self.write()
        conflict={**g,'eventId':'ufo:mtch:collision'}
        opener,waits=self.fake_board(HTTPError('https://example.invalid',429,'',{},None),dict(events=[g,conflict],total=2))
        self.claim(self.local_day+'-h1610')
        self.stack.enter_context(patch('ttbt_settle_display.collect'))
        with self.assertRaisesRegex(ValueError,'board unavailable'):
            runpy.run_module('ttbt_hourly',run_name='__main__')
        self.verify_calls(opener,2)
        self.assertEqual(waits,[61])
        self.assertEqual(issue(self.elite,self.temp,self.now,price_failed=True)['priced'],0)
        self.assertFalse(load(self.folder/'forecasts.json')[next(iter(self.forecasts))]['quotes'])

    def scoped_hourly(self,book):
        """Actual ingest, hourly collector, projection, issuance and receipt replay."""
        from types import SimpleNamespace
        import ttbt_elite_live as live
        import ttbt_settle_display as display
        import ttbt_winners
        import ttbt_keys
        import ttbt_tipsport
        from test_tipsport import event
        a,ga=self.add(1)
        omitted,gb=self.add(2)
        cached0,gc=self.add(3)
        cached=cached0.replace(':23:',':24:')
        self.cards[cached]=self.cards.pop(cached0)
        self.cards[cached][0],self.cards[cached][11]=cached,SOURCE+'24'
        self.forecasts[cached]=self.forecasts.pop(cached0)
        for uid,age in ((a,90),(omitted,90),(cached,10)):
            self.cards[uid][10]=(self.now-timedelta(minutes=age)).isoformat()
        self.write()
        old={i:dict(start=self.forecasts[i]['start'],players=self.forecasts[i]['players'],
                    ids=self.forecasts[i]['ids'],issued=self.forecasts[i]['issued'],
                    side=0,probability=.8,rank=n,frozen=self.forecasts[i]['issued'],books=[])
             for n,i in enumerate((omitted,cached),1)}
        save(self.folder/'winners.json',old)
        self.claim(self.local_day+'-h1610')
        os.environ.update(BOOK=book,PULSE_M='synthetic-key' if book=='nike' else '',
                          PULSE_BT='synthetic-key' if book=='tipsport' else '',
                          PULSE_B='synthetic-key' if book=='fortuna' else '')
        raw=[ga,gb,gc]
        if book=='nike':
            for n,g in enumerate(raw,1):
                g.update(eventId=str(100+n),slug='/tipovanie/zapas/'+str(100+n))
                m=g['markets'][0]
                m['marketId']=str(1000+n)
                for k,sel in enumerate(m['selections']):
                    sel['selectionId']=m['marketId']+':'+str(k)
        if book=='tipsport':
            raw=[]
            for n,i in enumerate((a,omitted,cached),1):
                p=self.forecasts[i]
                names=[' '.join(reversed(x.split())) for x in p['players']]
                g=event(p['start'],self.now.isoformat(),home=names[0],away=names[1])
                g.update(eventId=str(100+n),slug='/kurzy/zapas/stolni-tenis-a-b/'+str(100+n))
                g['markets'][0]['selections'][0]['odds']=1.61
                g['markets'][0]['selections'][1]['odds']=2.7
                raw.append(g)
        opener,_=self.fake_board(dict(events=raw,total=len(raw)))
        self.stack.enter_context(patch.object(ttbt_tipsport,'board',ttbt_keys.board))
        self.stack.enter_context(patch.object(ttbt_tipsport,'timestamp',return_value=self.now))
        def collect(elite,targets):
            self.assertEqual(set(targets),{a,omitted})
            with tempfile.TemporaryDirectory() as t:
                pages=Path(t)
                for name in ('day-1.html','event-23.html'):
                    (pages/name).write_text('x')
                os.utime(pages/'event-23.html',(self.now.timestamp(),)*2)
                c=self.cards[a]
                def parse(raw,key,start,observed,stats):
                    return [SimpleNamespace(id=c[0],time=datetime.fromisoformat(c[1]),name_a=c[2],name_b=c[3],
                                            score=None,points=(),margins=(),player_a_id=c[8],player_b_id=c[9],
                                            observed=observed,source=c[11])]
                with patch.object(live,'list_tournaments',lambda raw:{'23':datetime.fromisoformat(c[1])}), \
                     patch.object(live,'parse_tournament',parse):
                    live.ingest(elite,pages)
        self.stack.enter_context(patch.object(display,'collect',collect))
        if book=='nike':
            runpy.run_module('ttbt_hourly',run_name='__main__')
        else:
            with self.assertRaises(SystemExit) as result:
                runpy.run_module('ttbt_hourly',run_name='__main__')
            self.assertEqual(result.exception.code,0)
        self.assertEqual(len(opener.calls),1)
        self.assertEqual((self.temp/'spent').read_text(),f'{book} 1\n')
        p=load(self.folder/'forecasts.json')
        self.assertEqual(len(p[a]['quotes']),1)
        self.assertEqual(p[omitted]['quotes'],[])
        self.assertEqual(len(p[cached]['quotes']),1)    # read 10 minutes ago, the bookmaker still offers it
        self.assertIn(omitted,load(self.elite/'official.json'))
        self.assertEqual(issue(self.elite,self.temp,self.now),dict(official=2,priced=2))
        self.assertEqual(set(load(self.folder/'daily150.json')[0]['picks']),{a,cached})
        locks=load(self.folder/'winners.json')
        self.assertEqual(set(locks),{omitted,cached})    # no new one: `a` is a TOP pick
        self.assertEqual(locks[omitted],old[omitted])
        self.assertEqual({k:locks[cached][k] for k in old[cached] if k!='books'},{k:v for k,v in old[cached].items() if k!='books'})
        self.assertEqual('receipt' in locks[cached],book!='tipsport')    # units use Slovak prices only
        self.assertEqual(ttbt_winners.replay_receipts(self.elite,self.now),0)
        self.assertEqual(load(self.folder/'winners.json'),locks)
        if book=='fortuna':
            for path in self.elite.glob('issues/*/*.json'):
                for row in load(path)['board']:
                    self.assertIn(row['official']['official_event'],(a,cached))

    def scoped_daily(self,book):
        """Daily proof after partial ingest constrains all three actual collectors and replay."""
        from types import SimpleNamespace
        import ttbt_elite_live as live
        import ttbt_settle_display as display
        import ttbt_winners
        import ttbt_keys
        import ttbt_tipsport
        from test_tipsport import event
        a,ga=self.add(1)
        omitted,gb=self.add(2)
        cached0,gc=self.add(3)
        cached=cached0.replace(':23:',':24:')
        self.cards[cached]=self.cards.pop(cached0)
        self.cards[cached][0],self.cards[cached][11]=cached,SOURCE+'24'
        self.forecasts[cached]=self.forecasts.pop(cached0)
        for uid,age in ((a,90),(omitted,90),(cached,10)):
            self.cards[uid][10]=(self.now-timedelta(minutes=age)).isoformat()
        self.write()
        old={i:dict(start=self.forecasts[i]['start'],players=self.forecasts[i]['players'],
                    ids=self.forecasts[i]['ids'],issued=self.forecasts[i]['issued'],
                    side=0,probability=.8,rank=n,frozen=self.forecasts[i]['issued'],books=[])
             for n,i in enumerate((omitted,cached),1)}
        save(self.folder/'winners.json',old)
        self.claim(self.local_day+'-2')
        os.environ.update(BOOK=book,PULSE_M='synthetic-key' if book=='nike' else '',
                          PULSE_BT='synthetic-key' if book=='tipsport' else '',
                          PULSE_B='synthetic-key' if book=='fortuna' else '')
        raw=[ga,gb,gc]
        if book=='nike':
            for n,g in enumerate(raw,1):
                g.update(eventId=str(100+n),slug='/tipovanie/zapas/'+str(100+n))
                m=g['markets'][0]
                m['marketId']=str(1000+n)
                for k,sel in enumerate(m['selections']):
                    sel['selectionId']=m['marketId']+':'+str(k)
        if book=='tipsport':
            raw=[]
            for n,i in enumerate((a,omitted,cached),1):
                p=self.forecasts[i]
                names=[' '.join(reversed(x.split())) for x in p['players']]
                g=event(p['start'],self.now.isoformat(),home=names[0],away=names[1])
                g.update(eventId=str(100+n),slug='/kurzy/zapas/stolni-tenis-a-b/'+str(100+n))
                g['markets'][0]['selections'][0]['odds']=1.61
                g['markets'][0]['selections'][1]['odds']=2.7
                raw.append(g)
        opener,_=self.fake_board(dict(events=raw,total=len(raw)))
        self.stack.enter_context(patch.object(ttbt_tipsport,'board',ttbt_keys.board))
        self.stack.enter_context(patch.object(ttbt_tipsport,'timestamp',return_value=self.now))
        self.stack.enter_context(patch('ttbt_rich.timestamp',return_value=self.now))
        def collect(elite,targets):
            self.assertEqual(set(targets),{a,omitted})
            with tempfile.TemporaryDirectory() as t:
                pages=Path(t)
                for name in ('day-1.html','event-23.html'):
                    (pages/name).write_text('x')
                os.utime(pages/'event-23.html',(self.now.timestamp(),)*2)
                c=self.cards[a]
                def parse(raw,key,start,observed,stats):
                    return [SimpleNamespace(id=c[0],time=datetime.fromisoformat(c[1]),name_a=c[2],name_b=c[3],
                                            score=None,points=(),margins=(),player_a_id=c[8],player_b_id=c[9],
                                            observed=observed,source=c[11])]
                with patch.object(live,'list_tournaments',lambda raw:{'23':datetime.fromisoformat(c[1])}), \
                     patch.object(live,'parse_tournament',parse):
                    live.ingest(elite,pages)
        # Partial daily ingestion reobserves exactly one row. The other two
        # old rows are still within 2h, but cannot obtain daily quotes/receipts.
        collect(self.elite,{a:('23',self.now.date()),omitted:('23',self.now.date())})
        prepare(self.elite,self.temp,self.now,self.now,book=book)
        independent=self.elite/'independent'; independent.mkdir()
        save(independent/'fixture.json',self.forecasts)
        runpy.run_module('ttbt_run',run_name='__main__')
        if book!='nike':
            with self.assertRaises(SystemExit) as result:
                runpy.run_module('ttbt_'+book,run_name='__main__')
            self.assertEqual(result.exception.code,0)
        self.assertEqual(len(opener.calls),1)
        self.assertEqual((self.temp/'spent').read_text(),f'{book} 1\n')
        p=load(self.folder/'forecasts.json')
        self.assertEqual(len(p[a]['quotes']),1)
        self.assertEqual(p[omitted]['quotes'],[])
        self.assertEqual(p[cached]['quotes'],[])
        self.assertIn(omitted,load(self.elite/'official.json'))
        self.assertEqual(issue(self.elite,self.temp,self.now),dict(official=1,priced=1))
        self.assertEqual(set(load(self.folder/'daily150.json')[0]['picks']),{a})
        locks=load(self.folder/'winners.json')
        self.assertEqual(set(locks),{omitted,cached})    # no new one: `a` is a TOP pick
        self.assertEqual(locks[omitted],old[omitted])
        self.assertEqual(locks[cached],old[cached])
        self.assertEqual(ttbt_winners.replay_receipts(self.elite,self.now),0)
        self.assertEqual(load(self.folder/'winners.json'),locks)
        if book=='fortuna':
            for path in self.elite.glob('issues/*/*.json'):
                for row in load(path)['board']:
                    self.assertEqual(row['official']['official_event'],a)

    def test_daily_nike_never_prices_a_match_missing_from_fresh_scope(self):
        self.scoped_daily('nike')

    def test_daily_tipsport_never_prices_a_match_missing_from_fresh_scope(self):
        self.scoped_daily('tipsport')

    def test_daily_fortuna_never_prices_a_match_missing_from_fresh_scope(self):
        self.scoped_daily('fortuna')

    def test_hourly_nike_never_prices_a_match_missing_from_the_page(self):
        self.scoped_hourly('nike')

    def test_hourly_tipsport_never_prices_a_match_missing_from_the_page(self):
        self.scoped_hourly('tipsport')

    def test_hourly_fortuna_never_prices_a_match_missing_from_the_page(self):
        self.scoped_hourly('fortuna')


if __name__=='__main__':
    unittest.main()
