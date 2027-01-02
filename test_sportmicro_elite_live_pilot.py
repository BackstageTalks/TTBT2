import json
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, MagicMock
from pathlib import Path
from urllib.error import HTTPError

import sportmicro_elite_live_pilot as r
from test_sportmicro_elite_probe import ref, event, STAMP


class LivePilotTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2027, 1, 2, 11, 0, tzinfo=timezone.utc)
        self.refs = [ref(), ref(2, STAMP.replace(hour=13), None)]
        self.rows = [event(), event(2, STAMP.replace(hour=13), reverse=True)]
        self.env = {
            "GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
            "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1",
            "DATA_REPO":"BackstageTalks/TTBT","SPORT_SPLIT_ENABLED":"on",
            "OWNER_APPROVAL":r.APPROVAL,"CONFIRM_FREE":"true","CONFIRM_TEMPORARY":"true",
            "APPROVED_MAIN_SHA":"a"*40,"GITHUB_SHA":"a"*40,"GITHUB_RUN_ID":"123",
            "CONFIRMED_REMAINING":"300","ACCOUNT_CHECKED_UTC":"2027-01-02T10:59:00Z",
        }

    def test_claim_scope(self):
        c = r.claim_record(self.env, self.now)
        self.assertEqual(c["reserved_attempts"], 8)
        self.assertEqual(r.validate_claim(self.env,self.now,c),self.now-timedelta(minutes=1))
        c["run_id"] = "456"
        with self.assertRaises(Exception):
            r.validate_claim(self.env, self.now, c)

    def lock_fixture(self):
        env=dict(self.env, SPORT_DATA_TOKEN="invented-token")
        claim=r.claim_record(env,self.now)
        response=MagicMock()
        response.status=201
        response.read.return_value=json.dumps({"ref":r.LOCK_REF,"object":{"sha":"b"*40}}).encode()
        opener=MagicMock()
        opener.open.return_value.__enter__.return_value=response
        opener.open.return_value.__exit__.return_value=False
        return env,claim,opener,response

    def test_atomic_create_only_ref_exact_scope(self):
        env,claim,opener,response=self.lock_fixture()
        verify=Mock(return_value=True)
        r.create_reservation_ref(env,self.now,claim,"b"*40,opener=opener,verify=verify)
        verify.assert_called_once_with("BackstageTalks/TTBT","invented-token",opener)
        req=opener.open.call_args.args[0]
        self.assertEqual(req.full_url,"https://api.github.com/repos/BackstageTalks/TTBT/git/refs")
        self.assertEqual(req.get_method(),"POST")
        self.assertEqual(json.loads(req.data),{"ref":"refs/heads/ttbt-smi-reservation-20261018","sha":"b"*40})
        self.assertEqual(opener.open.call_count,1)

    def test_existing_or_uncertain_ref_never_retried(self):
        for code in (409,422,429,500):
            env,claim,opener,response=self.lock_fixture()
            opener.open.side_effect=HTTPError(r.LOCK_URL,code,"invented",{},None)
            with self.assertRaises(HTTPError):
                r.create_reservation_ref(env,self.now,claim,"b"*40,opener=opener,verify=Mock(return_value=True))
            self.assertEqual(opener.open.call_count,1)

    def test_wrong_ref_readback_and_private_repo_verification_fail(self):
        env,claim,opener,response=self.lock_fixture()
        response.read.return_value=json.dumps({"ref":"refs/heads/ttbt-state","object":{"sha":"b"*40}}).encode()
        with self.assertRaises(Exception):
            r.create_reservation_ref(env,self.now,claim,"b"*40,opener=opener,verify=Mock(return_value=True))
        self.assertEqual(opener.open.call_count,1)
        env,claim,opener,response=self.lock_fixture()
        with self.assertRaises(Exception):
            r.create_reservation_ref(env,self.now,claim,"b"*40,opener=opener,verify=Mock(side_effect=ValueError()))
        opener.open.assert_not_called()

    def test_workflow_no_canonical_push_and_exact_readback_before_secret(self):
        workflow=(Path(__file__).parent/".github/workflows/sportmicro-elite-live-pilot.yml").read_text()
        self.assertIn('[[ ! -e "state/$claim" && ! -L "state/$claim" ]]',workflow)
        self.assertIn('lock_ref=refs/heads/ttbt-smi-reservation-20261018',workflow)
        self.assertNotIn('push origin HEAD:ttbt-state',workflow)
        self.assertNotIn('--force',workflow)
        self.assertLess(workflow.index('lock-ref --base'),workflow.index('private-git.sh push'))
        self.assertLess(workflow.index('stage=reservation_complete'),workflow.index('secrets.SMI'))

    def test_claim_requires_fresh_margin(self):
        env = dict(self.env, ACCOUNT_CHECKED_UTC="2027-01-02T10:57:00Z")
        with self.assertRaises(Exception):
            r.claim_record(env,self.now)

    def test_gate_and_stale(self):
        for k,v in [("CONFIRM_FREE","false"),("CONFIRMED_REMAINING","7"),
                    ("GITHUB_RUN_ATTEMPT","2"),("ACCOUNT_CHECKED_UTC","2027-01-02T10:00:00Z")]:
            env = dict(self.env,**{k:v})
            with self.assertRaises(Exception):
                r.preflight(env,self.now)

    def run_collect(self, fetch):
        return r.collect("dummy", self.refs, self.now, fetch=fetch,
                         clock=lambda:self.now, wait=lambda _:None, monotonic=lambda:0)

    def test_single_short_page_anchored(self):
        fetch = Mock(return_value=self.rows)
        report = self.run_collect(fetch)
        self.assertEqual(report["provider_attempts"],1)
        self.assertEqual(report["counts"]["anchored_gap_candidates"],1)
        fetch.assert_called_once_with("dummy",0)
        self.assertNotIn("dummy",json.dumps(report))

    def test_pagination_bounded(self):
        rows = [event(i+1) for i in range(50)]
        fetch = Mock(side_effect=[rows, []])
        result = self.run_collect(fetch)
        self.assertEqual(result["provider_attempts"], 2)
        self.assertEqual([c.args[1] for c in fetch.call_args_list],[0,50])

    def test_eight_full_pages_incomplete(self):
        fetch=Mock(side_effect=[[event(i*50+j+1) for j in range(50)] for i in range(8)])
        report=self.run_collect(fetch)
        self.assertEqual(report["state"],"incomplete_capture")
        self.assertEqual(report["provider_attempts"],8)

    def test_stop_errors(self):
        for code in (301,401,403,429,500):
            fetch=Mock(side_effect=HTTPError("https://example.invalid",code,"sensitive",{},None))
            report=self.run_collect(fetch)
            self.assertEqual(report["http_status"],code)
            self.assertEqual(report["provider_attempts"],1)
            self.assertNotIn("sensitive",json.dumps(report))

    def test_duplicate_before_next_call(self):
        fetch=Mock(return_value=[event(1)]*50)
        report=self.run_collect(fetch)
        self.assertEqual(report["provider_attempts"],1)
        self.assertEqual(report["state"],"capture_rejected")

    def test_wrong_day_before_next_call(self):
        fetch=Mock(return_value=[event(1,time=STAMP.replace(day=17))])
        report=self.run_collect(fetch)
        self.assertEqual(report["provider_attempts"],1)
        self.assertEqual(report["state"],"capture_rejected")

    def test_rollover_before_call(self):
        fetch=Mock()
        report=r.collect("dummy",self.refs,self.now,fetch=fetch,clock=lambda:self.now+timedelta(days=1))
        self.assertEqual(report["provider_attempts"],0)
        fetch.assert_not_called()
