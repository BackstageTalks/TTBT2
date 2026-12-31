"""Offline-only. Synthetic native IDs, credentials, provider proof and statistics."""
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch,Mock
import sportsapi365_details_pilot as m
import sportsapi365_details_stats as s
import sportsapi365_history as h
import test_sportsapi365_history as old
from sportsapi365_details_guard import detail_claim_present,CLAIMS,DETAIL_PREFIX

NOW=dt.datetime(2026,12,29,12,tzinfo=m.UTC)
DAY=NOW.date()
ALIAS=m.ALIASES[0]
KEY="invented-synthetic-key"
POINTS=[[11,9],[12,10],[11,7]]

def pool(n):
    return [{"provider_id":1000+i,"canonical_id":f"official-elite-archive:{i}",
             "provider_tournament_id":57948020,"day":f"2026-10-{17+i%3}",
             "exact_match":True,"points":copy.deepcopy(POINTS)} for i in range(n)]
def scope():
    return {**{k:v for k,v in os.environ.items() if k not in m.ALIASES},
            "GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
            "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1",
            "DATA_REPO":"BackstageTalks/TTBT","SPORT_SPLIT_ENABLED":"on",
            "TTBT_SPORTSAPI365_DETAILS_ENABLED":"on","DETAILS_CONFIRM":"true",
            "GITHUB_SHA":"1"*40,"TTBT_SPORTSAPI365_DETAILS_OWNER_APPROVED_SHA":"1"*40,
            "DETAILS_ALIAS":ALIAS,"DETAILS_SCOPE_KEY":KEY,"SPORT_DATA_TOKEN":"invented-token"}
def proof(**kwargs):
    usage=dict.fromkeys(m.ALIASES,0);usage[ALIAS]=1
    d={"schema":"verified-provider-proof-v1","host":m.HOST,"alias":ALIAS,
        "credential_identity":m.fp(KEY),"provider_account_verified":True,
        "free_no_overage":True,"hard_request_stop":True,"no_bandwidth_overage":True,
        "account_binding_sha256":"a"*64,"observed_utc":NOW.isoformat(),
        "request_reset_utc":(NOW+dt.timedelta(hours=8)).isoformat(),
        "monthly_reset_utc":(NOW+dt.timedelta(days=2)).isoformat(),
        "utc_usage_all_aliases":usage,"request_limit":50,"request_remaining":49,
        "monthly_limit":1000,"monthly_remaining":999,"proof_receipts":["b"*64]}
    d.update(kwargs)
    return d

def headers(r=48,monthly=998):
    return {"x-ratelimit-requests-limit":"50","x-ratelimit-requests-remaining":str(r),
            "x-ratelimit-requests-reset":"28800",m.FREE_PREFIX+"limit":"1000",
            m.FREE_PREFIX+"remaining":str(monthly),m.FREE_PREFIX+"reset":"172800"}
def accuracy(key,w,t):
    return {"key":key,"homeValue":w[0],"awayValue":w[1],
            "homeTotal":t[0],"awayTotal":t[1],
            "homePercentage":round(100*w[0]/t[0],1),"awayPercentage":round(100*w[1]/t[1],1)}
