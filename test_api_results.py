"""Synthetic players only, no requests."""
import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_api_results as api
import ttbt_settle_checked as checked
import ttbt_settle_display as display

NOW = datetime(2026,1,1,15,tzinfo=timezone.utc)
ENV = dict(TTBT_API_RESULTS='on',TTD='t')


def card(n,a='Adam Alfa',b='Boris Beta',minutes=60,status='scheduled',score=(None,None)):
    start = (NOW-timedelta(minutes=minutes)).isoformat()
    return [f'official-elite:7:{n}',start,a,b,*score,'TT Elite Series',status,f'{a}-id',f'{b}-id',
            (NOW-timedelta(hours=9)).isoformat(),display.SOURCE+'7']


def row(c,home,away,x,y,shift=0):
    return (datetime.fromisoformat(c[1])+timedelta(minutes=shift),home,away,x,y)


class Matching(unittest.TestCase):
    def test_names(self):
        for a,b in (('Alfa A.','Adam Alfa'),('Alfa Adam','Adam Alfa'),('Łukasz Żak','Zak Lukasz'),('A. Alfa','Alfa Adam')):
            self.assertTrue(api.same_name(a,b),(a,b))
        for a,b in (('Alfa B.','Adam Alfa'),('Alfa','Adam Alfa'),('','Adam Alfa'),('Beta A.','Adam Alfa')):
            self.assertFalse(api.same_name(a,b),(a,b))

    def test_orientation_time_and_namesakes(self):
        c = card(1)
        cards = {c[0]:c}
        self.assertEqual(api.scores([row(c,'Beta B.','Alfa A.',1,3)],cards,cards),{c[0]:[3,1]})
        self.assertEqual(api.scores([row(c,'Alfa A.','Beta B.',3,1,shift=30)],cards,cards),{})
        two = [row(c,'Alfa A.','Beta B.',3,1),row(c,'Alfa A.','Beta B.',0,3,shift=5)]
        self.assertEqual(api.scores(two,cards,cards),{})
        rival = card(2,a='Albin Alfa')
        both = {c[0]:c,rival[0]:rival}
        self.assertEqual(api.scores([row(c,'Alfa A.','Beta B.',3,1)],[c[0]],both),{})
        self.assertEqual(api.scores([row(c,'Adam Alfa','Beta B.',3,1)],[c[0]],both),{c[0]:[3,1]})

    def test_row_that_fits_both_ways_decides_nothing(self):
        c = card(1,a='Adam Alfa',b='Albin Alfa')
        cards = {c[0]:c}
        self.assertEqual(api.scores([row(c,'Alfa A.','Alfa A.',3,1)],cards,cards),{})
        self.assertEqual(api.scores([row(c,'Alfa Adam','Alfa A.',3,1)],cards,cards),{c[0]:[3,1]})
        self.assertFalse(api.same_name('Alfa A. A.','Adam Alfa'))
        self.assertTrue(api.same_name('Alfa A. B.','Adam Boris Alfa'))

    def test_feed_rows(self):
        m = dict(league='elite',status='finished',kickoff='2026-01-01T14:00:00Z',home_name='A',away_name='B',
                 sets_home=3,sets_away=1,winner='home')
        bad = [dict(m,**x) for x in (dict(status='live'),dict(winner='away'),dict(sets_away=3),dict(decided_by='retirement'),
                                     dict(duplicate_of='x'),dict(league='setka'))]
        self.assertEqual(len(api.ttd_rows(dict(data=dict(matches=[m,*bad])))),1)


