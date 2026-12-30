"""Offline regression: only newly observed verified Fortuna can use 120s."""
import unittest
from datetime import timedelta
from unittest.mock import patch

import test_fortuna_slots
from ttbt_issue_guard import MARKER, issue, prepare
from ttbt_rich import fresh_frozen_forecasts
from ttbt_ledger import load
from ttbt_top5 import RESTORED, freeze


class FortunaTiming(unittest.TestCase):
    def setUp(self):
        # Reuse the repository's synthetic, real entrypoint harness without inheriting tests.
        self.h = test_fortuna_slots.FortunaSlots()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)

    def exercise(self, hourly):
        h = self.h
        accepted121,a = h.add(1,ahead=121/60)
        historical226,b = h.add(2,ahead=226/60)
        refused120,c = h.add(3,ahead=120/60)
        started,d = h.add(4,ahead=-1,live=True)
        invalid,e = h.add(5,ahead=226/60)
        e['markets'][0]['isActive'] = False
        below,f = h.add(6,ahead=226/60,prob=.70)
        h.write()
        opener,_ = h.fake_board(dict(events=[a,b,c,d,e,f],total=6))
        if hourly:
            h.hourly()
        else:
            h.daily()
        h.verify_calls(opener,1)
        p = load(h.folder/'forecasts.json')
        for uid in (accepted121,historical226,below):
            self.assertEqual(len(p[uid]['quotes']),1)
            self.assertEqual(p[uid]['quotes'][0]['bookmaker'],'Fortuna SK')
        for uid in (refused120,started,invalid):
            self.assertEqual(p[uid]['quotes'],[])
        proof=load(h.temp/MARKER)
        self.assertEqual(proof['book'],'fortuna')
        self.assertEqual(proof['locks'],[])
        self.assertEqual(issue(h.elite,h.temp,h.now)['priced'],3)
        public=load(h.folder/'daily150.json')
        self.assertEqual(set(public[0]['picks']),{accepted121,historical226})
        self.assertFalse((h.folder/'winners.json').exists())
        self.assertEqual(issue(h.elite,h.temp,h.now+timedelta(seconds=226))['priced'],0)
        self.assertEqual(load(h.folder/'daily150.json'),public)

    def test_hourly_real_entrypoint(self):
        self.exercise(True)

    def test_daily_real_entrypoint(self):
        self.exercise(False)

    def test_book_boundaries_and_stale_cancelled_identity(self):
        h=self.h
        ids=[h.add(i+1,ahead=seconds/60)[0] for i,seconds in enumerate((120,121,226,300,301))]
        stale,_=h.add(6,ahead=226/60)
        h.cards[stale][10]=(h.now-timedelta(hours=2,seconds=1)).isoformat()
        cancelled,_=h.add(7,ahead=226/60)
        h.cards[cancelled][7]='cancelled'
        wrong,_=h.add(8,ahead=226/60)
        h.cards[wrong][8]='official-elite:wrong-player'
        for book,want in [('fortuna',set(ids[1:])),('nike',{ids[-1]}),('tipsport',{ids[-1]}),(None,{ids[-1]})]:
            self.assertEqual(fresh_frozen_forecasts(h.cards,h.forecasts,h.now,book=book),want)

    def test_projection_rechecks_after_provider_delay(self):
        h=self.h
        uid,g=h.add(1,ahead=121/60)
        h.write()
        opener,_=h.fake_board(dict(events=[g],total=1))
        # Capture itself is at h.now, but the projection clock crosses exactly 120s.
        with patch.object(__import__('ttbt_fortuna'),'timestamp',side_effect=[h.now,h.now+timedelta(seconds=1)]):
            self.assertTrue(__import__('ttbt_fortuna').collect(h.elite,h.temp,h.env,scope={uid}))
        self.assertEqual(len(opener.calls),1)
        self.assertEqual(load(h.folder/'forecasts.json')[uid]['quotes'],[])

    def test_issue_rechecks_after_projection(self):
        h=self.h
        uid,g=h.add(1,ahead=121/60)
        h.write()
        opener,_=h.fake_board(dict(events=[g],total=1))
        h.hourly()
        h.verify_calls(opener,1)
        p=load(h.folder/'forecasts.json')
        self.assertEqual(len(p[uid]['quotes']),1)
        self.assertEqual(issue(h.elite,h.temp,h.now+timedelta(seconds=1))['priced'],0)
        self.assertFalse((h.folder/'daily150.json').exists())

    def test_daily_mismatched_book_proof_refuses_before_request(self):
        h=self.h
        h.add(1,ahead=10)
        h.write()
        h.claim(h.local_day+'-2')
        self.assertTrue(prepare(h.elite,h.temp,h.now,h.now,book='nike'))
        opener,_=h.fake_board()
        with self.assertRaises(ValueError):
            __import__('ttbt_fortuna').daily_slot(h.root,h.temp,__import__('os').environ,h.now)
        self.assertFalse(opener.calls)

    def test_freeze_is_new_verified_fortuna_only(self):
        h=self.h
        uid,_=h.add(1,ahead=226/60)
        p=h.forecasts[uid]
        quote=dict(provider='Pulse',observed=h.now.isoformat(),odds=[1.61,2.7])
        sources=[('Fortuna SK','https://www.ifortuna.sk/stavkovanie/stolny-tenis/123',True),
                 ('Fortuna SK','https://wrong.invalid/stavkovanie/stolny-tenis/123',False),
                 ('Niké SK','https://www.nike.sk/tipovanie/zapas/123',False),
                 ('Tipsport','https://www.tipsport.cz/kurzy/zapas/stolni-tenis-a-b/123',False)]
        for book,source,accept in sources:
            p['quotes']=[dict(quote,bookmaker=book,source=source)]
            self.assertFalse(freeze([],h.forecasts,h.cards,h.now,daily=True,rule=RESTORED))
            found=freeze([],h.forecasts,h.cards,h.now,daily=True,rule=RESTORED,fortuna_short=True)
            self.assertEqual(bool(found and uid in found[0]['picks']),accept)
        # Exact boundary for the other two books and normal rule unchanged.
        for remaining in (300,301):
            start=(h.now+timedelta(seconds=remaining)).isoformat()
            p['start']=h.cards[uid][1]=start
            for book,source,_ in sources[2:]:
                p['quotes']=[dict(quote,bookmaker=book,source=source)]
                found=freeze([],h.forecasts,h.cards,h.now,daily=True,rule=RESTORED,fortuna_short=True)
                self.assertEqual(bool(found),remaining==301)
