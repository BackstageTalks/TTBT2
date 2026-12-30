"""The official website is asked rarely, and one refusal does not stop the price read. Offline, invented rows."""
import json
import os
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError,URLError
import ttbt_elite_live as live
import ttbt_settle_display as display
from ttbt_issue_guard import issue,prepare
from ttbt_rich import NAME

NOW = datetime(2026,12,29,17,tzinfo=timezone.utc)
START = NOW+timedelta(hours=1)


class Reuse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.elite = Path(tmp.name)/'elite'
        (self.elite/NAME).mkdir(parents=True)

    def rows(self,ages):
        """`ages`: minutes since the official row 'tournament:match' was read."""
        cards = {f'official-elite:{k}':[f'official-elite:{k}',START.isoformat(),'A B','C D',None,None,'TT Elite Series','scheduled',
                                        f'{k}a',f'{k}b',(NOW-timedelta(minutes=age)).isoformat(),display.SOURCE+k.split(':')[0]]
                 for k,age in ages.items()}
        (self.elite/'official.json').write_text(json.dumps(cards))
        return cards,{uid:(uid.split(':')[1],NOW.date()) for uid in cards}

    def run_ready(self,ages,effect=None,omit=(),same_page_other_day=False):
        cards,targets = self.rows(ages)
        if same_page_other_day:
            targets['official-elite:1:2']=('1',NOW.date()+timedelta(days=1))
        asked = []
        def collect(_,old):
            asked.append(sorted({t for t,_ in old.values()}))
            if effect:
                raise effect
            for uid in old:
                if uid.removeprefix('official-elite:') not in omit:
                    cards[uid][10] = NOW.isoformat()
            (self.elite/'official.json').write_text(json.dumps(cards))
        short = lambda ids:sorted(i.removeprefix('official-elite:') for i in ids)
        with patch.object(display,'collect',collect):
            kept,confirmed,refused = display.ready(self.elite,targets,lambda:NOW)
        return asked,short(kept),short(confirmed),refused

    def test_recent_pages_are_not_asked_again(self):
        self.assertEqual(self.run_ready({'1:1':0,'2:1':75}),([],['1:1','2:1'],[],None))
        self.assertEqual(self.run_ready({'1:1':10,'2:1':76,'3:1':300}),([['2','3']],['1:1','2:1','3:1'],['2:1','3:1'],None))
        self.assertEqual(self.run_ready({'1:1':-5})[0],[['1']])    # a row from the future is not current

    def test_match_missing_from_an_answered_page_is_left_out(self):
        # The 90 minute old row is still in the store and inside two hours, but the page no longer has it.
        self.assertEqual(self.run_ready({'1:1':90,'1:2':90,'2:1':10},omit=('1:2',)),([['1']],['1:1','2:1'],['1:1'],None))
        self.assertEqual(self.run_ready({'1:1':90},omit=('1:1',))[1:3],([],[]))

    def test_refusal_judges_every_row_alone(self):
        for effect in (HTTPError('https://x',429,'',{},None),TimeoutError()):
            effect.official_schedule_refused=True
            asked,kept,confirmed,refused = self.run_ready({'1:1':10,'2:1':120,'2:2':121,'3:1':200},effect)
            self.assertEqual((asked,kept,confirmed),([['2','3']],['1:1','2:1'],[]))
            self.assertIs(refused,effect)

    def test_equal_timestamp_omission_and_group_by_actual_page(self):
        for age in (0,10):
            # One page contains two target dates; omission on either date is
            # authoritative. At age 0 the old timestamp equals refresh start.
            self.assertEqual(self.run_ready({'1:1':90,'1:2':age},omit=('1:2',),same_page_other_day=True),
                             ([['1']],['1:1'],['1:1'],None))

    def test_permanent_or_local_failure_never_reuses_cache(self):
        for error in [*(HTTPError('https://x',code,'',{},None) for code in (401,403,404,410)),
                      PermissionError(),OSError(),TimeoutError(),URLError('not proven transient')]:
            with self.subTest(error=type(error).__name__),self.assertRaises(type(error)):
                self.run_ready({'1:1':90,'2:1':10},error)

    def test_real_network_boundary_marks_refusal_but_not_local_io(self):
        dest=self.elite/'page.html'
        http=HTTPError('https://x',429,'',{},None)
        with patch.object(display,'urlopen',side_effect=http) as request,patch.object(display.time,'sleep'):
            with self.assertRaises(HTTPError):
                display.fetch('https://x',dest)
        self.assertTrue(http.official_schedule_refused)
        self.assertEqual(request.call_count,1)
        timeout=TimeoutError()
        with patch.object(display,'urlopen',side_effect=timeout) as request,patch.object(display.time,'sleep'):
            with self.assertRaises(TimeoutError):
                display.fetch('https://x',dest)
        self.assertTrue(timeout.official_schedule_refused)
        self.assertEqual(request.call_count,2)
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def read(self,*args): return b'page'
        local=TimeoutError()
        with patch.object(display,'urlopen',return_value=Response()),patch.object(display.time,'sleep'), \
             patch.object(Path,'write_bytes',side_effect=local):
            with self.assertRaises(TimeoutError):
                display.fetch('https://x',dest)
        self.assertFalse(getattr(local,'official_schedule_refused',False))

    def test_refusal_without_a_current_row_stops(self):
        with self.assertRaises(HTTPError):
            self.run_ready({'1:1':121},HTTPError('https://x',429,'',{},None))

    def test_missing_listing_or_conflict_stops(self):
        for text in ('missing tournament listing','official result changed'):
            with self.assertRaisesRegex(ValueError,text):
                self.run_ready({'1:1':10,'2:1':100},ValueError(text))

    def test_real_import_proof_and_locks(self):
        """A withdrawn match gets neither price nor pick, one on a cached row a price only."""
        cards,targets = self.rows({'1:1':90,'1:2':90,'2:1':10})
        (self.elite/NAME/'forecasts.json').write_text(json.dumps({uid:dict(start=c[1],players=c[2:4],ids=c[8:10],match_a=.8,
            issued=(NOW-timedelta(hours=3)).isoformat(),quotes=[]) for uid,c in cards.items()}))
        def collect(elite,old):
            with tempfile.TemporaryDirectory() as t:
                pages = Path(t)
                for name in ('day-1.html','event-1.html'):
                    (pages/name).write_text('x')
                os.utime(pages/'event-1.html',(NOW.timestamp(),)*2)
                def parse(raw,key,start,observed,stats):
                    c = cards['official-elite:1:1']
                    return [SimpleNamespace(id=c[0],time=START,name_a=c[2],name_b=c[3],score=None,points=(),margins=(),
                                            player_a_id=c[8],player_b_id=c[9],observed=observed,source=c[11])]
                with patch.object(live,'list_tournaments',lambda raw:{'1':START}), patch.object(live,'parse_tournament',parse):
                    live.ingest(elite,pages)
        with patch.object(display,'collect',collect):
            kept,confirmed,refused = display.ready(self.elite,targets,lambda:NOW)
        self.assertIn('official-elite:1:2',json.loads((self.elite/'official.json').read_text()))    # the old row stays stored
        self.assertEqual((set(kept),confirmed,refused),({'official-elite:1:1','official-elite:2:1'},{'official-elite:1:1'},None))
        temp = self.elite.parent/'capture'
        temp.mkdir()
        self.assertEqual(prepare(self.elite,temp,NOW,NOW-display.CURRENT,scope=set(kept),locks=confirmed),set(kept))
        with patch('ttbt_winners.update') as locks:
            issue(self.elite,temp,NOW)
        self.assertEqual(locks.call_args.kwargs['eligible_ids'],{'official-elite:1:1'})


if __name__=='__main__':
    unittest.main()
