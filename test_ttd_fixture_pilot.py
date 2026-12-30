"""Integration-style synthetic tests: real Git CAS against LOCAL bare remote, fake HTTP opener."""
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, parse_qs

import ttbt_specialist_sources as S
import ttbt_ttd_fixture_pilot as P

NOW=datetime(2026,12,30,17,0,tzinfo=timezone.utc)
KEY="lbd_"+"x"*43
ENV={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
     "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1","GITHUB_RUN_ID":"123",
     "SPORT_SPLIT_ENABLED":"on","TTBT_TTD_FIXTURE_PILOT_ENABLED":"on",
     "DATA_REPO":"BackstageTalks/TTBT","CONFIRMED_REMAINING":"100","CONFIRM_FREE":"true"}


def account(rows=None):
    return {"data":{"requests":rows or []},"meta":{"sandbox":False,"limit":50}}


def row(i,date="2026-12-30",league="czech",hour="19"):
    return {"id":f"mk_{i:016x}","league":league,"league_name":P.LEAGUES[league],
            "kickoff":f"{date}T{hour}:00:00Z","trading_day":date,"status":"scheduled",
            "home_id":f"pk_{i*2:012x}","away_id":f"pk_{i*2+1:012x}",
            "home_name":"Must not persist name","away_name":"Also private",
            "irrelevant":{"price":9.99},"updated_at":"2026-12-30T16:59:00Z",
            "listed_late":False,"duplicate_of":None}


def page(day,rows,page_no=1,total=None):
    return {"data":{"days":[day],"matches":rows},"meta":{
        "total":len(rows) if total is None else total,"page":page_no,
        "perPage":500,"leagues":sorted(P.LEAGUES)}}


class Response(BytesIO):
    def __init__(self,value,raw=None):
        super().__init__(raw if raw is not None else json.dumps(value).encode())
        self.headers={}


class Opener:
    def __init__(self,*responses):
        self.responses=list(responses);self.requests=[]
    def open(self,request,timeout):
        self.requests.append((request,timeout))
        require=self.responses.pop(0)
        if isinstance(require,Exception): raise require
        return require if isinstance(require,Response) else Response(require)


def http(code):
    return HTTPError("https://synthetic.invalid",code,"Private body",{},None)