class Feed(unittest.TestCase):
    def run_feed(self,elite,result,c):
        def read(*a):
            if isinstance(result,Exception):
                raise result
            return result
        with patch.object(api,'ttd_read',read):
            return api.refresh(elite,[c[0]],{c[0]:c},NOW,ENV)

    def test_first_result_stays_and_a_broken_answer_adds_nothing(self):
        c = card(1)
        won,lost = [row(c,'Alfa A.','Beta B.',3,1)],[row(c,'Alfa A.','Beta B.',1,3)]
        with tempfile.TemporaryDirectory() as d:
            elite = Path(d)
            self.assertEqual(self.run_feed(elite,[],c),({},True))
            for broken in (HTTPError('https://x.test',429,'no',{},None),IncompleteRead(b''),OverflowError(),KeyError('x'),TimeoutError()):
                self.assertEqual(self.run_feed(elite,broken,c),({},False))
            data,_ = self.run_feed(elite,won,c)
            self.assertEqual((data[c[0]]['score'],data[c[0]]['sources']),([3,1],['tabletennisdata']))
            self.assertEqual(self.run_feed(elite,lost,c),(data,True))

    def test_requests_of_a_day_are_counted_before_the_call_and_capped(self):
        c = card(1)
        calls = []
        class Down:
            def open(self,request,timeout):
                calls.append(1)
                raise OSError
        with tempfile.TemporaryDirectory() as d, patch.object(api,'TTD_LIMIT',2):
            elite = Path(d)
            for _ in range(4):
                self.assertEqual(api.refresh(elite,[c[0]],{c[0]:c},NOW,ENV,Down(),lambda s:None),({},False))
            self.assertEqual((len(calls),api.load(elite)[api.USAGE]),(2,dict(day=str(NOW.date()),calls=2)))
            api.refresh(elite,[c[0]],{c[0]:c},NOW+timedelta(days=1),ENV,Down(),lambda s:None)
            self.assertEqual(len(calls),3)
            self.assertEqual(api.overlay({c[0]:c},api.load(elite),NOW),{c[0]:c})
            self.assertEqual(api.conflicts(elite,{c[0]:c},NOW),[])

    def test_overlay_and_one_conflict_report(self):
        c = card(1)
        cards = {c[0]:c}
        a = {c[0]:dict(start=c[1],ids=c[8:10],score=[3,1],agreed=NOW.isoformat(),sources=[])}
        before = json.dumps(cards)
        shown = api.overlay(cards,a,NOW)[c[0]]
        self.assertEqual((shown[4:6],shown[7],shown[10]),([3,1],'final',NOW.isoformat()))
        self.assertEqual(json.dumps(cards),before)
        self.assertEqual(api.overlay(cards,a,NOW-timedelta(minutes=1)),cards)
        self.assertEqual(api.overlay({c[0]:[*c[:8],'other',*c[9:]]},a,NOW)[c[0]][7],'scheduled')
        with tempfile.TemporaryDirectory() as d:
            api.save(Path(d),a)
            final = {c[0]:[*c[:4],1,3,c[6],'final',*c[8:]]}
            self.assertEqual(api.conflicts(Path(d),final,NOW),[c[0]])
            self.assertEqual(api.conflicts(Path(d),final,NOW),[])
            self.assertEqual(api.overlay(final,api.load(Path(d)),NOW)[c[0]][4:6],[3,1])

    def test_result_of_a_changed_match_is_left_to_the_website(self):
        c = card(1)
        won = [row(c,'Alfa A.','Beta B.',3,1)]
        with tempfile.TemporaryDirectory() as d:
            elite = Path(d)
            self.assertTrue(self.run_feed(elite,won,c)[0])
            stored = api.load(elite)
            for changed in ([c[0],(NOW-timedelta(minutes=50)).isoformat(),*c[2:]],[*c[:8],'other',c[9],*c[10:]]):
                self.assertEqual(self.run_feed(elite,won,changed)[0],{})
                self.assertEqual(api.overlay({c[0]:changed},stored,NOW),{c[0]:changed})
                final = {c[0]:[*changed[:4],1,3,c[6],'final',*changed[8:]]}
                self.assertEqual(api.conflicts(elite,final,NOW),[])
            self.assertEqual(api.load(elite),stored)
        for bad in ({},dict(start=c[1]),dict(start=c[1],ids=c[8:10],score=[3,3],agreed=NOW.isoformat()),
                    dict(start=c[1],ids=c[8:10],score=None,agreed=NOW.isoformat()),None):
            self.assertFalse(api.receipt(bad,c,NOW))

    def test_result_from_the_future_is_nowhere(self):
        c = card(1)
        later = {c[0]:dict(start=c[1],ids=c[8:10],score=[3,1],agreed=(NOW+timedelta(days=1)).isoformat())}
        with tempfile.TemporaryDirectory() as d:
            elite = Path(d)
            api.save(elite,later)
            self.assertEqual(self.run_feed(elite,[],c)[0],{})
            self.assertEqual(api.overlay({c[0]:c},later,NOW),{c[0]:c})
            self.assertEqual(api.conflicts(elite,{c[0]:[*c[:4],1,3,c[6],'final',*c[8:]]},NOW),[])
            self.assertEqual(api.load(elite),later)

    def test_switch(self):
        self.assertTrue(api.enabled(ENV))
        for change in (dict(TTBT_API_RESULTS='off'),dict(TTD='')):
            self.assertFalse(api.enabled(dict(ENV,**change)))

    def test_requests_are_bounded_and_use_the_trading_day(self):
        asked = []
        class Answer:
            def __enter__(self): return self
            def __exit__(self,*a): return False
            def read(self,n): return b'{"data":{"matches":[]}}'
        class Opener:
            def open(self,req,timeout):
                asked.append((req.full_url,req.get_header('X-api-key')))
                return Answer()
        cards = {str(n):[str(n),(NOW-timedelta(hours=n)).isoformat(),*card(1)[2:]] for n in range(1,72)}
        api.ttd_read(list(cards),cards,ENV,Opener(),lambda s:None)
        self.assertEqual([re.search(r'day=([0-9-]+)',u)[1] for u,_ in asked],['2026-01-01','2025-12-31'])
        self.assertTrue(all(u.startswith(api.TTD) and k=='t' and 'league=elite' in u for u,k in asked))
        asked.clear()
        api.ttd_read(['3'],cards,ENV,Opener(),lambda s:None)
        self.assertEqual(len(asked),1)