def body(points=POINTS):
    def group(period, z):
        return {"period":period,"groups":[{"groupName":"Points","statisticsItems":[accuracy(s.SERVE,z[:2],z[2:4]),accuracy(s.RETURN,z[4:6],z[6:])]}]}
    sets=[];out=[]
    for period,(a,b) in zip(s.PERIODS,points):
        n=a+b;st=[n//2,n-n//2]
        sw0=max(0,a-st[1]);rw0=a-sw0;sw1=st[1]-rw0;rw1=st[0]-sw0
        row=[sw0,sw1,*st,rw0,rw1,*st[::-1]]
        sets.append(row);out.append(group(period,row))
    out.append(group("ALL",list(map(sum,zip(*sets)))))
    return {"statistics":out,"inconsistencies":[],"unusableFields":[],"recalculated":[]}

class Writer(old.Writer):
    """Injected writer stand-in; exact Git CAS tested separately below."""
    def write(self,path,obj):
        super().write(path,obj)
        self.assert_private_path(path)
    @staticmethod
    def assert_private_path(path):
        assert path.is_relative_to(DETAIL_PREFIX) or path.is_relative_to(h.PREFIX)

class PilotTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.writer=Writer(self.root)
    def run_pilot(self,fetcher=None,proof_data=None,max_calls=30,writer=None,clock=lambda:NOW):
        return m.pilot(self.root,writer or self.writer,pool(50),alias=ALIAS,key=KEY,max_calls=max_calls,
                       proof_resolver=lambda *_:proof_data if proof_data is not None else proof(),
                       fetcher=fetcher or (lambda *a:(200,headers(),body())),clock=clock)
    def test_previous_day_interrupted_claim_excluded(self):
        day=(DAY-dt.timedelta(days=1)).isoformat()
        path=self.root/CLAIMS/day/"claim-001.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(s.canonical({"schema":m.SCHEMA,"provider_id":1000,"utc_day":day}))
        self.assertEqual(m.unclaimed_candidates(self.root,pool(3)),pool(3)[1:])
        path.write_text("{}")
        with self.assertRaisesRegex(m.Stop,"invalid_claim_history"):
            self.run_pilot()

    def test_exact_29_plus_one_proof_30(self):
        calls=[]
        def fetch(mid,key):
            self.assertEqual(key,KEY)
            self.assertTrue(detail_claim_present(self.root,DAY))
            paths=[x for x in self.writer.paths if x.is_relative_to(CLAIMS)]
            self.assertEqual(len(paths),len(calls)+1)
            claim=json.loads((self.root/paths[-1]).read_bytes())
            self.assertEqual(claim["provider_id"],mid)
            calls.append(mid)
            return 200,headers(49-len(calls),999-len(calls)),body()
        r=self.run_pilot(fetch)
        self.assertEqual(len(calls),29);self.assertEqual(len(set(calls)),29)
        self.assertEqual(r["attempts_including_proof"],30)
        self.assertEqual(r["counts"]["eligible_matches"],29)
        for key in ("service_won_sides","service_total_sides","return_won_sides","return_total_sides"):
            self.assertEqual(r["counts"][key],174)
        self.assertEqual(r["counts"]["new_independent_set_counts"],174)
        self.assertEqual(len(self.writer.paths),58)
        recorded=json.loads((self.root/self.writer.paths[-1]).read_bytes())
        self.assertEqual(set(recorded),{"schema","receipt_sha256","ordinal","remaining","monthly_remaining","counts","canonical_ready"})
        self.assertFalse(recorded["canonical_ready"])
        self.assertNotIn(KEY,json.dumps(r))
    def test_denial_401_403_429_no_retry_or_fallback(self):
        for code in (401,403,429):
            with tempfile.TemporaryDirectory() as d:
                root=Path(d);writer=Writer(root);calls=[]
                def fetch(mid,key):calls.append(key);return code,{},None
                r=m.pilot(root,writer,pool(5),alias=ALIAS,key=KEY,max_calls=30,
                    proof_resolver=lambda *_:proof(),fetcher=fetch,clock=lambda:NOW)
                self.assertEqual(calls,[KEY]);self.assertEqual(r["state"],"http_"+str(code))
                self.assertEqual(len(writer.paths),1)
    def test_missing_header_stops_before_results(self):
        f=Mock(return_value=(200,{},body()))
        r=self.run_pilot(f)
        self.assertEqual(f.call_count,1);self.assertEqual(r["state"],"unknown_or_changed_quota_header")
        self.assertEqual(len(self.writer.paths),1)
        self.assertEqual(r["counts"],{})
    def test_monthly_proof_header_missing(self):
        hd=headers();del hd[m.FREE_PREFIX+"remaining"]
        f=Mock(return_value=(200,hd,body()))
        r=self.run_pilot(f);self.assertEqual(f.call_count,1)
        self.assertEqual(r["state"],"unknown_quota_header")
    def test_wrong_reset(self):
        hd=headers();hd["x-ratelimit-requests-reset"]="1"
        f=Mock(return_value=(200,hd,body()));r=self.run_pilot(f)
        self.assertEqual(f.call_count,1);self.assertEqual(r["state"],"unknown_or_changed_quota_header")
    def test_non_decreasing_header(self):
        f=Mock(return_value=(200,headers(49),body()))
        r=self.run_pilot(f);self.assertEqual(f.call_count,1)
        self.assertEqual(r["state"],"unknown_or_changed_quota_header")
    def test_provider_flags_no_raw_persist(self):
        b=body();b["inconsistencies"]=[{"private":"not to persist"}]
        r=self.run_pilot(lambda *a:(200,headers(),b),max_calls=2)
        self.assertEqual(r["counts"]["rejected_provider_flagged_inconsistency"],1)
        self.assertNotIn("not to persist",(self.root/self.writer.paths[-1]).read_text())
    def test_no_contact_if_reservation_fails(self):
        writer=Mock();writer.write.side_effect=h.Stop("private_state_advanced");f=Mock()
        r=self.run_pilot(f,writer=writer)
        f.assert_not_called();self.assertEqual(r["state"],"private_state_advanced")
    def test_kill_after_claim_blocks_second_attempt_and_old_collectors(self):
        f=Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):self.run_pilot(f)
        self.assertEqual(f.call_count,1);self.assertTrue(detail_claim_present(self.root,DAY))
        second=Mock()
        with self.assertRaisesRegex(m.Stop,"detail_pilot_reserved_today"):self.run_pilot(second)
        second.assert_not_called()
        with self.assertRaisesRegex(h.Stop,"detail_pilot_reserved_today"):h.Inventory(self.root,DAY)
        self.assertFalse(detail_claim_present(self.root,DAY+dt.timedelta(days=1)))
    def test_utc_boundary_after_claim(self):
        times=iter([NOW,NOW,NOW,NOW+dt.timedelta(days=1)])
        f=Mock();r=self.run_pilot(f,clock=lambda:next(times))
        f.assert_not_called();self.assertEqual(r["state"],"reservation_expired")
        self.assertEqual(len(self.writer.paths),1)
    def test_high_daily_alias_cap(self):
        u=dict.fromkeys(m.ALIASES,0);u[ALIAS]=49
        f=Mock(return_value=(200,headers(0),body()))
        r=self.run_pilot(f,proof_data=proof(utc_usage_all_aliases=u,request_remaining=1))
        self.assertEqual(f.call_count,1);self.assertEqual(r["attempts_including_proof"],2)
    def test_aggregate_cap_449(self):
        u=dict.fromkeys(m.ALIASES,50);u[ALIAS]=49
        f=Mock(return_value=(200,headers(0),body()))
        r=self.run_pilot(f,proof_data=proof(utc_usage_all_aliases=u,request_remaining=1))
        self.assertEqual(f.call_count,1);self.assertEqual(r["attempts_including_proof"],2)
    def test_missing_free_or_bandwidth_proof(self):
        for k in ("free_no_overage","provider_account_verified","hard_request_stop","no_bandwidth_overage"):
            f=Mock()
            with self.assertRaisesRegex(m.Stop,"free_entitlement_unproven"):self.run_pilot(f,proof_data=proof(**{k:False}))
            f.assert_not_called()
    def test_account_identity_ambiguous(self):
        f=Mock()
        with self.assertRaisesRegex(m.Stop,"proof_identity_mismatch"):self.run_pilot(f,proof_data=proof(credential_identity="f"*64))
        f.assert_not_called()
    def test_stale_proof(self):
        f=Mock()
        with self.assertRaisesRegex(m.Stop,"stale_or_ambiguous_proof"):
            self.run_pilot(f,proof_data=proof(observed_utc=(NOW-dt.timedelta(minutes=4)).isoformat()))
        f.assert_not_called()
    def test_missing_shared_usage(self):
        f=Mock()
        with self.assertRaisesRegex(m.Stop,"shared_usage_unproven"):self.run_pilot(f,proof_data=proof(utc_usage_all_aliases={}))
        f.assert_not_called()
    def test_unverified_proof_attempts(self):
        f=Mock()
        with self.assertRaisesRegex(m.Stop,"proof_attempts_unproven"):
            self.run_pilot(f,proof_data=proof(proof_receipts=["x","x"]))
        f.assert_not_called()
    def test_no_free_balance(self):
        for key in ("request_remaining","monthly_remaining"):
            f=Mock()
            with self.assertRaisesRegex(m.Stop,"free_balance_unproven"):self.run_pilot(f,proof_data=proof(**{key:0}))
            f.assert_not_called()
    def test_history_usage_cannot_be_forgotten(self):
        h.collect(self.root,old.Writer(self.root),"elite",old.DAY,old.DAY,1,old.account(secret=KEY),
                  fetcher=lambda *a:(old.payload(),"a"*64,49),clock=old.clock)
        u=dict.fromkeys(m.ALIASES,0)
        f=Mock()
        with self.assertRaisesRegex(m.Stop,"shared_usage_unproven"):
            self.run_pilot(f,proof_data=proof(utc_usage_all_aliases=u,proof_receipts=[]))
        f.assert_not_called()
    def test_history_key_rotation_refused(self):
        h.collect(self.root,old.Writer(self.root),"elite",old.DAY,old.DAY,1,old.account(secret="different-key"),
                  fetcher=lambda *a:(old.payload(),"a"*64,49),clock=old.clock)
        f=Mock()
        with self.assertRaisesRegex(m.Stop,"ambiguous_credential_binding"):self.run_pilot(f)
        f.assert_not_called()
    def test_history_incomplete_refused_before_proof(self):
        p=h.receipt_path(DAY,"elite",old.DAY,1);p=self.root/p;p.parent.mkdir(parents=True)
        p.write_text("{}")
        f=Mock();resolver=Mock()
        with self.assertRaisesRegex(m.Stop,"historical_reservation_unproven"):
            m.pilot(self.root,self.writer,pool(2),alias=ALIAS,key=KEY,max_calls=30,proof_resolver=resolver,fetcher=f,clock=lambda:NOW)
        resolver.assert_not_called();f.assert_not_called()