class Integration(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.base=Path(self.temp.name)
        self.work=self.base/"work";self.work.mkdir()
        (self.work/"scripts").mkdir()
        self.state=self.work/"state";self.remote=self.base/"origin.git"
        self.patcher=patch.dict(os.environ,ENV,clear=True); self.patcher.start()
        self.git("init","--bare",str(self.remote),cwd=self.base)
        self.git("init",str(self.state),cwd=self.base)
        self.git("config","user.name","Synthetic test",cwd=self.state)
        self.git("config","user.email","fixture@example.invalid",cwd=self.state)
        (self.state/"history.json").write_text("{}",encoding="utf-8")
        self.git("add","history.json",cwd=self.state)
        self.git("commit","-m","Baseline",cwd=self.state)
        self.baseline=self.git("rev-parse","HEAD",cwd=self.state).strip()
        self.git("remote","add","origin",str(self.remote),cwd=self.state)
        self.git("push","origin","HEAD:ttbt-state",cwd=self.state)
        self.git("fetch","origin","refs/heads/ttbt-state",cwd=self.state)
        # Exact new save script, test-only substitute for token-protected helper:
        # only local bare remote, no HTTP/network.
        shutil.copyfile(Path(__file__).parent/"scripts/save-ttd-fixture-pilot.sh",
                        self.work/"scripts/save-ttd-fixture-pilot.sh")
        (self.work/"scripts/private-git.sh").write_text("#!/bin/bash\nset -eu\ncase \"$1\" in fetch|push) ;; *) exit 2;; esac\ngit \"$@\" >/dev/null 2>&1\n")

    def tearDown(self):
        self.patcher.stop(); self.temp.cleanup()

    def git(self,*args,cwd):
        return subprocess.check_output(["git",*args],cwd=cwd,stderr=subprocess.DEVNULL,text=True)

    def save(self,mode,check=True):
        return subprocess.run(["bash","scripts/save-ttd-fixture-pilot.sh",mode],cwd=self.work,
                              capture_output=True,check=check)

    def remotehead(self):
        return self.git("--git-dir",str(self.remote),"rev-parse","refs/heads/ttbt-state",cwd=self.base).strip()

    def reserve(self):
        out=StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(P.main(["reserve"],self.state,lambda:NOW),0)
        self.rel=out.getvalue().strip()
        self.assertEqual(self.rel,"research/specialist-sources/TTD/2026-12-30")
        os.environ["CLAIM_DIR"]=self.rel
        self.save("reserve")
        commit=self.git("rev-parse","HEAD",cwd=self.state).strip()
        self.assertEqual(commit,self.remotehead())
        os.environ["CLAIM_COMMIT"]=commit
        self.claim_path=self.state/self.rel
        return commit

    def fake(self,*responses):
        opener=Opener(*responses)
        self.openers=getattr(self,"openers",[])+[opener]
        def make(source,key,cap,day,now):
            return S.Client(source,key,cap,day,opener=opener,pause=lambda _:None,now=now)
        return opener,make

    def read(self,name):
        return json.loads((self.claim_path/name).read_bytes())

    def collect(self,responses=None,expected=0,now=lambda:NOW):
        if responses is None:
            responses=[account(),page("2026-12-30",[row(1),row(2,league="ttcup"),row(3,league="elite")]),
                       page("2026-12-31",[row(4,date="2026-12-31",league="setka",hour="12")])]
        opener,make=self.fake(*responses)
        os.environ["TTD"]=KEY
        out,err=StringIO(),StringIO()
        with contextlib.redirect_stdout(out),contextlib.redirect_stderr(err):
            self.assertEqual(P.main(["collect"],self.state,now,make),expected)
        del os.environ["TTD"]
        self.assertEqual(out.getvalue(),""); self.assertEqual(err.getvalue(),"")
        return opener

    def test_exact_reserve_collect_verify_complete_cas(self):
        self.reserve()
        o=self.collect()
        self.assertEqual(len(o.requests),3)
        requests=[(urlparse(r.full_url),r) for r,_ in o.requests]
        self.assertEqual([x.path for x,_ in requests],["/v1/account/requests","/v1/matches","/v1/matches"])
        self.assertEqual([parse_qs(x.query) for x,_ in requests][0],{"limit":["50"]})
        for x,r in requests:
            self.assertEqual(x.hostname,"api.tt-lossbeater.com")
            self.assertEqual(r.get_header("X-api-key"),KEY)
        for x,_ in requests[1:]:
            self.assertEqual(set(parse_qs(x.query)),{"day","page","per_page"})
        manifest=self.read("manifest.json")
        self.assertEqual(manifest["coverage"],"NOT_MEASURED")
        self.assertEqual(manifest["calls_attempted"],3)
        self.assertFalse(manifest["actual_24h_lead_proven"])
        snapshot=self.read("snapshot.json")
        self.assertEqual(len(snapshot["rows"]),3)
        self.assertTrue(all(not r["official_identity_verified"] for r in snapshot["rows"]))
        for filename in ["reservation.json","snapshot.json","manifest.json"]:
            data=(self.claim_path/filename).read_text()
            self.assertNotIn(KEY,data)
            self.assertNotIn("Must not persist",data)
            self.assertNotIn("9.99",data)
        self.assertEqual(P.main(["verify"],self.state,lambda:NOW),0)
        self.save("complete")
        self.assertEqual(self.remotehead(),self.git("rev-parse","HEAD",cwd=self.state).strip())
        changed=self.git("diff","--name-only",self.baseline,"HEAD",cwd=self.state).splitlines()
        self.assertEqual(changed,[self.rel+"/manifest.json",self.rel+"/reservation.json",self.rel+"/snapshot.json"])
        self.assertEqual((self.state/"history.json").read_text(),"{}")

    def test_existing_specialist_mutual_exclusion(self):
        self.reserve()
        with patch.dict(os.environ,{"SOURCE":"TTD","TTBT_SPECIALIST_RESEARCH_ENABLED":"on",
                                     "MAX_CALLS":"25"}):
            with self.assertRaises(FileExistsError): S.reserve(self.state,NOW)

    def test_reverse_specialist_mutual_exclusion(self):
        with patch.dict(os.environ,{"SOURCE":"TTD","TTBT_SPECIALIST_RESEARCH_ENABLED":"on",
                                     "MAX_CALLS":"25"}):
            S.reserve(self.state,NOW)
        self.assertEqual(P.main(["reserve"],self.state,lambda:NOW),1)

    def test_missing_durable_proof_before_transport(self):
        self.reserve()
        os.environ["CLAIM_COMMIT"]="0"*40
        opener=self.collect(expected=1)
        self.assertEqual(len(opener.requests),0)
        self.assertFalse((self.claim_path/"snapshot.json").exists())

    def test_modified_receipt_before_transport(self):
        self.reserve()
        p=self.claim_path/"reservation.json"
        c=json.loads(p.read_bytes()); c["confirmed_remaining"]=99
        p.write_text(json.dumps(c))
        self.assertEqual(len(self.collect(expected=1).requests),0)

    def test_utc_rollover_before_transport(self):
        self.reserve()
        self.assertEqual(len(self.collect(expected=1,now=lambda:NOW+timedelta(days=1)).requests),0)

    def test_separate_gate_and_explicit_free_proof(self):
        os.environ["TTBT_TTD_FIXTURE_PILOT_ENABLED"]="off"
        self.assertEqual(P.main(["reserve"],self.state,lambda:NOW),1)
        os.environ["TTBT_TTD_FIXTURE_PILOT_ENABLED"]="on"
        os.environ["CONFIRM_FREE"]="false"
        self.assertEqual(P.main(["reserve"],self.state,lambda:NOW),1)
        self.assertEqual(self.remotehead(),self.baseline)

    def test_insufficient_preconfirmed_headroom(self):
        os.environ["CONFIRMED_REMAINING"]="15"
        self.assertEqual(P.main(["reserve"],self.state,lambda:NOW),1)

    def test_failed_account_proof_stops_at_one(self):
        self.reserve()
        o=self.collect([account([{"at":NOW.isoformat()}]*50)],1)
        self.assertEqual(len(o.requests),1)
        self.assertEqual(self.read("manifest.json")["status"],"quota_history_truncated")

    def test_http_401_403_429_no_retry(self):
        for status in [401,403,429]:
            # Individual synthetic transport runs use distinct local state fixtures,
            # preserving immutable one-per-day semantics for each scenario.
            with self.subTest(status=status):
                if status!=401:
                    self.tearDown();self.setUp()
                self.reserve()
                o=self.collect([account(),http(status)],1)
                self.assertEqual(len(o.requests),2)
                self.assertEqual(self.read("manifest.json")["status"],f"http_{status}")
                self.assertEqual(P.main(["verify"],self.state,lambda:NOW),0)
                self.save("complete")

    def test_transport_error_no_retry(self):
        self.reserve()
        o=self.collect([account(),URLError("synthetic private info")],1)
        self.assertEqual(len(o.requests),2)
        self.assertEqual(self.read("manifest.json")["status"],"transport_error")

    def test_credential_echo_fail_closed_no_persist(self):
        self.reserve()
        o=self.collect([account(),Response({},raw=KEY.encode())],1)
        self.assertEqual(len(o.requests),2)
        self.assertEqual(self.read("manifest.json")["status"],"credential_echo")
        self.assertNotIn(KEY,(self.claim_path/"manifest.json").read_text())

    def test_incomplete_pagination_if_six_attempts_exhausted(self):
        self.reserve()
        d1,d2="2026-12-30","2026-12-31"
        a=[row(i) for i in range(1,1002)]
        b=[row(i,d2,hour="12") for i in range(1002,2003)]
        o=self.collect([account(),page(d1,a[:500],1,1001),page(d1,a[500:1000],2,1001),
               page(d1,a[1000:],3,1001),page(d2,b[:500],1,1001),
               page(d2,b[500:1000],2,1001),page(d2,b[1000:],3,1001)],1)
        m=self.read("manifest.json")
        self.assertEqual(len(o.requests),6)
        self.assertEqual(m["calls_attempted"],6)
        self.assertEqual(m["status"],"local_cap")
        self.assertTrue(m["provider_days"][d1]["complete"])
        self.assertFalse(m["provider_days"][d2]["complete"])
        self.assertEqual(m["coverage"],"NOT_MEASURED")
        self.assertEqual(P.main(["verify"],self.state,lambda:NOW),0)

    def test_complete_exact_six_attempts(self):
        self.reserve()
        d1,d2="2026-12-30","2026-12-31"
        a=[row(i) for i in range(1,1002)]
        b=[row(i,d2,hour="12") for i in range(1002,1503)]
        o=self.collect([account(),page(d1,a[:500],1,1001),page(d1,a[500:1000],2,1001),
               page(d1,a[1000:],3,1001),page(d2,b[:500],1,501),page(d2,b[500:],2,501)])
        self.assertEqual(len(o.requests),6)
        self.assertTrue(all(x["complete"] for x in self.read("manifest.json")["provider_days"].values()))

    def test_partial_page_stops(self):
        self.reserve()
        o=self.collect([account(),page("2026-12-30",[row(1)],total=2)],1)
        self.assertEqual(len(o.requests),2)
        self.assertEqual(self.read("manifest.json")["status"],"pagination_length_mismatch")

    def test_total_changes_after_first_page(self):
        self.reserve();d="2026-12-30"
        rs=[row(i) for i in range(1,501)]
        self.collect([account(),page(d,rs,1,501),page(d,[row(501)],2,502)],1)
        self.assertEqual(self.read("manifest.json")["status"],"pagination_total_changed")

    def test_duplicate_match_across_pages_stops(self):
        self.reserve();d="2026-12-30"
        rs=[row(i) for i in range(1,501)]
        self.collect([account(),page(d,rs,1,501),page(d,[row(1)],2,501)],1)
        self.assertEqual(self.read("manifest.json")["status"],"duplicate_page_identity")

    def test_league_scope_incomplete_stops(self):
        self.reserve()
        p=page("2026-12-30",[row(1)])
        p["meta"]["leagues"].remove("setka")
        self.collect([account(),p],1)
        self.assertEqual(self.read("manifest.json")["status"],"league_scope_unverified")

    def test_cancelled_duplicate_late_excluded_active(self):
        self.reserve()
        a,b,c=row(1),row(2,league="ttcup"),row(3,league="setka")
        a["status"]="cancelled";b["duplicate_of"]="mk_000000000000dead";c["listed_late"]=True
        self.collect([account(),page("2026-12-30",[a,b,c]),page("2026-12-31",[])])
        self.assertTrue(all(x["active_future"]==0 for x in self.read("manifest.json")["league_counts"].values()))

    def test_actual_match_updated_after_reservation_before_response_valid(self):
        self.reserve()
        a=row(1);a["updated_at"]="2026-12-30T17:00:01Z"
        self.collect([account(),page("2026-12-30",[a]),page("2026-12-31",[])],
                     now=lambda:NOW+timedelta(seconds=2))
        r=self.read("snapshot.json")["rows"][0]
        self.assertEqual(r["observed_utc"],"2026-12-30T17:00:02+00:00")

    def test_private_token_never_in_provider_step(self):
        self.reserve();os.environ["SPORT_DATA_TOKEN"]="synthetic-only"
        o=self.collect(expected=1)
        self.assertEqual(len(o.requests),0)
        self.assertEqual(self.read("manifest.json")["calls_attempted"],0)

    def test_tampered_snapshot_hash_refused(self):
        self.reserve();self.collect()
        p=self.claim_path/"snapshot.json";p.write_text(p.read_text()+" ")
        self.assertEqual(P.main(["verify"],self.state,lambda:NOW),1)

    def test_prior_same_claim_not_recollected(self):
        self.reserve();self.collect()
        self.assertEqual(len(self.collect(expected=1).requests),0)

    def test_concurrent_state_change_prevents_complete_push(self):
        self.reserve();self.collect()
        other=self.base/"other"
        self.git("clone","-b","ttbt-state",str(self.remote),str(other),cwd=self.base)
        self.git("config","user.name","Synthetic other",cwd=other)
        self.git("config","user.email","other@example.invalid",cwd=other)
        (other/"unrelated.json").write_text("{}")
        self.git("add","unrelated.json",cwd=other)
        self.git("commit","-m","Other writer",cwd=other)
        self.git("push","origin","HEAD:ttbt-state",cwd=other)
        new=self.remotehead()
        self.assertNotEqual(new,os.environ["CLAIM_COMMIT"])
        self.assertNotEqual(self.save("complete",check=False).returncode,0)
        self.assertEqual(self.remotehead(),new)

    def test_workflow_manual_separate_gate_no_runtime_modification(self):
        text=(Path(__file__).parent/".github/workflows/ttd-fixture-pilot.yml").read_text()
        self.assertIn("workflow_dispatch:",text)
        self.assertNotIn("schedule:",text)
        self.assertNotIn("workflow_run:",text)
        self.assertIn("TTBT_TTD_FIXTURE_PILOT_ENABLED == 'on'",text)
        self.assertEqual(text.count("secrets.TTD"),1)
        self.assertNotIn("ttbt_daily",text)
        self.assertNotIn("ttbt_display",text)
        self.assertIn("cancel-in-progress: false",text)
        self.assertNotIn("upload-artifact",text)

    def test_plan_proves_utc_boundary_no_git_or_secret(self):
        out=StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(P.main(["plan"],Path("/nonexistent"),lambda:NOW),0)
        p=json.loads(out.getvalue())
        self.assertEqual(p["max_calls_including_account"],6)
        self.assertEqual(p["provider_days"],["2026-12-30","2026-12-31"])
        self.assertEqual(p["window_start_local"],"2026-12-30T18:00:00+01:00")
        self.assertEqual(P.plan(datetime(2026,12,31,6,tzinfo=timezone.utc)),["2026-12-31"])

if __name__=="__main__":
    unittest.main()
