import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from datetime import timedelta
from test_pulsescore import fixture, SEEN, CUT
from test_elite_live import card
from ttbt import parse_time
from ttbt_locks_backup import NAME, targets, attach, collect, slot_at, save, load
from ttbt_quote_gaps import trace


class Backup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.folder = folder = root/NAME
        folder.mkdir()
        c = card(1)
        self.uid = i = c[0]
        self.cards = {i:c}
        self.now = CUT-timedelta(minutes=1)
        save(root/'official.json', self.cards)
        self.p = dict(start=c[1], ids=c[8:10], issued=SEEN, frozen=SEEN, books=[], side=1)
        save(folder/'winners.json', {i:self.p})
        save(folder/'forecasts.json', {i:dict(start=c[1],ids=c[8:10],issued=SEEN,quotes=[])})
        save(folder/'score.json', {})

    def test_reserved_market_to_receipt(self):
        event = fixture()
        event.update(league='TT Elite Series',home='Alpha J.',away='Beta K.')
        away,home = event['markets'][0]['selections']
        away.update(rawName='Beta K.',odds='2.40')
        home.update(rawName='Alpha J.',odds='1.55')
        path = self.root/'board.json'
        save(path,dict(observed_utc=SEEN,body=dict(events=[event],total=1)))
        scope = targets(self.root,self.now)
        self.assertEqual(scope,{self.uid})
        with patch('ttbt_fortuna.board',return_value=(dict(status='complete',attempts=[]),path,1)), \
             patch('ttbt_fortuna.timestamp',return_value=self.now):
            self.assertTrue(collect(self.root,self.root,{},scope=scope,locks_only=True))
        self.assertFalse(attach(self.root,scope,self.now))
        pick = load(self.folder/'winners.json')[self.uid]
        self.assertEqual(pick['receipt']['price'],2.4)
        self.assertEqual(pick['receipt']['book'],'Fortuna SK')
        self.assertFalse(targets(self.root,self.now))
        self.assertFalse((self.root/'issues').exists())

    def test_preflight(self):
        self.assertFalse(targets(self.root,CUT+timedelta(minutes=3)))
        self.assertFalse(targets(self.root,CUT-timedelta(hours=1)))
        self.assertEqual(slot_at(self.now),slot_at(self.now+timedelta(minutes=1)))
        self.p['ids'].reverse()
        save(self.folder/'winners.json',{self.uid:self.p})
        self.assertFalse(targets(self.root,self.now))

    def test_private_diagnostics(self):
        event = dict(startTime=self.p['start'],home='Alpha J.',away='Beta K.',secret='private')
        for events,reason in [([], 'start_absent_from_page'),([event], 'market_or_identity_rejected'),
                              ([event,event],'duplicate'),([dict(event,home='Other')],'same_time_no_name_match')]:
            trace(self.root,'Fortuna',events,self.now,self.cards,[],{},{self.uid},set())
            path = self.root/'quote-gaps.json'
            self.assertNotIn('private',path.read_text())
            self.assertEqual(load(path)[self.now.isoformat()]['Fortuna'][self.uid]['reason'],reason)