class GuardTests(unittest.TestCase):
    def test_scope_and_exact_owner_sha(self):
        self.assertEqual(m.validate_scope(scope()),(ALIAS,KEY))
        for key in ("TTBT_SPORTSAPI365_DETAILS_ENABLED","TTBT_SPORTSAPI365_DETAILS_OWNER_APPROVED_SHA","DETAILS_CONFIRM"):
            e=scope();e[key]="wrong"
            with self.assertRaises(m.Stop):m.validate_scope(e)
    def test_mixed_secret_refused(self):
        e=scope();e[m.ALIASES[1]]="invented-second-key"
        with self.assertRaisesRegex(m.Stop,"mixed_key_scope_refused"):m.validate_scope(e)
    def test_dormant_transport_direct(self):
        with patch.object(m,"build_opener") as f:
            with self.assertRaisesRegex(m.Stop,"live_transport_disabled"):m.http_fetch(1000,KEY)
            f.assert_not_called()
    def test_real_perform_does_not_read_state_or_send_requests(self):
        with patch.object(m.subprocess,"run") as git,patch.object(m,"http_fetch") as f:
            with self.assertRaisesRegex(m.Stop,"provider_account_proof_unavailable"):m.perform(scope(),30)
            git.assert_not_called();f.assert_not_called()
    def test_default_cli_no_provider(self):
        p=subprocess.run([sys.executable,"-B",str(Path(m.__file__))],capture_output=True,check=True)
        self.assertEqual(json.loads(p.stdout)["provider_calls"],0)
    def test_bad_manifest_hash(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);p=root/m.MANIFEST;p.parent.mkdir(parents=True);p.write_text("{}")
            with self.assertRaisesRegex(m.Stop,"manifest_sha_mismatch"):m.load_private_candidates(root,"a"*64)
    def test_private_manifest_exact_hash(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);p=root/m.MANIFEST;p.parent.mkdir(parents=True);candidates=pool(3)
            raw=s.canonical({"schema":"matchstat-details-candidate-v1","canonical_write":False,"candidates":candidates,"candidate_sha256":s.sha(candidates)})
            p.write_bytes(raw)
            with self.assertRaisesRegex(m.Stop,"manifest_integrity"):
                m.load_private_candidates(root,hashlib.sha256(raw).hexdigest())
            raw=s.canonical({**json.loads(raw),"external_detail_provider_ids":[1000,9999]})
            p.write_bytes(raw)
            self.assertEqual(m.load_private_candidates(root,hashlib.sha256(raw).hexdigest()),candidates[1:])
    def test_actual_inherited_git_cas_offline(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);bare=root/"bare";checkout=root/"checkout";other=root/"other"
            def git(folder,*args):
                return subprocess.check_output(["git","-C",str(folder),*args],stderr=subprocess.DEVNULL).decode().strip()
            git(root,"init","--bare",str(bare));git(root,"init",str(checkout))
            git(checkout,"config","user.name","Offline test");git(checkout,"config","user.email","offline@example.invalid")
            (checkout/"history.json").write_text("[]");git(checkout,"add","history.json");git(checkout,"commit","-m","fixture")
            git(checkout,"remote","add","origin",str(bare));git(checkout,"push","origin","HEAD:ttbt-state")
            w=m.DetailsArchive(checkout,scope())
            self.assertNotIn("DETAILS_SCOPE_KEY",w.env)
            wrapper=root/"offline-git.sh";wrapper.write_text('exec git "$@"\n');w.wrapper=wrapper
            path=CLAIMS/DAY.isoformat()/"claim-001.json"
            w.write(path,{"fixture":True})
            self.assertEqual(git(bare,"show",f"ttbt-state:{path}"),'{"fixture":true}')
            git(root,"clone","--branch","ttbt-state",str(bare),str(other))
            git(other,"config","user.name","Offline test");git(other,"config","user.email","offline@example.invalid")
            (other/"unrelated.json").write_text("[]");git(other,"add","unrelated.json");git(other,"commit","-m","unrelated");git(other,"push","origin","HEAD:ttbt-state")
            with self.assertRaisesRegex(h.Stop,"private_state_advanced"):w.write(DETAIL_PREFIX/"results"/DAY.isoformat()/"result-001.json",{"fixture":True})
            with self.assertRaisesRegex(m.Stop,"detail_path_scope"):w.write(Path("history.json"),{})
            self.assertTrue(detail_claim_present(checkout,DAY))
            self.assertEqual((checkout/"history.json").read_text(),"[]")

