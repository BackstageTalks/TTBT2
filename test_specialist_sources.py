"""Synthetic-only tests for specialist TT source capture, no live API."""
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_specialist_sources as S

DAY = "2026-01-02"
NOW = datetime(2026, 1, 3, 12, 30, tzinfo=timezone.utc)
UTC_DAY = NOW.date().isoformat()
KEY = "synthetic-secret-no-provider"
ENV = {
    "GITHUB_REPOSITORY": "BackstageTalks/TTBT2", "GITHUB_REF": "refs/heads/main",
    "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_RUN_ID": "123", "TTBT_SPECIALIST_RESEARCH_ENABLED": "on",
    "SPORT_SPLIT_ENABLED": "on", "DATA_REPO": "BackstageTalks/TTBT",
    "SOURCE": "TTD", "CONFIRM_FREE": "true", "MAX_CALLS": "25",
    "CONFIRMED_REMAINING": "50",
}


def row(source="DSA", league="Czech Liga Pro", mid="id-test-1"):
    if source == "TTD":
        return {"id": mid, "league_name": league, "league": S.LEAGUES.get(league, ("outside",))[0],
                "trading_day": DAY, "status": "finished", "kickoff": DAY+"T12:00:00Z",
                "home_name": "Example One", "away_name": "Example Two", "home_id": "id-a",
                "away_id": "id-b", "sets_home": 3, "sets_away": 1, "winner": "home",
                "decided_by": "score"}
    return {"id": mid, "league": league, "date": DAY, "status": "finished",
            "start_time": DAY+"T12:00:00+00:00", "start_time_precision": "exact",
            "discipline": "MS", "sides": [
                {"side": "b", "name": "Example Two", "players": [{"id": "id-b"}]},
                {"side": "a", "name": "Example One", "players": [{"id": "id-a"}]}
            ], "score": {"a": 3, "b": 1}, "winner": "a",
            "games": [{"a": 11, "b": 7}, {"a": 9, "b": 11}, {"a": 12, "b": 10},
                      {"a": 11, "b": 5}] if source == "DSA" else None}


