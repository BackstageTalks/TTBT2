"""Synthetic players only, no requests."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_api_results as api
import ttbt_settle_display as display

NOW = datetime(2026,1,1,15,tzinfo=timezone.utc)
ENV = dict(TTBT_API_RESULTS='on',TTD='t',SPORTSAPI365_RAPIDAPI_KEY='m')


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

    def test_feed_rows(self):
        m = dict(league='elite',status='finished',kickoff='2026-01-01T14:00:00Z',home_name='A',away_name='B',
                 sets_home=3,sets_away=1,winner='home')
        bad = [dict(m,**x) for x in (dict(status='live'),dict(winner='away'),dict(sets_away=3),dict(decided_by='retirement'),
                                     dict(duplicate_of='x'),dict(league='setka'))]
        self.assertEqual(len(api.ttd_rows(dict(data=dict(matches=[m,*bad])))),1)
        e = dict(competitionName='TT Elite Series',tournamentId=57948020,status='finished',startTimestamp=1767276000,
                 homeTeam=dict(name='A'),awayTeam=dict(name='B'),homeScore=dict(current=3),awayScore=dict(current=1))
        self.assertEqual(len(api.matchstat_rows(dict(items=[e,dict(e,status='inprogress'),dict(e,tournamentId=1)]))),1)


class Agreement(unittest.TestCase):
    def run_feeds(self,elite,first,second,c,data=None):
        cards = {c[0]:c}
        def feed(result):
            def read(targets,*a):
                if isinstance(result,Exception):
                    raise result
                return result
            return read
        with patch.object(api,'ttd_read',feed(first)),patch.object(api,'matchstat_read',feed(second)):
            return api.refresh(elite,[c[0]],cards,NOW,ENV)

    def test_only_equal_results_count_and_stay(self):
        c = card(1)
        won,lost = [row(c,'Alfa A.','Beta B.',3,1)],[row(c,'Alfa A.','Beta B.',1,3)]
        with tempfile.TemporaryDirectory() as d:
            elite = Path(d)
            self.assertEqual(self.run_feeds(elite,won,lost,c),({},True))
            self.assertEqual(self.run_feeds(elite,won,[],c),({},True))
            refused = HTTPError('https://x.test',429,'no',{},None)
            self.assertEqual(self.run_feeds(elite,won,refused,c),({},False))
            for broken in (IncompleteRead(b''),OverflowError(),KeyError('x'),TimeoutError()):
                self.assertEqual(self.run_feeds(elite,broken,won,c),({},False))
            data,_ = self.run_feeds(elite,won,won,c)
            self.assertEqual(data[c[0]]['score'],[3,1])
            self.assertEqual((data[c[0]]['sources'],data[c[0]]['confirmed_by']),(['matchstat'],'tabletennisdata'))
            again,_ = self.run_feeds(elite,lost,lost,c)
            self.assertEqual(again,data)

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

    def test_switch(self):
        self.assertTrue(api.enabled(ENV))
        for change in (dict(TTBT_API_RESULTS='off'),dict(TTD=''),dict(SPORTSAPI365_RAPIDAPI_KEY='')):
            self.assertFalse(api.enabled(dict(ENV,**change)))

    def test_requests_are_bounded(self):
        cards = {f'official-elite:7:{n}':[f'official-elite:7:{n}',(NOW-timedelta(minutes=n)).isoformat(),*card(1)[2:]] for n in range(1,800)}
        asked = []
        def fetch(opener,url,*a):
            asked.append(url)
            return b'{"items":[]}'
        with patch.object(api,'fetch',fetch):
            api.matchstat_read(list(cards),cards,ENV,None,lambda s:None)
        self.assertEqual(len(asked),api.MATCHSTAT_PAGES)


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

    def test_agreed_result_needs_no_website(self):
        self.assertEqual(self.settle(400,'agreed',None),(True,False,True,None,False))

    def test_website_waits_an_hour_unless_a_feed_is_down(self):
        self.assertFalse(self.settle(30,'none',None)[1])
        self.assertTrue(self.settle(30,'down',None)[1])
        self.assertTrue(self.settle(90,'none',None)[1])

    def test_refused_website_fails_only_after_three_hours(self):
        refused = HTTPError('https://x.test',429,'no',{},None)
        self.assertEqual(self.settle(90,'none',refused)[2:4],(True,None))
        self.assertIs(self.settle(200,'none',refused)[3],refused)

    def test_off_is_the_previous_behaviour(self):
        refused = HTTPError('https://x.test',429,'no',{},None)
        feeds,web,render,error,_ = self.settle(30,'none',refused,env={})
        self.assertEqual((feeds,web,render,error),(False,True,False,refused))

    def test_workflows_give_keys_only_to_the_settlement_step(self):
        for name in ('hourly','settle'):
            text = Path(f'.github/workflows/{name}.yml').read_text()
            step = next(s for s in text.split('      - name: ') if 'ttbt_settle_checked.py' in s)
            for secret in ('TTD','RAPIDAPI_KEY','RAPIDAPI_KEY_HBTBT','RAPIDAPI_KEY_TTTBT'):
                self.assertEqual(text.count('secrets.'+secret+' }}'),1)
                self.assertIn('secrets.'+secret+' }}',step)
            self.assertIn('git add elite/api-results.json',text)


if __name__=='__main__':
    unittest.main()