class StatsTests(unittest.TestCase):
    def test_valid(self):self.assertEqual(s.audit_statistics(body(),POINTS)["new_independent_set_counts"],6)
    def test_missing_all(self):
        b=body();b["statistics"].pop()
        with self.assertRaisesRegex(s.Stop,"missing_full_or_set_period"):s.audit_statistics(b,POINTS)
    def test_missing_set_points(self):
        b=body();x=b["statistics"][0]["groups"][0]["statisticsItems"];x[0]["homeTotal"]-=1;x[0]["homePercentage"]=None
        with self.assertRaises(s.Stop):s.audit_statistics(b,POINTS)
    def test_bad_final_totals(self):
        b=body();x=b["statistics"][0]["groups"][0]["statisticsItems"];x[0]["homeValue"]+=1;x[1]["awayValue"]-=1;x[0]["homePercentage"]=None;x[1]["awayPercentage"]=None
        with self.assertRaisesRegex(s.Stop,"inconsistent_final_points"):s.audit_statistics(b,POINTS)
    def test_conflict_flag(self):
        b=body();b["unusableFields"]=["serve"]
        with self.assertRaisesRegex(s.Stop,"provider_flagged_inconsistency"):s.audit_statistics(b,POINTS)
    def test_same_candidate_rejected(self):
        p=pool(2);p[1]["provider_id"]=p[0]["provider_id"]
        with self.assertRaisesRegex(s.Stop,"duplicate_candidate"):s.select(p,2)

if __name__=="__main__":unittest.main()
