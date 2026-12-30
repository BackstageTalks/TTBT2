"""Offline diagnostic regressions: actual hourly entrypoint and quiet output."""
from datetime import timedelta
import os
import runpy
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_keys
import ttbt_pulse_daily
import ttbt_rich
import ttbt_settle_display
from test_overnight import NOW, SLOT, invented, put
from test_pulse_daily import FakeOpen


PRIVATE = 'PRIVATE-NAME-KEY-PRICE-RESPONSE'


class HourlyDiagnostic(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        before = Path.cwd()
        os.chdir(root)
        stack.callback(os.chdir,before)
        self.stack = stack
        self.temp = Path('capture')
        self.temp.mkdir()
        (Path('state/claims')).mkdir(parents=True)
        (Path('state/claims')/SLOT).write_text('123')
        self.elite = Path('state/elite')
        self.uid,self.card,self.pred = invented(1,observed=NOW)
        put(self.elite/'official.json',{self.uid:self.card})
        self.forecast = self.elite/ttbt_rich.NAME/'forecasts.json'
        put(self.forecast,{self.uid:self.pred})
        self.before = self.forecast.read_bytes()
        stack.enter_context(patch.dict(os.environ,dict(BOOK='nike',SLOT=SLOT,GITHUB_RUN_ID='123',
                                                       PULSE_M='synthetic-key'),clear=True))
        stack.enter_context(patch.object(ttbt_pulse_daily,'timestamp',return_value=NOW))

    def past(self):
        card=list(self.card)
        card[10]=(NOW-timedelta(hours=2,seconds=1)).isoformat()
        put(self.elite/'official.json',{self.uid:card})

    def failed(self, exc, stage, reason, attempts, markers):
        with patch('os.write') as write, self.assertRaises(type(exc)) as failure:
            runpy.run_module('ttbt_hourly',run_name='__main__')
        self.assertEqual(str(failure.exception),str(exc))
        write.assert_called_once_with(3,(f'tt_read_error stage={stage} reason={reason} '
                                         f'attempts={attempts} attempt_markers={markers}\n').encode())
        self.assertNotIn(PRIVATE,str(write.call_args))
        self.assertEqual(self.forecast.read_bytes(),self.before)
        self.assertFalse((self.elite/ttbt_rich.NAME/'daily150.json').exists())
        self.assertFalse((self.elite/ttbt_rich.NAME/'winners.json').exists())

    def test_real_official_preflight_http_429_zero_attempts(self):
        self.past()
        error=HTTPError('https://unused.invalid/'+PRIVATE,429,PRIVATE,{},None)
        with patch.object(ttbt_settle_display,'urlopen',side_effect=error) as web, \
             patch.object(ttbt_settle_display.time,'sleep') as sleep, patch.object(ttbt_keys,'board') as pulse:
            self.failed(error,'OFFICIAL_REFRESH','HTTP_429',0,0)
        self.assertEqual(web.call_count,1)
        self.assertEqual(sleep.call_count,1)
        pulse.assert_not_called()
        self.assertFalse((self.temp/'spent').exists())

    def test_missing_listing_from_actual_refresh(self):
        self.past()
        with patch.object(ttbt_settle_display,'fetch',return_value='') as fetch, \
             patch.object(ttbt_settle_display,'list_tournaments',return_value={}), \
             patch.object(ttbt_keys,'board') as pulse:
            self.failed(ValueError('missing tournament listing'),'OFFICIAL_REFRESH','LISTING',0,0)
        self.assertEqual(fetch.call_count,2)
        pulse.assert_not_called()

    def real_board(self, replies):
        opener,waits = FakeOpen(*replies),[]
        capture = ttbt_pulse_daily.capture
        actual = ttbt_keys.board
        def read(folder,env,**kw):
            kw.update(opener=opener,now=lambda:NOW,pause=lambda _:None)
            return capture(folder,env,**kw)
        def fast(*args,**kw):
            return actual(*args,**kw,pause=waits.append)
        self.stack.enter_context(patch.object(ttbt_keys,'capture',side_effect=read))
        self.stack.enter_context(patch.object(ttbt_keys,'board',side_effect=fast))
        self.stack.enter_context(patch.object(ttbt_settle_display,'collect'))
        return opener,waits

    def test_real_provider_refusal_single_call(self):
        opener,waits=self.real_board([HTTPError('https://unused.invalid/'+PRIVATE,403,PRIVATE,{},None)])
        self.failed(ValueError('board unavailable'),'PULSE_BOARD','HTTP_403',1,1)
        self.assertEqual(len(opener.calls),1)
        self.assertEqual(waits,[])
        self.assertEqual((self.temp/'spent').read_text(),'nike 1\n')

    def test_real_retry_two_calls_never_second_key(self):
        replies=[HTTPError('https://unused.invalid/'+PRIVATE,429,PRIVATE,{},None)]*2
        opener,waits=self.real_board(replies)
        self.failed(ValueError('board unavailable'),'PULSE_BOARD','HTTP_429',2,2)
        self.assertEqual(len(opener.calls),2)
        self.assertTrue(all(call[1]['X-secret']=='synthetic-key' for call in opener.calls))
        self.assertEqual(waits,[61])
        self.assertEqual((self.temp/'spent').read_text(),'nike 2\n')

    def test_real_key_missing_no_paid_call_no_spend_report(self):
        opener,waits=self.real_board([])
        del os.environ['PULSE_M']
        self.failed(ValueError('exactly one Pulse key is required; no request sent'),
                    'PULSE_BOARD','KEY_MISSING','unknown',0)
        self.assertEqual(opener.calls,[])
        self.assertEqual(waits,[])
        self.assertFalse((self.temp/'spent').exists())

    def test_unknown_crash_after_marker_is_not_a_completed_call(self):
        def broken(*_):
            path=self.temp/(ttbt_keys.FOLDER['nike']+str(NOW.date()))
            path.mkdir()
            (path/'attempt-1.json').write_text(PRIVATE)
            raise OSError(PRIVATE)
        with patch.object(ttbt_settle_display,'collect'),patch.object(ttbt_keys,'board',side_effect=broken):
            self.failed(OSError(PRIVATE),'PULSE_BOARD','IO','unknown',1)
        self.assertFalse((self.temp/'spent').exists())

    def test_quote_failure_preserves_completed_report(self):
        opener,waits=self.real_board([dict(total=0,events=[])])
        with patch.object(ttbt_rich,'quotes',side_effect=ValueError(PRIVATE)):
            self.failed(ValueError(PRIVATE),'QUOTE_PROJECTION','VALIDATION',1,1)
        self.assertEqual(len(opener.calls),1)
        self.assertEqual(waits,[])
        self.assertEqual((self.temp/'spent').read_text(),'nike 1\n')

    def test_no_targets_still_exits_success_and_records_zero(self):
        put(self.forecast,{})
        with patch.object(ttbt_keys,'board') as pulse, patch('os.write') as write, \
             self.assertRaises(SystemExit) as result:
            runpy.run_module('ttbt_hourly',run_name='__main__')
        self.assertEqual(result.exception.code,0)
        self.assertEqual((self.temp/'spent').read_text(),'nike 0\n')
        pulse.assert_not_called()
        write.assert_not_called()


class QuietDiagnostic(unittest.TestCase):
    def test_public_descriptor_contains_only_allowlisted_record(self):
        script = """source scripts/quiet.sh
python3 - <<'PYINNER'
import ttbt_hourly as hourly
from urllib.error import HTTPError
def fail(diagnostic):
    diagnostic.stage = 'OFFICIAL_REFRESH'
    print('PRIVATE-NAME-KEY-PRICE-RESPONSE')
    raise HTTPError('https://private.invalid',429,'PRIVATE-NAME-KEY-PRICE-RESPONSE',{},None)
hourly.read = fail
hourly.main()
PYINNER
"""
        result=subprocess.run(['bash','-c',script],cwd=Path(__file__).parent,capture_output=True,text=True)
        self.assertEqual(result.returncode,1)
        self.assertEqual(result.stderr,'')
        self.assertRegex(result.stdout,
                         r'^tt_read_error stage=OFFICIAL_REFRESH reason=HTTP_429 attempts=0 attempt_markers=0\nstatus=1 time=[0-9TZ:-]+\n$')


if __name__=='__main__':
    unittest.main()
