import datetime as dt
import hashlib
import io
import json
from urllib.error import HTTPError
import unittest
from pathlib import Path
import subprocess
import os
from unittest.mock import patch
import ttbt_recodex_history as r

NOW=dt.datetime(2027,1,1,8,tzinfo=r.UTC)
EXP=NOW+dt.timedelta(hours=11)
ALIAS="RAPIDAPI_KEY_D"
KEY="synthetic-key"

def evidence(alias=ALIAS, remaining=46, **kw):
    d=dict(provider=r.HOST, alias=alias, credential_sha256=hashlib.sha256(KEY.encode()).hexdigest(),
           principal="synthetic-app",plan="Basic",free_hard_limit_verified=True,free_no_overage=True,all_billable_caps_verified=True,limit=50,
           gateway_limit=500000,gateway_remaining=499999,gateway_reset=(NOW+dt.timedelta(days=2)).isoformat(),
           remaining=remaining,checked_at=NOW.isoformat(),expires_at=EXP.isoformat())
    d.update(kw)
    return d

def event(uid=11, date="2023-01-15", league="Czech Liga Pro"):
    return dict(id=uid,startTimestamp=int(dt.datetime.fromisoformat(date+"T10:00:00+00:00").timestamp()),
                tournament=dict(name=league,category=dict(id=1369,name="Czech Republic")),
                status=dict(type="finished"),homeTeam=dict(id=1,name="Example A"),awayTeam=dict(id=2,name="Example B"),
                homeScore=dict(current=3,period1=11,period2=13,period3=11),
                awayScore=dict(current=0,period1=6,period2=11,period3=9))

