import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch,Mock
from contextlib import redirect_stdout
import sportsapi365_history as h
import sportsapi365_shared_quota as q
import sportsapi365_bulk as b

NOW=dt.datetime(2027,1,1,10,tzinfo=h.UTC)
DAY=dt.date(2022,10,7)
ALIAS=h.KEYS[0]
KEY="synthetic-key"
STATE=Path("state")
RUN="123456"
SHA="a"*40

def evidence(**kw):
    d=dict(schema="verified-provider-proof-v1",host=h.HOST,alias=ALIAS,credential_identity=q.fp(KEY),
           provider_account_verified=True,free_no_overage=True,hard_request_stop=True,no_bandwidth_overage=True,
           shared_usage_verified=True,plan_no_other_billable_quota=True,account_binding_sha256="b"*64,observed_utc=NOW.isoformat(),
           request_reset_utc=(NOW+dt.timedelta(hours=3)).isoformat(),
           gateway_free_reset_utc=(NOW+dt.timedelta(days=2)).isoformat(),request_limit=50,request_remaining=47,
           gateway_free_limit=1000,gateway_free_remaining=998)
    d.update(kw)
    return d

def headers(left=46,mleft=997):
    return {"x-ratelimit-requests-limit":"50","x-ratelimit-requests-remaining":str(left),
            "x-ratelimit-requests-reset":"10800",q.FREE+"limit":"1000",q.FREE+"remaining":str(mleft),
            q.FREE+"reset":"172800"}

def env(**kw):
    e=dict(GITHUB_REPOSITORY="BackstageTalks/TTBT2",GITHUB_REF="refs/heads/main",GITHUB_EVENT_NAME="workflow_dispatch",
           GITHUB_RUN_ATTEMPT="1",DATA_REPO="BackstageTalks/TTBT",SPORT_SPLIT_ENABLED="on",
           TTBT_MATCHSTAT_BULK_ENABLED="on",OWNER_APPROVAL=b.APPROVAL,GITHUB_SHA=SHA,APPROVED_MAIN_SHA=SHA,
           MATCHSTAT_ALIAS=ALIAS,MATCHSTAT_SCOPE_KEY=KEY,SPORT_DATA_TOKEN="synthetic-token",MATCHSTAT_PROOF_SHA256="c"*64)
    e.update(kw);return e

