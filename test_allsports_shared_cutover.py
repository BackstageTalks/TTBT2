"""Synthetic tests of the actual AllSports history entrypoint (no network)."""
import datetime as dt
import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import ttbt_allsports as A
from allsports_quota_client import CONTROL, HOST, Stop
from test_allsports import event, TODAY, NOW

ENV = dict(RAPIDAPI_KEY='synthetic-a', RAPIDAPI_KEY_B='synthetic-b',
           ALLSPORTS_SHARED_CLIENT_ENABLED='on', ALLSPORTS_SHARED_CLIENT_MIGRATION_READY='on',
           ALLSPORTS_SHARED_QUOTA_PEPPER='p'*32, ALLSPORTS_QUOTA_TOKEN_TTBT2='t'*32)
TODO = [('2026-07-01','1369'), ('2026-07-02','1369')]

class Reply(io.BytesIO):
    def __init__(self, status, payload, headers=None):
        super().__init__(json.dumps(payload).encode())
        self.status, self.headers = status, headers or {}

class Wire:
    def __init__(self, fail=None):
        self.fail, self.calls = fail, []
    def open(self, request, timeout):
        url = request.full_url
        self.calls.append(url)
        if url == CONTROL+'reserve':
            if self.fail=='reserve':
                raise TimeoutError
            return Reply(200,dict(ok=True,nonce='a'*32))
        if url == CONTROL+'finish':
            if self.fail=='finish':
                raise TimeoutError
            payload=json.loads(request.data)
            assert payload['status']==200
            assert payload['headers']['x-ratelimit-requests-limit']=='100'
            return Reply(200,dict(ok=True,status='observed'))
        assert url.startswith('https://'+HOST+'/api/table-tennis/')
        return Reply(200,dict(events=[event()]),{
            'x-ratelimit-requests-limit':'100',
            'x-ratelimit-requests-remaining':'90',
            'x-ratelimit-requests-reset':'65018'})

class TestSharedCollector(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state=Path(tmp.name)
    def reserve(self, env=ENV, shared=True):
        return A.reserve(self.state,A.accounts(env),TODAY,2,NOW.timestamp(),shared=shared)
    def collect(self,wire,env=ENV):
        with patch.object(A,'fetch',side_effect=AssertionError('direct GET bypass')):
            return A.collect(self.state,TODO,env,TODAY,wire,lambda _:None,lambda:NOW)
    def test_exact_wire_and_files(self):
        self.reserve()
        wire=Wire()
        report=self.collect(wire)
        self.assertEqual(report['stored'],2)
        self.assertEqual(wire.calls,[CONTROL+'reserve','https://'+HOST+'/api/table-tennis/category/1369/events/1/7/2026',CONTROL+'finish',
                                     CONTROL+'reserve','https://'+HOST+'/api/table-tennis/category/1369/events/2/7/2026',CONTROL+'finish'])
        self.assertEqual(json.loads(gzip.decompress(A.target(self.state,*TODO[0]).read_bytes()))[0][0],7)
        self.assertEqual(A.usage(self.state,TODAY),{'RAPIDAPI_KEY':1,'RAPIDAPI_KEY_B':1})
        self.assertEqual(self.collect(Wire())['stored'],0)
    def test_denial_terminal_across_accounts(self):
        self.reserve()
        wire=Wire('reserve')
        report=self.collect(wire)
        self.assertTrue(report['stopped'])
        self.assertEqual(report['stored'],0)
        self.assertEqual(wire.calls,[CONTROL+'reserve'])
        self.assertEqual(A.usage(self.state,TODAY),{'RAPIDAPI_KEY':1,'RAPIDAPI_KEY_B':1})
    def test_failed_finish_never_publishes_or_switches(self):
        self.reserve()
        wire=Wire('finish')
        self.assertTrue(self.collect(wire)['stopped'])
        self.assertEqual(len(wire.calls),3)
        self.assertFalse(A.target(self.state,*TODO[0]).exists())
    def test_flag_or_credential_mismatch(self):
        self.reserve()
        wire=Wire()
        for env in (dict(ENV,ALLSPORTS_SHARED_CLIENT_MIGRATION_READY=''),
                    dict(ENV,ALLSPORTS_QUOTA_TOKEN_TTBT2=''),{}):
            with self.assertRaises(Stop):
                self.collect(wire,env)
        self.assertEqual(wire.calls,[])
    def test_legacy_plan_cannot_enter_new_path(self):
        self.reserve(shared=False)
        wire=Wire()
        with self.assertRaises(Stop):
            self.collect(wire)
        self.assertEqual(wire.calls,[])
    def test_legacy_mode_still_legacy(self):
        self.assertFalse(A.shared_mode({}))
        self.reserve(shared=False)
        with patch.object(A,'fetch',return_value=([],dict(status='observed',limit=100,remaining=90,reset_at=int(NOW.timestamp())+1000))) as old:
            report=A.collect(self.state,TODO,{'RAPIDAPI_KEY':'synthetic-a','RAPIDAPI_KEY_B':'synthetic-b'},
                  TODAY,Wire(),lambda _:None,lambda:NOW)
        self.assertEqual(old.call_count,2)
        self.assertEqual(report['stored'],2)

if __name__=='__main__':
    unittest.main()
