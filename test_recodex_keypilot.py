import datetime as dt
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_recodex_history as r
import ttbt_recodex_keypilot as k

NOW=dt.datetime(2027,1,1,8,tzinfo=r.UTC)
SHA="a"*40
DATES=[(k.FIRST+dt.timedelta(days=i)).isoformat() for i in range(6)]
STATE=Path("state")

def env():
    out={a:"synthetic-"+str(i) for i,a in enumerate(r.ALIASES)}
    out.update(APPROVED_MAIN_SHA=SHA,GITHUB_SHA=SHA,OWNER_APPROVAL=k.APPROVAL,
               OWNER_ATTESTATION=k.ATTESTATION,GITHUB_REPOSITORY="BackstageTalks/TTBT2",
               GITHUB_REF="refs/heads/main",GITHUB_RUN_ATTEMPT="1",GITHUB_RUN_ID="synthetic-run",ALLOCATION_SHA256="f"*64)
    return out

def reservation(e):
    _, digests=k.credentials(e)
    return dict(schema=1,run=e["GITHUB_RUN_ID"],approved_sha=SHA,reserved_at=NOW.isoformat(),
                issuer_attests_independent_basic_free_hard50_no_overage=True,status="pending",allocation_sha256=e["ALLOCATION_SHA256"],
                gateway=dict(limit=500000,remaining_before=499999,reset=(NOW+dt.timedelta(hours=2)).isoformat()),
                entries=[dict(alias=a,credential_sha256=digests[a],day=d,calls_reserved=1)
                         for a,d in zip(r.ALIASES,DATES)])

def fake_proof(gateway_remaining=499998):
    return dict(limit=50,remaining=49,reset_seconds=3600,observed_at=NOW.isoformat(),
                expires_at=(NOW+dt.timedelta(hours=1)).isoformat(),gateway_remaining=gateway_remaining)

class OpenBytes(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self,*args): return False

class OpenText(io.StringIO):
    def __enter__(self): return self
    def __exit__(self,*args): return False