class Collector(unittest.TestCase):
    def test_strict_scope_and_points(self):
        e=event()
        self.assertEqual(r.validated(e,"2023-01-15")[6:9],[[3,0],[[11,6],[13,11],[11,9]],[1,2]])
        self.assertIsNone(r.validated(e,"2023-01-16"))
        self.assertIsNone(r.validated(event(12,league="Other"),"2023-01-15"))
        e["awayScore"]["period1"]=10
        with self.assertRaises(ValueError): r.validated(e,"2023-01-15")
    def test_workflow_requires_explicit_owner_phrase_exact_sha(self):
        workflow=Path(".github/workflows/recodex-history.yml").read_text()
        self.assertIn("vars.TTBT_RECODEX_HISTORY_ENABLED == 'on'",workflow)
        self.assertIn("inputs.approved_main_sha == github.sha",workflow)
        self.assertIn("inputs.owner_approval == 'OWNER_APPROVED_RECODEX_HISTORY_SIX_ROLE'",workflow)
        block=workflow.split("- name: Validate owner approval, exact main, selected alias and cap",1)[1]
        shell=block.split("run: |",1)[1].split("      - name:",1)[0].strip()
        shell=shell.replace("source scripts/quiet.sh","set -e")
        prefix='git() { echo "$CHECKOUT_SHA"; }' + chr(10)
        sha="a"*40
        env=dict(os.environ,APPROVED_MAIN_SHA=sha,GITHUB_SHA=sha,CHECKOUT_SHA=sha,
                 OWNER_APPROVAL="OWNER_APPROVED_RECODEX_HISTORY_SIX_ROLE",KEY_ALIAS=ALIAS,MAX_CALLS="1",ALLOCATION_SHA256="f"*64)
        for changed, expected in (({},0),({"APPROVED_MAIN_SHA":"a"*39},1),
                                 ({"GITHUB_SHA":"b"*40},1),({"CHECKOUT_SHA":"b"*40},1),
                                 ({"OWNER_APPROVAL":"no"},1),({"KEY_ALIAS":"RAPIDAPI_KEY"},2),({"KEY_ALIAS":"RAPIDAPI_KEY_B"},2),({"KEY_ALIAS":"RAPIDAPI_KEY_BT"},2)):
            result=subprocess.run(["bash","-c",prefix+shell],env=dict(env,**changed),capture_output=True)
            self.assertEqual(result.returncode,expected)
    def test_native_category_id_is_mandatory(self):
        for bad in (None, "1369", 1713, True):
            e=event()
            e["tournament"]["category"]["id"]=bad
            rows, counts=r.normalize([e],"2023-01-15")
            self.assertEqual(rows,[])
            self.assertEqual(counts["held"],1)
    def test_extra_period_and_self_identity(self):
        e=event()
        e["homeScore"]["period5"]=11
        with self.assertRaises(ValueError): r.validated(e,"2023-01-15")
        e=event()
        e["awayTeam"]["id"]=1
        with self.assertRaises(ValueError): r.validated(e,"2023-01-15")
    def test_native_duplicate_conflict_held(self):
        a,b=event(),event()
        b["homeTeam"]["id"]=99
        rows,counts=r.normalize([a,b,event(12),event(12),event(13,date="2023-01-16")],"2023-01-15")
        self.assertEqual([x[0] for x in rows],[12])
        self.assertEqual(counts["conflict_ids"],1)
        self.assertEqual(counts["excluded"],1)
    def test_invalid_duplicate_is_held(self):
        a,b=event(),event()
        b["awayScore"]["period1"]=10
        self.assertEqual(r.normalize([a,b],"2023-01-15")[0],[])
    def test_plan_excludes_either_existing_source_date(self):
        def csv_file(path,*a,**kw):
            return io.StringIO("scheduled_utc\n2023-01-02T10:00:00+00:00\n" if 'czech-liga-pro' in str(path)
                               else "scheduled_utc\n2023-01-03T10:00:00+00:00\n")
        def exists(p):
            return str(p).endswith("2023-01-04.json.gz") or str(p).endswith("2023-01-05.json.gz")
        with patch.object(r.gzip,"open",side_effect=csv_file), patch.object(Path,"exists",exists):
            self.assertEqual(r.plan(Path("state"),dt.date(2023,1,1),dt.date(2023,1,6)),["2023-01-01","2023-01-06"])
            with self.assertRaises(ValueError): r.plan(Path("state"),dt.date(2023,1,1),dt.date(2023,2,7))
    def test_quota_requires_exact_binding_and_daily_hard_stop(self):
        for p in (evidence(plan="Pro"), evidence(limit=100), evidence(free_hard_limit_verified=False),
                  evidence(credential_sha256="wrong"),evidence(remaining=51)):
            with self.assertRaises(ValueError): r.proof(p,ALIAS,KEY,NOW)
    def test_reservation_pending_blocks_even_after_utc_rollover(self):
        p=evidence()
        late=NOW.replace(hour=23)
        expiry=late+dt.timedelta(hours=6)
        p=evidence(checked_at=late.isoformat(),expires_at=expiry.isoformat())
        q=r.reserve_record({},p,ALIAS,KEY,late,["2023-01-01"],"1")
        self.assertEqual(q["accounts"][ALIAS]["remaining"],45)
        with self.assertRaises(ValueError): r.reserve_record(q,p,ALIAS,KEY,late+dt.timedelta(hours=2),["2023-01-02"],"2")
    def test_reset_requires_new_evidence(self):
        p=evidence()
        q=r.reserve_record({},p,ALIAS,KEY,NOW,["2023-01-01"],"1")
        next_time=EXP+dt.timedelta(seconds=1)
        with self.assertRaises(ValueError): r.reserve_record(q,p,ALIAS,KEY,next_time,["2023-01-02"],"2")
        p=evidence(checked_at=next_time.isoformat(),expires_at=(next_time+dt.timedelta(hours=23)).isoformat(),remaining=50)
        with self.assertRaises(ValueError): r.reserve_record(q,p,ALIAS,KEY,next_time,["2023-01-02"],"2")
        q["accounts"][ALIAS]["pending"]=False
        new=r.reserve_record(q,p,ALIAS,KEY,next_time,["2023-01-02"],"2")
        self.assertEqual(new["accounts"][ALIAS]["remaining"],49)
    def test_unused_reservation_not_refunded_and_alias_duplicate_blocked(self):
        p=evidence()
        q=r.reserve_record({},p,ALIAS,KEY,NOW,["2023-01-01","2023-01-02"],"1")
        q["accounts"][ALIAS]["pending"]=False
        with self.assertRaises(ValueError): r.reserve_record(q,evidence(alias="RAPIDAPI_KEY_B"),"RAPIDAPI_KEY_B",KEY,NOW,["2023-01-03"],"2")
        new=r.reserve_record(q,p,ALIAS,KEY,NOW,["2023-01-03"],"3")
        self.assertEqual(new["accounts"][ALIAS]["remaining"],43)
    def test_header_budget_and_reset_fail_closed(self):
        h={"x-ratelimit-requests-limit":"50","x-ratelimit-requests-remaining":"45","x-ratelimit-requests-reset":"39600"}
        self.assertEqual(r.quotas(h,NOW,EXP,45),45)
        for changes in ({"x-ratelimit-requests-limit":"51"},{"x-ratelimit-requests-remaining":"46"},
                        {"x-ratelimit-requests-reset":"0"},{"x-ratelimit-requests-reset":"2600"},
                        {"x-ratelimit-requests-limit":None}):
            with self.assertRaises(ValueError): r.quotas(dict(h,**changes),NOW,EXP,45)
    def test_live_aliases_cannot_reserve_history(self):
        self.assertEqual(len(r.ALIASES),6)
        for a in r.LIVE_ALIASES:
            with self.assertRaises(ValueError): r.proof(evidence(alias=a),a,KEY,NOW)
    def test_exact_all_nine_allocation_and_no_cross_role(self):
        rows=[dict(alias=a,role="live" if a in r.LIVE_ALIASES else "history",
                   credential_sha256=hashlib.sha256(("synthetic-"+a).encode()).hexdigest(),
                   principal="acct-"+a,free_no_overage=True,free_hard_limit_verified=True,limit=50,
                   all_billable_caps_verified=True,independent_account_verified=True) for a in r.ALL_ALIASES]
        def call(rows, selected, envextra=None):
            raw=json.dumps(dict(schema="recodex-role-allocation-v1",provider=r.HOST,approved_main_sha="a"*40,
                      consumer_exclusion_verified=True,accounts=rows)).encode()
            env=dict(ALLOCATION_SHA256=hashlib.sha256(raw).hexdigest(),GITHUB_SHA="a"*40,**(envextra or {}))
            with patch.object(Path,"read_bytes",return_value=raw),patch.object(Path,"glob",return_value=[]):
                return r.allocation_guard(Path("state"),env,selected)
        self.assertEqual(len(call(rows,{ALIAS:"synthetic-"+ALIAS})),9)
        for a in r.LIVE_ALIASES:
            with self.assertRaises(ValueError):call(rows,{a:"synthetic-"+a})
        bad=[dict(x) for x in rows];bad[3]["principal"]=bad[0]["principal"]
        with self.assertRaises(ValueError):call(bad,{ALIAS:"synthetic-"+ALIAS})
        with self.assertRaises(ValueError):call(rows,{ALIAS:"synthetic-"+ALIAS},{"TTBT_SOURCE_RUNNER_ENABLED":"on"})
    def test_gateway_shared_budget_and_headers(self):
        p=evidence(gateway_remaining=2)
        q=r.reserve_record({},p,ALIAS,KEY,NOW,["2023-01-01","2023-01-02"],"1")
        q["accounts"][ALIAS]["pending"]=False
        with self.assertRaises(ValueError): r.reserve_record(q,p,ALIAS,KEY,NOW,["2023-01-03"],"2")
        h={"x-ratelimit-rapid-free-plans-hard-limit-limit":"500000","x-ratelimit-rapid-free-plans-hard-limit-remaining":"499998","x-ratelimit-rapid-free-plans-hard-limit-reset":"7200"}
        self.assertEqual(r.gateway_headers(h,NOW,500000,NOW+dt.timedelta(hours=2),499998),499998)
        with self.assertRaises(ValueError): r.gateway_headers(dict(h,**{"x-rate-limit-rapid-free-plans-hard-limit-limit":"600000"}),NOW,500000,NOW+dt.timedelta(hours=2),499998)
    def test_insufficient_reserved_quota(self):
        with self.assertRaises(ValueError): r.reserve_record({},evidence(remaining=1),ALIAS,KEY,NOW,["2023-01-01","2023-01-02"],"1")

    def test_collection_stops_immediately_on_429_and_keeps_reservation(self):
        class Denied:
            def __init__(self): self.calls=0
            def open(self, request, timeout):
                self.calls+=1
                raise HTTPError(request.full_url,429,"limit",{},None)
        d=Denied()
        p=evidence()
        q=r.reserve_record({},p,ALIAS,KEY,NOW,["2023-01-01","2023-01-02"],"1")
        with patch.object(r,"plan",return_value=["2023-01-01","2023-01-02"]), patch.object(Path,"glob",return_value=[]), patch.object(r,"write") as w:
            rc=r.collect(Path("state"),ALIAS,KEY,p,q,"1",opener=d,clock=lambda:NOW,pause=lambda _:None)
            self.assertEqual(rc,1)
            self.assertEqual(d.calls,1)
            self.assertTrue(q["accounts"][ALIAS]["pending"])
            self.assertEqual(w.call_args.args[1]["http_status"],429)
    def test_no_call_without_reservation_or_new_overlap(self):
        p=evidence()
        q=r.reserve_record({},p,ALIAS,KEY,NOW,["2023-01-01"],"1")
        with patch.object(r,"plan",return_value=[]), patch.object(r,"fetch") as f:
            with self.assertRaises(ValueError): r.collect(Path("state"),ALIAS,KEY,p,q,"1",clock=lambda:NOW)
            f.assert_not_called()
        with patch.object(r,"fetch") as f:
            with self.assertRaises(ValueError): r.collect(Path("state"),ALIAS,KEY,p,q,"other",clock=lambda:NOW)
            f.assert_not_called()
    def test_valid_collection_only_source_archive(self):
        p=evidence()
        q=r.reserve_record({},p,ALIAS,KEY,NOW,["2023-01-15"],"1")
        class File(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self,*args): return False
        saved=File()
        with patch.object(r,"plan",return_value=["2023-01-15"]), patch.object(Path,"glob",return_value=[]), patch.object(Path,"mkdir"), patch.object(Path,"open",return_value=saved), patch.object(r,"fetch",return_value=([event()],45,499998)) as f, patch.object(r,"write") as w:
            rc=r.collect(Path("state"),ALIAS,KEY,p,q,"1",opener=object(),clock=lambda:NOW,pause=lambda _:None)
            self.assertEqual(rc,0)
            self.assertFalse(q["accounts"][ALIAS]["pending"])
            self.assertEqual(f.call_count,1)
            payload=json.loads(r.gzip.decompress(saved.getvalue()))
            self.assertIs(payload["canonical_ready"],False)
            self.assertEqual(payload["rows"][0][0],11)
            self.assertEqual(w.call_args.args[1]["rows"],1)

if __name__=="__main__":
    unittest.main()
