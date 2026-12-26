import datetime as dt
import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
import ttbt_pulse_archive as pa

NOW = dt.datetime(2026,12,23,15,tzinfo=dt.timezone.utc)


def row(i):
    return dict(eventId=str(i),league='TT Elite Series',home='Secret Name',startTime='2026-12-01T10:00:00Z',markets=[1])


class Archive(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root,self.clock,self.waits = Path(folder.name)/'a',[0.],[]

    def go(self,books,get,**extra):
        def pause(seconds):
            self.waits.append(seconds)
            self.clock[0] += seconds
        return pa.run(self.root,'k',books,NOW,get=get,pause=pause,tick=lambda:self.clock[0],**extra)

    def rows(self,feed):
        return [r for f in (self.root/feed).glob('*.gz') for r in json.loads(gzip.decompress(f.read_bytes()))]

    def test_reads_both_feeds_to_the_end_without_repeats(self):
        out = self.go(['bet365'],lambda b,f,p,k:{f:[row(p),row(p+1)],'hasNextPage':p<3,'total':4})
        self.assertEqual([r['eventId'] for r in self.rows('results')],['1','2','3','4'])
        self.assertNotIn('markets',self.rows('results')[0])
        self.assertIn('markets',self.rows('events')[0])
        self.assertEqual(out['used'],6)
        self.assertEqual(set(self.waits),{pa.FAST})
        self.assertNotIn('Secret',str(out))

    def test_busy_answer_switches_to_one_call_a_minute_and_leaves_slovak_books(self):
        def get(b,f,p,k):
            get.n += 1
            if get.n==2:
                raise HTTPError('u',429,'busy',{},None)
            return {f:[row(p)],'hasNextPage':p<4}
        get.n = 0
        out = self.go(['onexbet'],get)
        self.assertEqual(self.waits[1],pa.SLOW)
        self.assertEqual(out['books']['onexbet']['results']['rows'],4)
        get.n = 0
        self.assertEqual(self.go(['nike-sk'],get)['books']['nike-sk']['results']['status'],'left to the offer')

    def test_time_limit_saves_and_the_next_run_continues(self):
        endless = lambda b,f,p,k:{f:[row(p)],'hasNextPage':True}
        first = self.go(['mozzart'],endless,minutes=1)
        self.assertEqual(first['books']['mozzart']['results']['status'],'time')
        page = json.loads((self.root/'state.json').read_text())['books']['mozzart results']['page']
        self.assertEqual(page,first['books']['mozzart']['results']['pages']-1)
        asked = []
        self.clock[0] = 0
        self.go(['mozzart'],lambda b,f,p,k:asked.append((f,p)) or {f:[row(p)],'hasNextPage':False})
        self.assertEqual(asked[0],('results',page))

    def test_missing_bookmaker_costs_one_call_a_feed(self):
        def get(b,f,p,k):
            raise HTTPError('u',404,'no',{},None)
        out = self.go(['ps3838'],get)
        self.assertEqual((out['used'],out['books']['ps3838']['results']['status']),(2,'HTTP 404'))

    def test_monthly_limit(self):
        with mock.patch.object(pa,'LIMIT',3):
            self.assertEqual(self.go(['bet365'],lambda b,f,p,k:{f:[row(p)],'hasNextPage':True})['used'],3)


if __name__=='__main__':
    unittest.main()