class Bulk(unittest.TestCase):
    def test_exact_scope_and_no_mixed_key(self):
        self.assertEqual(b.scope(env())[:2],(ALIAS,KEY))
        for kw in ({"APPROVED_MAIN_SHA":"a"*39},{"GITHUB_SHA":"b"*40},{"OWNER_APPROVAL":""},
                   {"TTBT_MATCHSTAT_BULK_ENABLED":"off"},{"RAPIDAPI_KEY_B":"foreign"}):
            with self.assertRaises(h.Stop): b.scope(env(**kw))
    def test_proof_account_binding_and_free_verified(self):
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        self.assertEqual(p["remaining"],47)
        for kw in ({"credential_identity":"forged"},{"shared_usage_verified":False},{"no_bandwidth_overage":False},{"plan_no_other_billable_quota":False},
                   {"request_limit":100},{"request_remaining":0},{"observed_utc":(NOW-dt.timedelta(minutes=4)).isoformat()}):
            with self.assertRaises(h.Stop):q.account_proof(evidence(**kw),ALIAS,KEY,NOW)
    def test_proof_bytes_digest(self):
        raw=json.dumps(evidence()).encode()
        with patch.object(Path,"read_bytes",return_value=raw),patch.object(Path,"is_file",return_value=True),patch.object(Path,"is_symlink",return_value=False):
            self.assertEqual(b.proof(STATE,hashlib.sha256(raw).hexdigest(),ALIAS,KEY,NOW)["remaining"],47)
            with self.assertRaises(h.Stop): b.proof(STATE,"a"*64,ALIAS,KEY,NOW)
        duplicate=b'{"alias":"a","alias":"b"}'
        with patch.object(Path,"read_bytes",return_value=duplicate),patch.object(Path,"is_file",return_value=True),patch.object(Path,"is_symlink",return_value=False):
            with self.assertRaises(h.Stop):b.proof(STATE,hashlib.sha256(duplicate).hexdigest(),ALIAS,KEY,NOW)
    def test_provider_daily_gateway_and_reset_headers(self):
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        self.assertEqual(q.provider_headers(headers(),NOW,p,47,998)["remaining"],46)
        for kw in ({"x-ratelimit-requests-limit":"51"},{"x-ratelimit-requests-remaining":"47"},
                   {"x-ratelimit-requests-reset":"1"},{q.FREE+"remaining":"998"},{q.FREE+"reset":None}):
            with self.assertRaises(h.Stop):q.provider_headers(dict(headers(),**kw),NOW,p,47,998)
    def test_gateway_header_spellings_and_conflicts(self):
        hds=headers()
        old={k.replace(q.FREE,q.FREE_VARIANT):v for k,v in hds.items()}
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        self.assertEqual(q.provider_headers(old,NOW,p,47,998)["gateway_free_remaining"],997)
        dual=dict(hds,**{q.FREE_VARIANT+"limit":"1000"})
        self.assertEqual(q.provider_headers(dual,NOW,p,47,998)["gateway_free_limit"],1000)
        with self.assertRaises(h.Stop):
            q.provider_headers(dict(dual,**{q.FREE_VARIANT+"limit":"999"}),NOW,p,47,998)

    def prior_claims(self,n,alias=ALIAS,key=KEY,binding="b"*64,left=0,gateway=10):
        paths=[];obj={}
        for i in range(1,n+1):
            leaf=Path("100")/f"{i:03}.json"
            path=STATE/q.SHARED/"claims"/leaf
            claim=dict(schema="matchstat-shared-quota-v1",alias=alias,credential_identity=q.fp(key),
                       account_binding_sha256=binding,request_reset_utc=evidence()["request_reset_utc"],
                       gateway_free_reset_utc=evidence()["gateway_free_reset_utc"],
                       league="ttcup",day=DAY.isoformat(),page=i)
            result=dict(schema="matchstat-shared-quota-v1",receipt_sha256=h.digest(claim),
                        raw_body_sha256="a"*64,quota=dict(limit=50,remaining=left,gateway_free_limit=1000,
                        gateway_free_remaining=gateway,observed_utc=(NOW-dt.timedelta(seconds=1)).isoformat()))
            paths.append(path)
            obj[path.relative_to(STATE)]=claim
            obj[q.SHARED/"results"/leaf]=result
            obj[h.page_path("ttcup",DAY,i)]=dict(raw_body_sha256="a"*64)
        return paths,obj

    def test_same_provider_window_50_attempts_cannot_replenish(self):
        paths,obj=self.prior_claims(50)
        p=q.account_proof(evidence(request_remaining=50),ALIAS,KEY,NOW)
        writer=Mock()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=paths),patch.object(Path,"is_file",return_value=True),patch.object(h,"file_obj",side_effect=lambda root,path:obj[path]):
            ledger=q.Ledger(STATE,writer,p,RUN,lambda:NOW)
            self.assertEqual(ledger.remaining,0)
            with self.assertRaisesRegex(h.Stop,"shared_budget_stop"): ledger.reserve("ttcup",DAY,51)
        writer.write.assert_not_called()

    def test_independent_alias_does_not_reset_shared_gateway_or_reuse_account(self):
        paths,obj=self.prior_claims(1,left=1,gateway=10)
        other=h.KEYS[1]
        e=evidence(alias=other,credential_identity=q.fp("other"),request_remaining=50,account_binding_sha256="c"*64)
        p=q.account_proof(e,other,"other",NOW)
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=paths),patch.object(Path,"is_file",return_value=True),patch.object(h,"file_obj",side_effect=lambda root,path:obj[path]):
            ledger=q.Ledger(STATE,Mock(),p,RUN,lambda:NOW)
            self.assertEqual(ledger.remaining,50)
            self.assertEqual(ledger.gateway,10)
            forged=q.account_proof(dict(e,account_binding_sha256="b"*64),other,"other",NOW)
            with self.assertRaisesRegex(h.Stop,"account_alias_binding_changed"):
                q.Ledger(STATE,Mock(),forged,RUN,lambda:NOW)

    def test_failed_shared_cas_reservation_never_contacts_provider(self):
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        writer=Mock();writer.write.side_effect=h.Stop("private_state_advanced")
        f=Mock()
        def history(root,w,league,start,end,limit,accounts,fetcher,clock,first_call_only):
            fetcher(league,start,1,KEY)
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[]),patch.object(h,"collect",side_effect=history):
            with self.assertRaisesRegex(h.Stop,"private_state_advanced"):
                b.collect(STATE,writer,[DAY],ALIAS,KEY,p,RUN,2,clock=lambda:NOW,fetch=f)
        f.assert_not_called()

    def test_prior_shared_claim_without_result_blocks_all(self):
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        claim=STATE/q.SHARED/"claims"/RUN/"001.json"
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[claim]),patch.object(h,"file_obj",return_value={"schema":"matchstat-shared-quota-v1"}),patch.object(Path,"is_file",return_value=False):
            with self.assertRaisesRegex(h.Stop,"shared_pending_reservation"):
                q.Ledger(STATE,Mock(),p,RUN,lambda:NOW)
    def test_gateway_duplicate_same_header_rejected(self):
        from http.client import HTTPMessage
        hd=HTTPMessage()
        for name,value in headers().items(): hd.add_header(name,value)
        hd.add_header(q.FREE+"remaining","997")
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        with self.assertRaises(h.Stop): q.provider_headers(hd,NOW,p,47,998)

    def test_prior_utc_day_still_counts_same_provider_window(self):
        paths,obj=self.prior_claims(1,left=2)
        result=obj[q.SHARED/"results"/Path("100")/"001.json"]
        result["quota"]["observed_utc"]=(NOW-dt.timedelta(hours=11)).isoformat()
        p=q.account_proof(evidence(request_remaining=50),ALIAS,KEY,NOW)
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=paths),patch.object(Path,"is_file",return_value=True),patch.object(h,"file_obj",side_effect=lambda root,path:obj[path]):
            ledger=q.Ledger(STATE,Mock(),p,RUN,lambda:NOW)
            self.assertEqual(ledger.remaining,2)

    def test_response_without_durable_page_blocks_new_run(self):
        paths,obj=self.prior_claims(1,left=1)
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=paths),patch.object(Path,"is_file",lambda path:"/results/" in str(path)),patch.object(h,"file_obj",side_effect=lambda root,path:obj[path]):
            with self.assertRaisesRegex(h.Stop,"shared_page_unconfirmed"):
                q.Ledger(STATE,Mock(),p,RUN,lambda:NOW)

    def test_detail_usage_bars_bulk(self):
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        with patch.object(Path,"exists",return_value=True):
            with self.assertRaisesRegex(h.Stop,"detail_usage_unreconciled"):
                q.Ledger(STATE,Mock(),p,RUN,lambda:NOW)
    def test_legacy_guard_permanent(self):
        with patch.object(Path,"is_dir",return_value=True),patch.object(Path,"is_symlink",return_value=False),patch.object(Path,"exists",return_value=True):
            self.assertFalse(q.legacy_allowed(STATE))
        with patch.object(Path,"is_dir",return_value=True),patch.object(Path,"is_symlink",return_value=False),patch.object(Path,"exists",return_value=False):
            self.assertTrue(q.legacy_allowed(STATE))
    def test_reserve_and_observe_before_next_request(self):
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        writer=Mock()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[]):
            ledger=q.Ledger(STATE,writer,p,RUN,lambda:NOW)
            leaf,claim=ledger.reserve("ttcup",DAY,1)
            self.assertEqual(writer.write.call_args.args[0],q.SHARED/"claims"/leaf)
            self.assertEqual(claim["remaining_before"],47)
            self.assertEqual(ledger.observe(leaf,claim,headers(),"a"*64),46)
            self.assertEqual(writer.write.call_args.args[0],q.SHARED/"results"/leaf)
            self.assertEqual(ledger.remaining,46)
    def test_plan_excludes_other_existing_dates(self):
        def exists(p): return str(p).endswith("2022-10-08.json.gz")
        with patch.object(b.gzip,"open",return_value=io.StringIO("scheduled_utc\n2022-10-09T10:00:00+00:00\n")),patch.object(Path,"exists",exists):
            self.assertEqual(b.plan(STATE,DAY,DAY+dt.timedelta(days=2)),[DAY])
            with self.assertRaises(h.Stop): b.plan(STATE,DAY,dt.date(2023,1,1))
    def test_entrypoint_dry_run_no_account_or_provider(self):
        with patch("sys.argv",["bulk","--date-from","2022-10-07","--date-to","2022-10-07","--max-calls","2"]),patch.object(b,"proof") as p,patch.object(b,"transport") as f,redirect_stdout(io.StringIO()) as out:
            b.main()
            p.assert_not_called();f.assert_not_called()
            self.assertEqual(json.loads(out.getvalue())["state"],"dry_run")
    def test_wrapper_single_alias_paginates_existing_collector(self):
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        writer=Mock()
        called=[]
        def fetch(league,day,page,key):
            self.assertEqual((league,day,key),("ttcup",DAY,KEY))
            self.assertIn("claims",str(writer.write.call_args.args[0]))
            called.append(page)
            return {},str(page)*64,headers(47-page,998-page)
        def history(root,w,league,start,end,limit,accounts,fetcher,clock,first_call_only):
            self.assertEqual(set(accounts),{ALIAS})
            self.assertEqual(limit,2)
            self.assertEqual((start,end),(DAY,DAY))
            for page in (1,2):
                fetcher(league,start,page,KEY)
            return {"attempted":2,"unique_source_rows":122},"window_complete"
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[]),patch.object(h,"collect",side_effect=history):
            counts,state=b.collect(STATE,writer,[DAY],ALIAS,KEY,p,RUN,2,clock=lambda:NOW,fetch=fetch)
        self.assertEqual(called,[1,2]);self.assertEqual(counts["unique_source_rows"],122)
        self.assertEqual(writer.write.call_count,4)
        self.assertEqual(state,"window_complete")
    def test_quota_failure_stops_without_result_or_fallback(self):
        p=q.account_proof(evidence(),ALIAS,KEY,NOW)
        writer=Mock();f=Mock(side_effect=h.Stop("http_429"))
        def history(root,w,league,start,end,limit,accounts,fetcher,clock,first_call_only):
            fetcher(league,start,1,KEY)
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[]),patch.object(h,"collect",side_effect=history):
            with self.assertRaisesRegex(h.Stop,"http_429"):
                b.collect(STATE,writer,[DAY],ALIAS,KEY,p,RUN,2,clock=lambda:NOW,fetch=f)
        self.assertEqual(f.call_count,1);self.assertEqual(writer.write.call_count,1)
    def test_existing_workflows_shared_guard_and_no_detail_bypass(self):
        for name in ("sportsapi365-history.yml","sportsapi365-manual.yml"):
            self.assertIn("python sportsapi365_shared_quota.py state",Path(".github/workflows",name).read_text())
        detail=Path(".github/workflows/sportsapi365-details-pilot.yml")
        if detail.exists():
            # When #27 rebases, it must explicitly join the shared guard before live activation.
            source=detail.read_text()+Path("sportsapi365_details_pilot.py").read_text()
            self.assertTrue("sportsapi365_shared_quota.py state" in source or "legacy_allowed(" in source or
                            all(x in source for x in ("q.Ledger", "reserve_detail(", "observe_detail(", "ttbt-sportsapi365-history")),
                            "detail must honour shared reservation before provider calls")

if __name__=="__main__":
    unittest.main()
