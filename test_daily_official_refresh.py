"""Daily refresh regression: prioritize live schedule, admit only actual fresh rows."""
import datetime as dt
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_elite_live as live
from ttbt import UTC, parse_time
from ttbt_issue_guard import prepare, issue, MARKER
from ttbt_rich import NAME
from test_official_elite import HEAD, row


class DailyOfficial(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)/'elite'; self.root.mkdir()
        self.temp = Path(d.name)/'html'; self.temp.mkdir()
        self.capture = Path(d.name)/'capture'; self.capture.mkdir()
        self.now = dt.datetime.now(UTC)-dt.timedelta(seconds=2)
        local = self.now.astimezone(live.WARSAW).replace(second=0,microsecond=0)
        self.start = (local+dt.timedelta(minutes=35)).astimezone(UTC)
        self.day = local.date()
        self.time = self.start.astimezone(live.WARSAW).strftime('%H:%M')
        self.current = local.strftime('%H:%M')
        self.uid = 'official-elite:55:1'
        self.omitted = 'official-elite:55:2'
        self.other = 'official-elite:99:1'
        self.ids = ['official-elite:123','official-elite:456']
        self.old = {uid:[uid,self.start.isoformat(),'Jan Zelvoro','Anavo Voryxo',None,None,
                         'TT Elite Series','scheduled',*self.ids,
                         (self.now-dt.timedelta(minutes=90)).isoformat(),live.SOURCE+tid]
                    for uid,tid in [(self.uid,'55'),(self.omitted,'55'),(self.other,'99')]}
        # Other pending tournament is later; price authority cannot come from an old row.
        self.old[self.other][1]=(self.start+dt.timedelta(minutes=15)).isoformat()
        (self.root/'official.json').write_text(json.dumps(self.old))
        self.original=(self.root/'official.json').read_bytes()
        self.listing = (self.article('99','00:00')+self.article('55',self.current)).encode()
        self.page = (HEAD+row(1,self.time,'–')+'</tbody></table>').encode()

    def article(self,key,when):
        return (f'<article class="event"><div class="date">{self.day} · {when}</div>'
                f'<a href="?ttes_tournament={key}">More</a></article>')

    def run_refresh(self, responses):
        def opener(url,timeout):
            value=next(responses)
            if isinstance(value,Exception):
                raise value
            return io.BytesIO(value)
        with patch.object(live,'urlopen',side_effect=opener) as requests, \
             patch.object(live.time,'sleep') as sleep, patch.object(live.os,'write') as log:
            self.requests=requests; self.sleep=sleep; self.log=log
            live.refresh(self.root,self.temp,self.now)

    def error(self,code):
        return HTTPError('https://unused.invalid',code,'private text',{},None)

    def test_partial_429_preserves_only_actual_fresh_scope_and_stops(self):
        self.run_refresh(iter([self.listing,self.page,self.error(429)]))
        urls=[call.args[0] for call in self.requests.call_args_list]
        self.assertIn(f'ttes_mod_date={self.day}',urls[0])
        self.assertEqual(urls[1:],[live.SOURCE+'55',live.SOURCE+'99'])
        self.assertEqual(self.requests.call_count,3)
        self.assertEqual(self.sleep.call_count,3)
        self.assertIn(b'status=PARTIAL',self.log.call_args.args[1]); self.assertIn(b'HTTP_429',self.log.call_args.args[1])
        cards=json.loads((self.root/'official.json').read_text())
        self.assertGreaterEqual(parse_time(cards[self.uid][10]),self.now)
        self.assertEqual(cards[self.omitted],self.old[self.omitted]); self.assertEqual(cards[self.other],self.old[self.other])
        folder=self.root/NAME; folder.mkdir()
        forecasts={uid:dict(start=c[1],ids=c[8:10],players=c[2:4],match_a=.8,
                            quotes=[],issued=self.now.isoformat()) for uid,c in cards.items()}
        (folder/'forecasts.json').write_text(json.dumps(forecasts))
        checked=dt.datetime.now(UTC)
        self.assertEqual(prepare(self.root,self.capture,checked,self.now),{self.uid})
        self.assertEqual(json.loads((self.capture/MARKER).read_text())['locks'],[self.uid])
        with patch('ttbt_winners.update') as winners, patch('ttbt_top5.update') as top:
            self.assertEqual(issue(self.root,self.capture,checked),{'official':1,'priced':0})
        self.assertEqual(winners.call_args.kwargs['eligible_ids'],{self.uid})
        top.assert_not_called()

    def test_first_429_has_no_write(self):
        with self.assertRaises(HTTPError): self.run_refresh(iter([self.error(429)]))
        self.assertEqual(self.requests.call_count,1)
        self.assertEqual((self.root/'official.json').read_bytes(),self.original)
        self.assertIn(b'status=FAILED',self.log.call_args.args[1])

    def test_permanent_error_never_uses_partial(self):
        for code in (401,403,404):
            with self.subTest(code=code):
                for path in self.temp.iterdir(): path.unlink()
                with self.assertRaises(HTTPError): self.run_refresh(iter([self.listing,self.page,self.error(code)]))
                self.assertEqual(self.requests.call_count,3)
                self.assertEqual((self.root/'official.json').read_bytes(),self.original)
                self.assertFalse((self.root/'points.json').exists())

    def test_partial_without_future_card_does_not_mutate_state(self):
        old_time = (self.now-dt.timedelta(minutes=2)).astimezone(live.WARSAW).strftime('%H:%M')
        # A current tournament page with a cancelled/invalid score yields no card.
        bad=(HEAD+row(1,old_time,'cancelled')+'</tbody></table>').encode()
        with self.assertRaises((HTTPError,ValueError)):
            self.run_refresh(iter([self.listing,bad,self.error(429)]))
        self.assertEqual((self.root/'official.json').read_bytes(),self.original)
        self.assertFalse((self.root/'points.json').exists())

    def test_transient_timeout_after_fresh_page_retries_only_once(self):
        self.run_refresh(iter([self.listing,self.page,TimeoutError(),TimeoutError()]))
        self.assertEqual(self.requests.call_count,4)
        self.assertIn(b'status=PARTIAL',self.log.call_args.args[1])
        self.assertIn(b'TIMEOUT',self.log.call_args.args[1])

    def test_local_write_failure_is_not_an_official_refusal(self):
        original_write=Path.write_bytes
        def fail_on_second_page(path, data):
            if path.name=='event-99.html':
                raise TimeoutError('local disk failure')
            return original_write(path,data)
        with patch.object(Path,'write_bytes',fail_on_second_page):
            with self.assertRaises(TimeoutError):
                self.run_refresh(iter([self.listing,self.page,self.page]))
        self.assertEqual(self.requests.call_count,3)
        self.assertEqual((self.root/'official.json').read_bytes(),self.original)
        self.assertIn(b'status=FAILED',self.log.call_args.args[1])

    def test_preserved_final_cannot_reopen_after_network_refusal(self):
        final=self.old[self.uid]; final[7]='final'; final[4:6]=[3,0]
        (self.root/'official.json').write_text(json.dumps(self.old))
        before=(self.root/'official.json').read_bytes()
        # Prior final must win over the incoming scheduled row.
        with self.assertRaises(HTTPError): self.run_refresh(iter([self.listing,self.page,self.error(429)]))
        self.assertEqual((self.root/'official.json').read_bytes(),before)
        self.assertFalse((self.root/'points.json').exists())

    def test_complete_order_continues_all_days(self):
        self.run_refresh(iter([self.listing,self.page,self.page,b'',b'',b'']))
        urls=[call.args[0] for call in self.requests.call_args_list]
        self.assertEqual(len(urls),6)
        self.assertIn(f'ttes_mod_date={self.day}',urls[0]); self.assertEqual(urls[1],live.SOURCE+'55')
        self.assertEqual([url.split('ttes_mod_date=')[-1] for url in urls[3:]],
                         [str(self.day+dt.timedelta(days=i)) for i in (1,-1,-2)])
        self.assertIn(b'status=COMPLETE',self.log.call_args.args[1])

if __name__ == '__main__': unittest.main()
