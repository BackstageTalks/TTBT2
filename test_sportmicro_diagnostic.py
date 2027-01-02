import io
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock
from urllib.error import HTTPError
from pathlib import Path
import sportmicro_diagnostic as d


class DiagnosticTests(unittest.TestCase):
    def test_exact_documented_request_and_no_raw(self):
        opener = MagicMock()
        r = opener.open.return_value.__enter__.return_value
        r.status = 200
        r.headers.get_content_type.return_value = "application/json"
        r.read.return_value = json.dumps([{"league_id":11528,"date":"2026-10-18",
                         "matches":[{"home_team_score":3,"away_team_score":1,"name":"PRIVATE"}]}]).encode()
        out = d.probe("secret", opener=opener)
        self.assertEqual(out, {"state":"ok","http_status":200,"matches":1,"with_final_score":1})
        self.assertEqual(opener.open.call_count, 1)
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, d.URL)
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.get_header("Authorization"), "Bearer secret")
        self.assertNotIn("PRIVATE", json.dumps(out))

    def test_403_never_retries_and_error_is_enum(self):
        opener = MagicMock()
        opener.open.side_effect = HTTPError(d.URL,403,"sensitive",{},io.BytesIO(b'{"message":"subscription PRIVATE"}'))
        self.assertEqual(d.probe("secret", opener=opener),
                         {"state":"provider_error","http_status":403,"category":"subscription"})
        opener.open.assert_called_once()

    def test_guard_rejects_old_approval_and_insufficient_headroom(self):
        now = datetime(2027,1,2,12,0,tzinfo=timezone.utc)
        e = {"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
             "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1","DATA_REPO":"BackstageTalks/TTBT",
             "SPORT_SPLIT_ENABLED":"on","OWNER_APPROVAL":d.APPROVAL,"CONFIRM_FREE":"true",
             "CONFIRM_TEMPORARY":"true","GITHUB_SHA":"a"*40,"APPROVED_MAIN_SHA":"a"*40,"GITHUB_RUN_ID":"1",
             "CONFIRMED_REMAINING":"300","ACCOUNT_CHECKED_UTC":"2027-01-02T11:59:00Z"}
        self.assertEqual(d.guard(e,now)["reserved_attempts"],1)
        for k,v in [("OWNER_APPROVAL","OWNER_APPROVED_SMI_FREE_ELITE_20261018_8"),
                    ("GITHUB_RUN_ATTEMPT","2"),("CONFIRMED_REMAINING","8"),
                    ("ACCOUNT_CHECKED_UTC","2027-01-02T11:00:00Z")]:
            with self.assertRaises(ValueError): d.guard(dict(e,**{k:v}),now)

    def test_original_reservation_required(self):
        old = {"run_id":"53295310980","reserved_attempts":8,"scope":"2026-10-18",
               "provider":"sportmicro-direct","sha":"b6f33652835975562d6b0cbfeec9a717994acac6"}
        d.validate_old(old)
        with self.assertRaises(ValueError): d.validate_old(dict(old,reserved_attempts=0))
        self.assertNotEqual(d.REF,d.OLD_REF)
        self.assertIn("diagnostic-20270102",str(d.CLAIM))

    def test_workflow_is_manual_immutable_and_secret_only_after_readback(self):
        y=Path(".github/workflows/sportmicro-diagnostic.yml").read_text()
        self.assertIn("workflow_dispatch:",y)
        self.assertNotIn("schedule:",y)
        self.assertIn("refs/heads/ttbt-smi-reservation-20261018",y)
        self.assertIn("refs/heads/ttbt-smi-diagnostic-20270102",y)
        self.assertNotIn("--force",y)
        self.assertLess(y.index("stage=reservation_complete"), y.index("secrets.SMI"))