class Pilot(unittest.TestCase):
    def setUp(self):
        def accounts(state,e,keys):
            import hashlib
            return {a:dict(provider=r.HOST,alias=a,principal="acct-"+a,plan="Basic",free_hard_limit_verified=True,
                free_no_overage=True,all_billable_caps_verified=True,limit=50,remaining=50,
                credential_sha256=hashlib.sha256(key.encode()).hexdigest(),checked_at=NOW.isoformat(),
                expires_at=(NOW+dt.timedelta(hours=1)).isoformat(),gateway_limit=500000,gateway_remaining=499999,
                gateway_reset=(NOW+dt.timedelta(hours=2)).isoformat()) for a,key in keys.items()}
        p=patch.object(k,"allocation_guard",side_effect=accounts);p.start();self.addCleanup(p.stop)
    def test_requires_full_attestation_and_sha(self):
        for changes in ({"OWNER_ATTESTATION":""},{"OWNER_APPROVAL":""},{"APPROVED_MAIN_SHA":"a"*39},
                        {"GITHUB_SHA":"b"*40},{"GITHUB_RUN_ATTEMPT":"2"}):
            with self.assertRaises(k.Blocked):
                k.confirm(dict(env(),**changes))
    def test_missing_and_duplicate_exact_alias(self):
        e=env()
        e[r.ALIASES[2]]=""
        with self.assertRaises(k.Blocked) as missing:
            k.credentials(e)
        self.assertEqual((missing.exception.alias,missing.exception.reason),(r.ALIASES[2],"missing_credential"))
        e=env()
        e[r.ALIASES[3]]=e[r.ALIASES[0]]
        with self.assertRaises(k.Blocked) as duplicate:
            k.credentials(e)
        self.assertEqual((duplicate.exception.alias,duplicate.exception.reason),(r.ALIASES[3],"duplicate_credential"))
    def test_reservation_six_unique_dates_no_calls(self):
        f=OpenText()
        with patch.object(k,"unobserved_dates",return_value=DATES), patch.object(Path,"exists",return_value=False), patch.object(Path,"mkdir"), patch.object(Path,"open",return_value=f), patch.object(k,"first_fetch") as get:
            self.assertEqual(k.reserve(STATE,env(),lambda:NOW),0)
            get.assert_not_called()
        rec=json.loads(f.getvalue())
        self.assertEqual(rec,reservation(env()))
    def test_existing_marker_blocks_even_if_old(self):
        with patch.object(Path,"exists",return_value=True), patch.object(k,"first_fetch") as get:
            with self.assertRaises(k.Blocked) as x:
                k.reserve(STATE,env(),lambda:NOW)
            self.assertEqual(x.exception.reason,"one_shot_already_reserved")
            get.assert_not_called()
    def test_insufficient_dates_do_not_reserve_or_call(self):
        with patch.object(Path,"exists",return_value=False), patch.object(k,"unobserved_dates",return_value=DATES[:5]), patch.object(Path,"open") as f, patch.object(k,"first_fetch") as get:
            with self.assertRaises(k.Blocked): k.reserve(STATE,env(),lambda:NOW)
            f.assert_not_called()
            get.assert_not_called()
    def test_overlap_before_collection_blocks_all_calls(self):
        e=env()
        with patch.object(k,"read",return_value=reservation(e)), patch.object(k,"unobserved_dates",return_value=DATES[:-1]), patch.object(k,"first_fetch") as get:
            with self.assertRaises(k.Blocked): k.collect(STATE,e,opener=object(),clock=lambda:NOW)
            get.assert_not_called()
    def test_quota_headers_exact(self):
        h={"x-ratelimit-requests-limit":"50","x-ratelimit-requests-remaining":"49","x-ratelimit-requests-reset":"3600"}
        self.assertEqual(k.headers(h,NOW),{k:v for k,v in fake_proof().items() if k!="gateway_remaining"})
        for changes in ({"x-ratelimit-requests-limit":"100"},{"x-ratelimit-requests-remaining":"50"},
                        {"x-ratelimit-requests-reset":"0"},{"x-ratelimit-requests-limit":None}):
            with self.assertRaises(ValueError): k.headers(dict(h,**changes),NOW)
    def test_http_and_unexpected_quota_stop_entire_batch(self):
        e=env()
        for error in (HTTPError("https://example.invalid",401,"",{},None),
                      HTTPError("https://example.invalid",403,"",{},None),
                      HTTPError("https://example.invalid",429,"",{},None),ValueError("quota")):
            rec=reservation(e)
            with patch.object(k,"read",return_value=rec), patch.object(k,"unobserved_dates",return_value=DATES), patch.object(Path,"exists",return_value=False), patch.object(Path,"mkdir"), patch.object(Path,"open",side_effect=lambda *a,**kw:OpenBytes()), patch.object(k,"write") as w, patch.object(k,"first_fetch",side_effect=[([],fake_proof(),200),error]) as get:
                rc=k.collect(STATE,e,opener=object(),clock=lambda:NOW,pause=lambda _:None)
                self.assertEqual(rc,1)
                self.assertEqual(get.call_count,2)
                report=w.call_args_list[0].args[1]
                self.assertEqual(report["calls"],2)
                self.assertEqual(report["aliases"][1]["alias"],r.ALIASES[1])
                self.assertEqual(report["aliases"][1]["http_status"],getattr(error,"code",None))
                self.assertEqual(report["not_attempted"],list(r.ALIASES[2:]))
                self.assertEqual(rec["status"],"pending")
                self.assertFalse(report["bulk_eligible"])
    def test_success_only_six_explicit_calls_and_no_bulk_approval(self):
        e=env()
        rec=reservation(e)
        with patch.object(k,"read",return_value=rec), patch.object(k,"unobserved_dates",return_value=DATES), patch.object(Path,"exists",return_value=False), patch.object(Path,"mkdir"), patch.object(Path,"open",side_effect=lambda *a,**kw:OpenBytes()), patch.object(k,"write") as w, patch.object(k,"first_fetch",side_effect=[([],fake_proof(499998-i),200) for i in range(6)]) as get:
            self.assertEqual(k.collect(STATE,e,opener=object(),clock=lambda:NOW,pause=lambda _:None),0)
            self.assertEqual([x.args[1] for x in get.call_args_list],[e[a] for a in r.ALIASES])
            self.assertEqual([x.args[2] for x in get.call_args_list],DATES)
            report=w.call_args_list[0].args[1]
            self.assertEqual(report["status"],"complete")
            self.assertFalse(report["bulk_eligible"])
            self.assertEqual(rec["status"],"observed")
    def test_bulk_requires_independent_post_pilot_receipt(self):
        e=env()
        rec=reservation(e)
        alias=r.ALIASES[0]
        q=fake_proof()
        p=dict(credential_sha256=rec["entries"][0]["credential_sha256"],
               checked_at=NOW.isoformat(),expires_at=q["expires_at"],remaining=49,gateway_limit=500000,
               gateway_remaining=499998,gateway_reset=(NOW+dt.timedelta(hours=2)).isoformat())
        report=dict(status="complete",bulk_eligible=False,aliases=[dict(alias=alias,status="observed",quota=q)])
        with patch.object(Path,"exists",return_value=True),patch.object(r,"read",side_effect=[rec,report]):
            with self.assertRaises(ValueError): r.pilot_bulk_guard(STATE,p,alias)
        rec["status"]="observed"
        with patch.object(Path,"exists",return_value=True),patch.object(r,"read",side_effect=[rec,report]):
            r.pilot_bulk_guard(STATE,p,alias)
        for changes in ({"remaining":50},{"checked_at":(NOW-dt.timedelta(seconds=1)).isoformat()},
                        {"credential_sha256":"different"}):
            with patch.object(Path,"exists",return_value=True),patch.object(r,"read",side_effect=[rec,report]):
                with self.assertRaises(ValueError): r.pilot_bulk_guard(STATE,dict(p,**changes),alias)
    def test_workflow_explicit_attestation_and_writes_before_calls(self):
        workflow=Path(".github/workflows/recodex-keypilot.yml").read_text()
        self.assertIn("vars.TTBT_RECODEX_KEY_PILOT_ENABLED == 'on'",workflow)
        self.assertIn("inputs.approved_main_sha == github.sha",workflow)
        self.assertIn("inputs.owner_approval == 'OWNER_APPROVED_RECODEX_SIX_HISTORY_KEY_PILOT'",workflow)
        self.assertIn("inputs.owner_attestation == 'OWNER_ATTESTS_SIX_INDEPENDENT_BASIC_FREE_HARD50_NO_OVERAGE'",workflow)
        self.assertLess(workflow.index("ttbt_recodex_keypilot.py reserve"),workflow.index('Reserve isolated six-history-key REcodeX pilot'))
        self.assertLess(workflow.index("Reserve isolated six-history-key REcodeX pilot"),workflow.index("ttbt_recodex_keypilot.py collect"))
        self.assertIn("if: steps.saved.outcome == 'success'",workflow)

if __name__=="__main__":
    unittest.main()