def page(source, rows, page_no=1, total=None):
    total = len(rows) if total is None else total
    size = 500 if source == "TTD" else 50
    meta = {"page": page_no, "perPage" if source == "TTD" else "per_page": size, "total": total}
    if source == "DSA":
        meta.update(date=DAY, sport="table-tennis", next_page=page_no+1 if page_no*size < total else None,
                    total_pages=max(1, (total+size-1)//size))
    return {"data": {"days": [DAY], "matches": rows} if source == "TTD" else rows, "meta": meta}


class Response(BytesIO):
    def __init__(self, value, headers=None, raw=None):
        super().__init__(raw if raw is not None else json.dumps(value).encode())
        self.headers = headers or {}


class Opener:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def dsa_headers(used=1):
    return {"X-Quota-Day": "50", "X-Quota-Used": str(used)}


class TestNormalization(unittest.TestCase):
    def test_three_providers(self):
        for source in S.PROVIDERS:
            with self.subTest(source=source):
                item, reason = S.normalized(source, row(source), DAY)
                self.assertIsNone(reason)
                self.assertEqual(item["home_id"], "id-a")
                self.assertEqual(item["final_sets"], [3, 1])
                self.assertEqual(item["quality"], "complete_sets" if source=="DSA" else "final_only")
                self.assertEqual(item["source"], source)

    def test_never_infer_tta_points(self):
        item, _ = S.normalized("TTA", row("TTA"), DAY)
        self.assertIsNone(item["set_points"])

    def test_invalid_set_array_quarantined(self):
        x = row()
        x["games"] = [{"a": 12, "b": 2}]
        item, reason = S.normalized("DSA", x, DAY)
        self.assertIsNone(reason)
        self.assertEqual(item["quality"], "invalid_sets_quarantined")
        self.assertIsNone(item["set_points"])
        x["games"] = [{"other": 1}]
        self.assertEqual(S.normalized("DSA", x, DAY)[0]["quality"], "invalid_sets_quarantined")

    def test_outside_scope(self):
        self.assertEqual(S.normalized("DSA", row(league="Setka Cup Women"), DAY)[1], "outside_scope")
        self.assertEqual(S.normalized("TTA", row("TTA", "Setka Cup"), DAY, "TT Cup")[1], "outside_scope")

    def test_wrong_winner_and_boolean_final(self):
        x = row()
        x["winner"] = "b"
        self.assertEqual(S.normalized("DSA", x, DAY)[1], "winner_mismatch")
        x["score"]["b"] = True
        self.assertEqual(S.normalized("DSA", x, DAY)[1], "invalid_final")

    def test_precise_day_identity(self):
        x = row()
        x["start_time_precision"] = "estimated"
        self.assertEqual(S.normalized("DSA", x, DAY)[1], "inexact_schedule")
        x = row("TTD")
        x["kickoff"] = DAY+"T05:59:59Z"
        self.assertEqual(S.normalized("TTD", x, DAY)[1], "wrong_day")
        x = row("TTD")
        x["kickoff"] = "2026-01-03T05:59:59Z"
        self.assertIsNone(S.normalized("TTD", x, DAY)[1])

    def test_invalid_identity_nonfinal_and_special_result(self):
        x = row()
        x["sides"][0]["players"][0]["id"] = "id-a"
        self.assertEqual(S.normalized("DSA", x, DAY)[1], "invalid_identity")
        x = row()
        x["status"] = "unconfirmed"
        self.assertEqual(S.normalized("DSA", x, DAY)[1], "non_final")
        x = row("TTD")
        x["decided_by"] = "retirement"
        self.assertEqual(S.normalized("TTD", x, DAY)[1], "nonstandard_decision")

    def test_sets_legal_and_stop_after_winner(self):
        self.assertTrue(S.legal_sets([[11,4],[12,10],[11,2]], [3,0]))
        self.assertFalse(S.legal_sets([[11,4],[12,10],[11,2],[9,11]], [3,1]))
        self.assertFalse(S.legal_sets([[11,4],[13,10],[11,2]], [3,0]))


class TestHttp(unittest.TestCase):
    def client(self, source, op, cap=25):
        return S.Client(source, KEY, cap, UTC_DAY, opener=op, pause=lambda x: None, now=lambda: NOW)

    def test_dsa_two_pages_and_only_four_leagues(self):
        rows = [row(mid="m"+str(i)) for i in range(50)]
        rows[-1]["league"] = "Unapproved league"
        op = Opener(Response(page("DSA", rows, 1, 51), dsa_headers(3)),
                    Response(page("DSA", [row(mid="m50")],2,51), dsa_headers(4)))
        c = self.client("DSA", op)
        records = []
        S.pages(c, DAY, lambda *args: records.append(args[-1]))
        self.assertEqual(c.count, 2)
        self.assertEqual([p["scope_rows"] for p in records], [49,1])
        self.assertEqual(records[0]["rejected"], {"outside_scope": 1})
        self.assertTrue(records[-1]["page_complete"])
        self.assertEqual(op.requests[0].get_header("X-api-key"), KEY)
        self.assertNotIn(KEY, op.requests[0].full_url)
        self.assertIn("per_page=50", op.requests[0].full_url)

    def test_ttd_verified_four_filters(self):
        account = {"data": {"requests": []}, "meta": {"sandbox": False, "limit": 50}}
        op = Opener(Response(account), *[Response(page("TTD", [row("TTD", league, "id-"+str(i))]))
                       for i,league in enumerate(S.LEAGUES)])
        c = self.client("TTD", op)
        c.preflight()
        records = []
        S.pages(c, DAY, lambda *args: records.append(args[-1]))
        self.assertEqual(c.count, 5)
        self.assertEqual(len(records), 4)
        self.assertTrue(all(x["scope_rows"] == 1 for x in records))

    def test_tta_usage_and_header(self):
        usage = {"data": {"plan": "Free", "calls_today": 0, "limits": {"per_day": 50}}}
        op = Opener(Response(usage), *[Response(page("TTA", [row("TTA", league, "id-"+str(i))]),
                            {"X-Quota-Remaining": str(49-i)}) for i,league in enumerate(S.LEAGUES)])
        c = self.client("TTA", op)
        c.preflight()
        records = []
        S.pages(c, DAY, lambda *args: records.append(args[-1]))
        self.assertEqual(c.count, 5)
        self.assertTrue(all(x["rows"][0]["set_points"] is None for x in records))
        self.assertEqual(op.requests[0].get_header("Authorization"), "Bearer "+KEY)
        self.assertNotIn(KEY, op.requests[0].full_url)

    def test_ttd_truncated_history_blocks(self):
        account = {"data": {"requests": [{"at": NOW.isoformat()}]*50}, "meta": {"sandbox": False, "limit": 50}}
        c = self.client("TTD", Opener(Response(account)))
        with self.assertRaisesRegex(S.Stopped, "quota_history_truncated"):
            c.preflight()
        self.assertEqual(c.count, 1)

    def test_tta_paid_or_insufficient_blocks(self):
        for used, plan in [(0, "Complete"), (40, "Free")]:
            c = self.client("TTA", Opener(Response({"data": {"plan": plan, "calls_today": used,
                                                             "limits": {"per_day": 50}}})))
            with self.assertRaises(S.Stopped):
                c.preflight()
            self.assertEqual(c.count, 1)

    def test_dsa_header_missing_and_rate_limit_no_retry(self):
        c = self.client("DSA", Opener(Response(page("DSA", [row()]))))
        with self.assertRaisesRegex(S.Stopped, "unverified_quota_header"):
            c.get("results")
        for code in (301, 401, 402, 403, 429, 503):
            with self.subTest(code=code):
                op = Opener(HTTPError("https://example.invalid", code, "", {}, BytesIO(b"private")))
                c = self.client("DSA", op)
                with self.assertRaisesRegex(S.Stopped, f"http_{code}"):
                    c.get("results")
                self.assertEqual(c.count, 1)
                self.assertEqual(len(op.requests), 1)

    def test_dsa_quota_reserve_and_local_cap(self):
        op = Opener(Response(page("DSA", [row()]), dsa_headers(45)))
        c = self.client("DSA", op)
        c.get("results")
        with self.assertRaisesRegex(S.Stopped, "provider_reserve"):
            c.get("results")
        c = self.client("DSA", Opener(Response(page("DSA", [row()]), dsa_headers(1))), cap=1)
        c.get("results")
        with self.assertRaisesRegex(S.Stopped, "local_cap"):
            c.get("results")

    def test_credential_echo_and_bad_json(self):
        for raw, reason in [(KEY.encode(), "credential_echo"), (b"{", "invalid_json")]:
            c = self.client("DSA", Opener(Response(None, dsa_headers(), raw=raw)))
            with self.assertRaisesRegex(S.Stopped, reason):
                c.get("results")

    def test_duplicate_and_inconsistent_pagination(self):
        rows = [row(mid="m"+str(i)) for i in range(50)]
        for last in [page("DSA", [row(mid="m0")],2,51),
                     page("DSA", [row(mid="m50")],2,52)]:
            c = self.client("DSA", Opener(Response(page("DSA", rows,1,51), dsa_headers(1)),
                                         Response(last, dsa_headers(2))))
            with self.assertRaises(S.Stopped):
                S.pages(c, DAY, lambda *a: None)

    def test_endpoint_injection_and_day_change(self):
        c = self.client("DSA", Opener())
        with self.assertRaisesRegex(S.Stopped, "invalid_endpoint"):
            c.get("https://example.invalid")
        c.day = DAY
        with self.assertRaisesRegex(S.Stopped, "reservation_day_changed"):
            c.get("results")
        self.assertEqual(c.count, 0)
        self.assertIsNone(S.NoRedirect().redirect_request(None, None, 301, None, None, "https://example.invalid"))


class TestPrivateArchive(unittest.TestCase):
    def test_disabled_gate_wrong_budget_and_early_day(self):
        for edits in [{"TTBT_SPECIALIST_RESEARCH_ENABLED": "off"}, {"CONFIRM_FREE": "false"},
                      {"MAX_CALLS": "39"}, {"CONFIRMED_REMAINING": "34"}, {"GITHUB_RUN_ATTEMPT": "2"}]:
            with patch.dict(os.environ, ENV | edits, clear=True), self.assertRaises(S.Stopped):
                S.reserve(now=NOW)
        with patch.dict(os.environ, ENV, clear=True), self.assertRaisesRegex(S.Stopped, "yesterday_window_not_closed"):
            S.reserve(now=NOW.replace(hour=11))

    def test_private_archive_and_duplicate_reservation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, ENV, clear=True):
            root = Path(tmp)
            (root/"history.json").write_text("unchanged", encoding="utf-8")
            claim = S.reserve(root, NOW)
            with self.assertRaises(FileExistsError):
                S.reserve(root, NOW)
            def factory(*args):
                op = Opener(Response({"data": {"requests": []}, "meta":{"sandbox":False,"limit":50}}),
                            *[Response(page("TTD", [row("TTD", league,"id-"+str(i))]))
                              for i,league in enumerate(S.LEAGUES)])
                return S.Client(*args, opener=op, pause=lambda x:None, now=lambda:NOW)
            with patch.dict(os.environ, {"CLAIM_DIR": claim, "TTD": KEY}):
                S.collect(root, NOW, factory)
                self.assertTrue(S.verify(root, Path(claim)))
                with self.assertRaisesRegex(S.Stopped, "already_collected"):
                    S.collect(root, NOW, factory)
            manifest = json.loads((root/claim/"manifest.json").read_text())
            self.assertEqual((manifest["status"],manifest["calls_attempted"],manifest["observations"]),("complete",5,4))
            self.assertEqual((root/"history.json").read_text(), "unchanged")
            self.assertNotIn(KEY, "".join(p.read_text() for p in (root/claim).iterdir()))
            (root/claim/manifest["pages"][0]["file"]).write_text("{}")
            with self.assertRaisesRegex(S.Stopped, "archive_hash"):
                S.verify(root, Path(claim))

    def test_partial_run_persists_manifest(self):
        env = ENV | {"SOURCE": "DSA"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True):
            root = Path(tmp)
            claim = S.reserve(root, NOW)
            def factory(*args):
                op = Opener(HTTPError("https://example.invalid",429,"",{},None))
                return S.Client(*args, opener=op, pause=lambda x:None, now=lambda:NOW)
            with patch.dict(os.environ, {"CLAIM_DIR": claim, "DSA": KEY}):
                with self.assertRaisesRegex(S.Stopped, "http_429"):
                    S.collect(root, NOW, factory)
            manifest = json.loads((root/claim/"manifest.json").read_text())
            self.assertEqual((manifest["status"],manifest["calls_attempted"]),("http_429",1))
            self.assertTrue(S.verify(root,Path(claim)))

    def test_workflow_private_and_one_provider(self):
        workflow = Path(".github/workflows/specialist-source-research.yml").read_text()
        self.assertIn("github.run_attempt == 1", workflow)
        self.assertIn("vars.TTBT_SPECIALIST_RESEARCH_ENABLED == 'on'", workflow)
        self.assertNotIn("upload-artifact", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertIn("group: ttbt-fortuna-daily", workflow)
        for provider in S.PROVIDERS:
            self.assertEqual(workflow.count("secrets."+provider+" }}"),1)


if __name__ == "__main__":
    unittest.main()
