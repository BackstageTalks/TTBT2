"""Known tournament conflicts must never block unrelated fresh daily fixtures."""
import datetime as dt
import io
import json
from collections import Counter
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ttbt_elite_live as live
from ttbt import UTC, parse_time
from ttbt_issue_guard import MARKER, prepare
from ttbt_rich import NAME
from test_official_elite import HEAD, row


class Quarantine(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        self.root=Path(d.name)/'elite'; self.root.mkdir()
        self.temp=Path(d.name)/'html'; self.temp.mkdir()
        self.now=dt.datetime.now(UTC)-dt.timedelta(seconds=2)
        self.local=self.now.astimezone(live.WARSAW).replace(second=0,microsecond=0)
        self.past=self.local-dt.timedelta(minutes=35)
        self.future=self.local+dt.timedelta(minutes=35)
        self.later=self.future+dt.timedelta(minutes=15)
        self.good='official-elite:55:1'; self.bad='official-elite:99:2'; self.final='official-elite:99:1'
        self.ids=['official-elite:123','official-elite:456']
        self.old={self.good:self.card(self.good,self.future),self.bad:self.card(self.bad,self.later),
                  self.final:self.card(self.final,self.past,score=[3,0])}
        self.good_listing=self.article('55',self.local)
        self.bad_listing=self.article('99',self.past)
        self.good_page=(HEAD+row(1,self.future.strftime('%H:%M'),'–')+'</tbody></table>')
        self.score_html='3:0<div class="ttes-muted">11:4, 11:5, 11:6</div>'
        self.bad_page=(HEAD+row(1,self.past.strftime('%H:%M'),self.score_html)+row(2,self.later.strftime('%H:%M'),'–')+'</tbody></table>')
        self.points={}; self.margins={}

    def card(self,uid,start,score=None):
        return [uid,start.astimezone(UTC).isoformat(),'Jan Zelvoro','Anavo Voryxo',*(score or [None,None]),'TT Elite Series',
                'final' if score else 'scheduled',*self.ids,(self.now-dt.timedelta(minutes=90)).isoformat(),live.SOURCE+uid.split(':')[1]]

    def article(self,tid,when):
        return f'<article class="event"><div class="date">{when.date()} · {when:%H:%M}</div><a href="?ttes_tournament={tid}">More</a></article>'

    def write(self):
        for name,obj in [('official',self.old),('points',self.points),('margins',self.margins)]:
            (self.root/(name+'.json')).write_text(json.dumps(obj))
        # One list can refer to tournaments starting on different days.
        (self.temp/'day-fixture.html').write_text(self.good_listing+self.bad_listing)
        (self.temp/'event-55.html').write_text(self.good_page)
        (self.temp/'event-99.html').write_text(self.bad_page)
        return {p.name:p.read_bytes() for p in self.root.iterdir()}

    def check_conflict(self,reason):
        self.write(); quarantine=Counter()
        live.ingest(self.root,self.temp,quarantine=quarantine,fresh_if_quarantined_since=self.now)
        self.assertEqual(quarantine,{reason:1})
        self.assertEqual(live.load_quarantine(self.root),{'99':reason})
        new=json.loads((self.root/'official.json').read_text())
        self.assertEqual(new[self.bad],self.old[self.bad]); self.assertEqual(new[self.final],self.old[self.final])
        self.assertGreaterEqual(parse_time(new[self.good][10]),self.now)
        self.assertEqual(json.loads((self.root/'points.json').read_text()),self.points)
        self.assertEqual(json.loads((self.root/'margins.json').read_text()),self.margins)
        # Real daily current-run proof refuses the unchanged cached row; it
        # does not infer a fixture or force any pick.
        folder=self.root/NAME; folder.mkdir()
        forecasts={uid:dict(start=c[1],ids=c[8:10],players=c[2:4],match_a=.8,quotes=[],issued=self.now.isoformat())
                   for uid,c in new.items()}
        (folder/'forecasts.json').write_text(json.dumps(forecasts))
        capture=self.root/'capture'; capture.mkdir()
        self.assertEqual(prepare(self.root,capture,dt.datetime.now(UTC),self.now),{self.good})
        self.assertEqual(json.loads((capture/MARKER).read_text())['locks'],[self.good])

    def test_conflicting_margin_isolates_whole_tournament(self):
        self.margins[self.final]=[5,5,5]
        self.points[self.final]=[16,16,16]
        self.check_conflict('MARGINS_CONFLICT')

    def test_conflicting_points_isolates_whole_tournament(self):
        self.points[self.final]=[16,18,18]
        self.check_conflict('POINTS_CONFLICT')

    def test_conflicting_final_isolates_whole_tournament(self):
        self.old[self.final][4:6]=[0,3]
        self.check_conflict('FINAL_CONFLICT')

    def test_conflicting_listing_isolates_whole_tournament(self):
        (self.temp/'day-conflict.html').write_text(self.article('99',self.past+dt.timedelta(minutes=10)))
        self.check_conflict('LISTING_CONFLICT')

    def test_strict_callers_still_raise_without_writes(self):
        self.margins[self.final]=[5,5,5]
        before=self.write()
        with self.assertRaisesRegex(ValueError,'conflicting official point margins'):
            live.ingest(self.root,self.temp)
        self.assertEqual({p.name:p.read_bytes() for p in self.root.iterdir()},before)

    def test_quarantine_with_no_fresh_survivor_fails_without_writes(self):
        self.points[self.final]=[16,18,18]
        before=self.write(); (self.temp/'event-55.html').unlink()
        quarantine=Counter()
        with self.assertRaises(live.NoFreshSchedule):
            live.ingest(self.root,self.temp,quarantine=quarantine,fresh_if_quarantined_since=self.now)
        self.assertEqual(quarantine,{'POINTS_CONFLICT':1})
        self.assertEqual({p.name:p.read_bytes() for p in self.root.iterdir()},before)

    def test_held_tournament_clears_only_on_verified_consistent_reread(self):
        self.points[self.final]=[15,16,17]
        self.write()
        (self.root/live.QUARANTINE_FILE).write_text(json.dumps({'schema':1,'tournaments':{'99':'POINTS_CONFLICT'}}))
        quarantine=Counter()
        live.ingest(self.root,self.temp,quarantine=quarantine,fresh_if_quarantined_since=self.now)
        self.assertEqual(quarantine,{})
        self.assertEqual(live.load_quarantine(self.root),{})
        rows=json.loads((self.root/'official.json').read_text())
        self.assertGreaterEqual(parse_time(rows[self.bad][10]),self.now)
        self.assertEqual(rows[self.final],self.old[self.final])

    def test_omitting_old_conflicting_final_does_not_clear_hold(self):
        self.write()
        (self.root/live.QUARANTINE_FILE).write_text(json.dumps({'schema':1,'tournaments':{'99':'FINAL_CONFLICT'}}))
        (self.temp/'event-99.html').write_text(HEAD+row(2,self.later.strftime('%H:%M'),'–')+'</tbody></table>')
        quarantine=Counter()
        live.ingest(self.root,self.temp,quarantine=quarantine,fresh_if_quarantined_since=self.now)
        self.assertEqual(quarantine,{'PREVIOUS_UNRESOLVED':1})
        self.assertEqual(live.load_quarantine(self.root),{'99':'FINAL_CONFLICT'})
        self.assertEqual(json.loads((self.root/'official.json').read_text())[self.bad],self.old[self.bad])

    def test_full_daily_reports_quarantine_and_keeps_good_schedule(self):
        self.points[self.final]=[16,18,18]
        self.write()
        # refresh uses a new empty temp, like the actual daily step.
        for p in self.temp.iterdir(): p.unlink()
        def opener(url,timeout):
            if 'ttes_mod_date=' in url:
                day=url.split('ttes_mod_date=')[-1]
                text=''
                if day==str(self.local.date()): text+=self.good_listing
                if day==str(self.past.date()): text+=self.bad_listing
                return io.BytesIO(text.encode())
            text=self.good_page if url==live.SOURCE+'55' else self.bad_page
            return io.BytesIO(text.encode())
        with patch.object(live,'urlopen',side_effect=opener) as requests,patch.object(live.time,'sleep'),patch.object(live.os,'write') as log:
            live.refresh(self.root,self.temp,self.now)
        self.assertEqual(requests.call_count,6)
        out=log.call_args.args[1]
        self.assertIn(b'status=PARTIAL',out);self.assertIn(b'points_conflict=1',out)
        self.assertIn(b'quarantined=1',out)
        rows=json.loads((self.root/'official.json').read_text())
        self.assertEqual(rows[self.bad],self.old[self.bad]); self.assertGreaterEqual(parse_time(rows[self.good][10]),self.now)

if __name__=='__main__': unittest.main()