class Settlement(unittest.TestCase):
    def settle(self,minutes,refresh,collect,env=ENV):
        c = card(1,minutes=minutes)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)/'state'
        folder = root/'elite'/display.NAME
        folder.mkdir(parents=True)
        pick = dict(start=c[1],ids=c[8:10],players=c[2:4])
        (folder/'daily150.json').write_text(json.dumps([dict(picks={c[0]:pick})]))
        (root/'elite/official.json').write_text(json.dumps({c[0]:c}))
        agreed = {c[0]:dict(start=c[1],ids=c[8:10],score=[3,1],agreed=NOW.isoformat(),sources=[])}
        with patch.dict(os.environ,env,clear=True),patch.object(display,'timestamp',return_value=NOW), \
                patch.object(display,'render') as render,patch.object(api,'refresh',return_value=(agreed if refresh=='agreed' else {},refresh!='down')) as feeds, \
                patch.object(display,'collect',side_effect=collect,return_value={c[0]:c}) as web:
            error = None
            try:
                display.refresh(root)
            except OSError as exc:
                error = exc
        return feeds.called,web.called,render.called,error,(root.parent/'tt-overdue').exists()

    def test_result_of_the_feed_needs_no_website(self):
        self.assertEqual(self.settle(400,'agreed',None),(True,False,True,None,False))

    def test_website_waits_an_hour_unless_the_feed_is_down(self):
        self.assertFalse(self.settle(30,'none',None)[1])
        self.assertTrue(self.settle(30,'down',None)[1])
        self.assertTrue(self.settle(90,'none',None)[1])

    def test_refused_website_fails_only_after_three_hours(self):
        refused = HTTPError('https://x.test',429,'no',{},None)
        self.assertEqual(self.settle(90,'none',refused)[2:4],(True,None))
        feeds,web,render,error,marker = self.settle(200,'none',refused)
        self.assertEqual((render,error,marker),(True,None,True))

    def test_result_found_beside_a_late_refused_match_is_saved(self):
        a,b = card(1,minutes=90),card(2,a='Cyril Cee',b='Dano Dee',minutes=300)
        cards = {a[0]:a,b[0]:b}
        refused = HTTPError('https://x.test',429,'private',{},None)
        won = [row(a,'Alfa A.','Beta B.',3,1)]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)/'state'
            folder = root/'elite'/display.NAME
            folder.mkdir(parents=True)
            (folder/'daily150.json').write_text(json.dumps([dict(picks={u:dict(start=c[1],ids=c[8:10],players=c[2:4]) for u,c in cards.items()})]))
            (root/'elite/official.json').write_text(json.dumps(cards))
            with patch.dict(os.environ,ENV,clear=True),patch.object(display,'timestamp',return_value=NOW),patch.object(display,'render') as render, \
                    patch.object(api,'ttd_read',return_value=won), \
                    patch.object(display,'collect',side_effect=refused) as web,patch.object(checked.os,'write') as public, \
                    patch.object(checked,'settle',side_effect=lambda _:display.refresh(root)):
                checked.main()             # exit status 0, so both workflows reach their save step
            self.assertEqual(list(web.call_args.args[1]),[b[0]])
            self.assertEqual(list(api.load(root/'elite')),[a[0]])
            render.assert_called_once()
            self.assertTrue((Path(d)/'tt-overdue').exists())
            public.assert_called_once_with(3,b'tt_settle_error=HTTP_429\n')
        for name in ('hourly','settle'):
            text = Path(f'.github/workflows/{name}.yml').read_text()
            self.assertLess(text.index('git add elite/api-results.json'),text.index('test ! -f ../tt-overdue'))

    def test_published_results_survive_the_switch(self):
        c = card(1)
        a = {c[0]:dict(start=c[1],ids=c[8:10],score=[3,1],agreed=NOW.isoformat())}
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(api.overlay({c[0]:c},a,NOW)[c[0]][4:6],[3,1])
            self.assertEqual(api.overlay({c[0]:c},{},NOW),{c[0]:c})

    def test_contradiction_is_reported_once_with_the_feed_off(self):
        c = card(1)
        final = {c[0]:[*c[:4],1,3,c[6],'final',*c[8:]]}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)/'state'
            folder = root/'elite'/display.NAME
            folder.mkdir(parents=True)
            (folder/'daily150.json').write_text('[]')
            (root/'elite/official.json').write_text(json.dumps(final))
            api.save(root/'elite',{c[0]:dict(start=c[1],ids=c[8:10],score=[3,1],agreed=NOW.isoformat())})
            marker = Path(d)/'tt-conflict'
            with patch.dict(os.environ,{},clear=True),patch.object(display,'timestamp',return_value=NOW),patch.object(display,'render'), \
                    patch.object(api,'refresh') as feeds:
                display.refresh(root)
                self.assertTrue(marker.exists())
                self.assertFalse((Path(d)/"tt-overdue").exists())
                marker.unlink()
                display.refresh(root)
                self.assertFalse(marker.exists())
                feeds.assert_not_called()
            self.assertEqual(api.load(root/'elite')[c[0]]['score'],[3,1])

    def test_off_is_the_previous_behaviour(self):
        refused = HTTPError('https://x.test',429,'no',{},None)
        feeds,web,render,error,_ = self.settle(30,'none',refused,env={})
        self.assertEqual((feeds,web,render,error),(False,True,False,refused))

    def test_workflows_give_the_key_only_to_the_settlement_step(self):
        for name in ('hourly','settle'):
            text = Path(f'.github/workflows/{name}.yml').read_text()
            step = next(s for s in text.split('      - name: ') if 'ttbt_settle_checked.py' in s)
            self.assertEqual(text.count('secrets.TTD }}'),1)
            self.assertIn('secrets.TTD }}',step)
            if name=='settle':
                supplement=next(s for s in text.split('      - name: ') if 'ttbt_source_runner.py' in s)
                self.assertIn("vars.TTBT_SOURCE_RUNNER_ENABLED == 'on'",supplement)
                self.assertNotIn('secrets.TTD',supplement)
                # Czech Liga Pro / TT Cup share the fixed Czech live alias.
                # Elite and the unused third live slot remain reserved; no
                # additional API.SH transport enters the supplement.
                self.assertEqual(supplement.count('secrets.RAPIDAPI_KEY'),1)
                self.assertIn('secrets.RAPIDAPI_KEY_B }}',supplement)
                self.assertNotIn('secrets.ASH_L',supplement)
                self.assertNotIn('secrets.RAPIDAPI_KEY }}',supplement)
                self.assertNotIn('secrets.RAPIDAPI_KEY_BT }}',supplement)
                self.assertNotIn('RAPIDAPI',text.replace(supplement,''))
            else:
                self.assertNotIn('RAPIDAPI',text)
            self.assertIn('git add elite/api-results.json',text)


if __name__=='__main__':
    unittest.main()
