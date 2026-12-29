"""Offline synthetic fixtures based on documented response shape; no network."""
import datetime as dt
import copy
import hashlib
from http.client import HTTPMessage
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sportsapi365_history as m

TODAY=dt.date(2026,12,29)
DAY=dt.date(2026,12,1)
NOW=dt.datetime(2026,12,29,12,tzinfo=m.UTC)
def clock(): return NOW

def card(mid=123,league="elite",day=DAY):
    tid,name,country=m.LEAGUES[league]
    return {"id":mid,"tournament":{"name":name,"uniqueTournament":
            {"id":tid,"name":name,"category":{"alpha2":country}}},
            "status":{"type":"finished","code":100},"statusType":"finished",
            "startTimestamp":int(dt.datetime.combine(day,dt.time(12),m.UTC).timestamp()),
            "homeTeam":{"id":10,"name":"A.","fullName":"Invented Alpha"},
            "awayTeam":{"id":20,"name":"B.","fullName":"Invented Beta"},
            "homeScore":{"current":3,"period1":11,"period2":12,"period3":11},
            "awayScore":{"current":0,"period1":9,"period2":10,"period3":7},
            "winnerCode":1,"matchWinner":"home","sourceUpdatedAt":"2026-12-20T12:00:00Z",
            "odds":{"should_never_persist":True}}

def payload(page=1,more=False,total=None,events=None,day=DAY):
    total=(len(events) if events is not None else 1) if total is None else total
    size=max(0,min(100,total-(page-1)*100))
    supplied=[card(int(day.strftime("%Y%m%d"))*100000+(page-1)*100+i,day=day)
              for i in range(size)] if events is None else events
    return {"events":supplied,"page":page,"limit":100,"total":total,
            "totalPages":(total+99)//100,"hasMore":more}

def account(alias="RAPIDAPI_KEY",balance=50,secret="invented-secret"):
    return m.key_accounts({alias:secret},{alias:balance})

class Writer:
    def __init__(self,root):self.root=root; self.paths=[]
    def write(self,path,obj):
        p=self.root/path
        p.parent.mkdir(parents=True,exist_ok=True)
        with p.open("xb") as f:f.write(m.canonical(obj)+b"\n")
        self.paths.append(path)

class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.writer=Writer(self.root)
    def run_collect(self,fetcher,accounts=None,max_calls=450,followups=True,league="elite",start=DAY,end=DAY,clk=clock):
        return m.collect(self.root,self.writer,league,start,end,max_calls,
                         accounts or account(),fetcher=fetcher,clock=clk,first_call_only=not followups)
    def test_exact_documented_shape(self):
        rows,conflicts,counts,more=m.parse_page(payload(), "elite",DAY,1,NOW,{},set())
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["points"],[[11,9],[12,10],[11,7]])
        self.assertEqual(rows[0]["home_name"],"Invented Alpha")
        self.assertFalse(rows[0]["canonical_ready"])
        self.assertNotIn("odds",rows[0]); self.assertFalse(more); self.assertFalse(conflicts)
        self.assertEqual(counts["set_point_values"],6)
    def test_actual_scope_not_russian_or_unverified_setka(self):
        for league in ("elite","czech","ttcup"):
            c=card(league=league)
            row,why=m.normalize(c,league,DAY,NOW); self.assertIsNotNone(row); self.assertIsNone(why)
        self.assertNotIn("setka",m.LEAGUES)
        c=card(); c["tournament"]["uniqueTournament"]["category"]["alpha2"]="RU"
        self.assertEqual(m.normalize(c,"elite",DAY,NOW)[1],"wrong_tournament")
        c=card(); c["statusType"]="inprogress"
        self.assertEqual(m.normalize(c,"elite",DAY,NOW)[1],"not_finished")
    def test_strict_points_and_winner(self):
        for change in (
            lambda c:c["awayScore"].pop("period3"),
            lambda c:c["awayScore"].update(period2=11),
            lambda c:c["homeScore"].update(period4=11),
            lambda c:c.update(winnerCode=2),
            lambda c:c["homeScore"].update(period1=True),
            lambda c:c["homeScore"].update(period3=12),
        ):
            c=card(); change(c); self.assertIsNone(m.normalize(c,"elite",DAY,NOW)[0])
    def test_redundant_tally_and_winner_must_agree(self):
        for change in (
            lambda c:c.update(score={"home":0,"away":3}),
            lambda c:c.update(score={"home":3,"away":False}),
            lambda c:c.update(score="3:0"),
            lambda c:c["homeScore"].update(display=2),
            lambda c:c["awayScore"].update(normaltime="0"),
            lambda c:c.update(format={"periodsScored":4}),
            lambda c:c.update(winnerCode=True),
            lambda c:c.update(matchWinner="away"),
        ):
            c=card();change(c);self.assertIsNone(m.normalize(c,"elite",DAY,NOW)[0])
        c=card();c.update(score={"home":3,"away":0},format={"periodsScored":3})
        c["homeScore"].update(display=3,normaltime=None);c["awayScore"].update(display=None,normaltime=0)
        self.assertIsNotNone(m.normalize(c,"elite",DAY,NOW)[0])
    def test_same_time_utc_and_fullname_fallback_not_invented(self):
        c=card(); del c["homeTeam"]["fullName"]
        row,_=m.normalize(c,"elite",DAY,NOW)
        self.assertEqual(row["home_name"],"A."); self.assertFalse(row["home_full_name"])
        self.assertEqual(m.normalize(c,"elite",DAY+dt.timedelta(days=1),NOW)[1],"outside_day")
        c["awayTeam"]["id"]=10
        self.assertEqual(m.normalize(c,"elite",DAY,NOW)[1],"invalid_players")
    def test_envelope_guard(self):
        for obj in ({**payload(),"items":[]},{**payload(),"page":True},
                    {**payload(),"hasMore":1}, {**payload(),"limit":10},
                    {**payload(),"events":[],"hasMore":True}):
            with self.assertRaises(m.Stop):m.parse_page(obj,"elite",DAY,1,NOW,{},set())
    def test_pagination_count_arithmetic(self):
        for obj in (payload(events=[],total=20),payload(total=101,events=[card()]),
                    payload(total=201,more=True,events=[card()]),
                    {**payload(total=101,more=True),"totalPages":3},
                    payload(total=100,more=True),
                    {**payload(total=0,events=[]),"hasMore":True}):
            with self.assertRaises(m.Stop):
                m.parse_page(obj,"elite",DAY,1,NOW,{},set())
        rows,_,_,more=m.parse_page(payload(total=0,events=[]),"elite",DAY,1,NOW,{},set())
        self.assertEqual(rows,[]);self.assertFalse(more)
        rows,_,_,more=m.parse_page(payload(page=2,total=101),"elite",DAY,2,NOW,{},set())
        self.assertEqual(len(rows),1);self.assertFalse(more)
    def test_no_fake_empty_when_wrong_tournament(self):
        with self.assertRaisesRegex(m.Stop,"no_valid_source_rows"):
            m.parse_page(payload(events=[card(league="czech")]),"elite",DAY,1,NOW,{},set())
    def test_native_duplicates_and_conflicts(self):
        c=card(); other=copy.deepcopy(c); other["awayScore"]["period1"]=8
        rows,conf,counts,_=m.parse_page(payload(events=[c,c,other]),"elite",DAY,1,NOW,{},set())
        self.assertEqual(rows,[]);self.assertEqual(conf,[123])
        self.assertEqual(counts["duplicate_native_id"],1)
        self.assertEqual(counts["conflicting_native_id"],1)
    def test_reserved_before_request_and_restart_resume(self):
        def fetch(league,d,page,key):
            self.assertTrue((self.root/m.receipt_path(TODAY,league,d,page)).is_file())
            actual=m.file_obj(self.root,m.receipt_path(TODAY,league,d,page))
            self.assertNotIn(key,json.dumps(actual))
            return payload(page,more=page==1,total=101),"a"*64,50-page
        r,why=self.run_collect(fetch,max_calls=1)
        self.assertEqual(why,"run_cap"); self.assertEqual(r["attempted"],1)
        self.assertEqual(len(self.writer.paths),2)
        r,why=self.run_collect(fetch,max_calls=1)
        self.assertEqual(why,"window_complete")
        self.assertEqual(r["attempted"],1)
        self.assertEqual(len(self.writer.paths),4)
        r,why=self.run_collect(lambda *a:self.fail("repeat request"))
        self.assertEqual(r["pagination_completed_days"],1)
    def test_unresolved_reservation_blocks_all_keys_and_other_windows(self):
        def denied(*a):raise m.Stop("http_429")
        with self.assertRaisesRegex(m.Stop,"http_429"):self.run_collect(denied)
        self.assertEqual(len(self.writer.paths),1)
        with self.assertRaisesRegex(m.Stop,"unresolved_same_day"):
            self.run_collect(lambda *a:self.fail("rotated"),accounts=account("RAPIDAPI_KEY_B"),start=DAY+dt.timedelta(days=1),end=DAY+dt.timedelta(days=1))
    def test_failed_reservation_persist_means_no_contact(self):
        with patch.object(self.writer,"write",side_effect=m.Stop("private_git_failed")):
            with self.assertRaises(m.Stop):self.run_collect(lambda *a:self.fail("called before durable reservation"))
    def test_50_daily_hard_stop_including_restart(self):
        calls=[]
        def fetch(league,d,page,key):
            calls.append(page)
            # Unique provider ids for each page, stable total, always more pages.
            return payload(page,more=True,total=10000),"b"*64,49
        r,why=self.run_collect(fetch,max_calls=31)
        self.assertEqual(r["attempted"],31)
        r,why=self.run_collect(fetch,max_calls=100)
        self.assertEqual(r["attempted"],19);self.assertEqual(why,"confirmed_budget_exhausted")
        self.assertEqual(calls,list(range(1,51)))
        r,why=self.run_collect(lambda *a:self.fail("call 51"))
        self.assertEqual(why,"confirmed_budget_exhausted")
    def test_first_call_only_defaults_and_alias_reassignment(self):
        a=m.key_accounts({"RAPIDAPI_KEY":"key-one","RAPIDAPI_KEY_B":"key-two"},{})
        def fetch(league,d,page,key):
            return payload(page,True,total=10000),"a"*64,49
        r,why=self.run_collect(fetch,accounts=a,followups=False)
        self.assertEqual(r["attempted"],2);self.assertEqual(why,"confirmed_budget_exhausted")
        b=m.key_accounts({"RAPIDAPI_KEY_TTTBT":"key-one"},{})
        r,why=self.run_collect(lambda *a:self.fail("alias reused"),accounts=b,followups=False)
        self.assertEqual(why,"confirmed_budget_exhausted")
    def test_nine_keys_450_cap(self):
        a=m.key_accounts({k:"fixture-"+k for k in m.KEYS},{})
        self.assertEqual(len(a),9)
        calls=[]
        def fetch(league,d,page,key):
            calls.append(key)
            return payload(page,page<90,total=8901,day=d),"a"*64,49
        # Six dated windows ending in terminal page after 90 requests each.
        def fetch2(league,d,page,key):
            body,digest,left=fetch(league,d,page,key)
            return body,digest,left
        r,why=self.run_collect(fetch2,accounts=a,max_calls=450,followups=True,end=DAY+dt.timedelta(days=5))
        self.assertEqual(len(calls),450)
        self.assertEqual(set(calls.count(k) for k in calls),{50})
        self.assertEqual(why,"run_cap")
        r,why=self.run_collect(lambda *a:self.fail("call451"),accounts=a,end=DAY+dt.timedelta(days=5))
        self.assertEqual(why,"confirmed_budget_exhausted")
    def test_dedup_identical_credentials(self):
        with self.assertRaisesRegex(m.Stop,"duplicate_configured_key"):
            m.key_accounts({"RAPIDAPI_KEY":"same","RAPIDAPI_KEY_B":"same"},{})
        with self.assertRaises(m.Stop):m.key_accounts({"UNAPPROVED":"secret"},{"UNAPPROVED":50})
        with self.assertRaises(m.Stop):m.key_accounts({"RAPIDAPI_KEY":"secret"},{"RAPIDAPI_KEY":51})
    def test_header_bounds_and_missing_fail_closed(self):
        for limit,left,expected in [("50","49",49),("20","19",19),("50","0",0),("51","50",None),("50","50",None),("50","NaN",None),(None,"10",None)]:
            self.assertEqual(m.quota_headers({"x-ratelimit-requests-limit":limit,"x-ratelimit-requests-remaining":left}),expected)
        def missing(*a):return payload(more=True,total=101),"a"*64,None
        with self.assertRaisesRegex(m.Stop,"unknown_quota_header"):self.run_collect(missing)
        self.assertEqual(len(self.writer.paths),2)
        with self.assertRaisesRegex(m.Stop,"unknown_quota_header"):self.run_collect(lambda *a:self.fail("rotated"))
    def test_duplicate_http_quota_header_values_fail_closed(self):
        for values in (["49","0"],["49","49"],["49, 0"]):
            h=HTTPMessage();h.add_header("X-RateLimit-Requests-Limit","50")
            for v in values:h.add_header("X-RateLimit-Requests-Remaining",v)
            self.assertIsNone(m.quota_headers(h))
        h=HTTPMessage();h.add_header("X-RateLimit-Requests-Limit","50")
        h.add_header("X-RateLimit-Requests-Limit","20");h.add_header("X-RateLimit-Requests-Remaining","19")
        self.assertIsNone(m.quota_headers(h))
        h=HTTPMessage();h.add_header("X-RateLimit-Requests-Limit","50")
        h.add_header("X-RateLimit-Requests-Remaining","49")
        self.assertEqual(m.quota_headers(h),49)
    def test_header_zero_can_move_to_another_key_only_after_success(self):
        keys=m.key_accounts({"RAPIDAPI_KEY":"key-one","RAPIDAPI_KEY_B":"key-two"},{})
        calls=[]
        def f(league,d,page,key):
            calls.append(key)
            return payload(page,more=page==1,total=101),"a"*64,0
        self.run_collect(f,accounts=keys)
        self.assertEqual(calls,["key-one","key-two"])
    def test_cross_day_and_freeze(self):
        with self.assertRaises(m.Stop):self.run_collect(lambda *a:self.fail("today"),start=TODAY,end=TODAY)
        self.assertIn("fromDate=2026-12-01",m.url("elite",DAY,1))
        self.assertIn("unique-tournament/57948020/events",m.url("elite",DAY,1))
        with self.assertRaises(m.Stop):m.url("setka",DAY,1)
        with self.assertRaises(m.Stop):m.days(DAY,DAY+dt.timedelta(days=366),TODAY)
    def test_pagination_drift_persisted_and_stopped(self):
        def f(league,d,page,key):
            return payload(page,True,total=10000+page),"a"*64,49
        with self.assertRaisesRegex(m.Stop,"pagination_total_changed"):self.run_collect(f)
        self.assertEqual(len(self.writer.paths),4)
        with self.assertRaisesRegex(m.Stop,"pagination_integrity_unproven"):self.run_collect(lambda *a:self.fail("drift continued"))
    def test_new_utc_day_can_resume_uncertain_page(self):
        with self.assertRaises(m.Stop):self.run_collect(lambda *a:(_ for _ in ()).throw(m.Stop("http_403")))
        tomorrow=lambda:NOW+dt.timedelta(days=1)
        r,why=self.run_collect(lambda *a:(payload(),"a"*64,49),clk=tomorrow)
        self.assertEqual(why,"window_complete");self.assertEqual(r["attempted"],1)
    def test_dry_run_cli_no_private_state_or_provider(self):
        p=subprocess.run([os.sys.executable,m.__file__,"--league","elite","--date-from","2022-03-01",
             "--date-to","2022-03-01","--max-calls","450"],capture_output=True,check=True)
        self.assertEqual(json.loads(p.stdout)["state"],"dry_run")
    def test_guard_rejects_default_off_and_nonmanual(self):
        with self.assertRaises(m.Stop):m.private_guard({})
        with self.assertRaises(m.Stop):m.private_guard({"GITHUB_EVENT_NAME":"schedule"})

    def test_header_lower_bound_cannot_increase_on_restart(self):
        def f(league,d,page,key):
            return payload(page,True,total=1000),"a"*64,1 if page==1 else 49
        r,why=self.run_collect(f,max_calls=1)
        self.assertEqual(r["attempted"],1)
        r,why=self.run_collect(f,max_calls=20)
        self.assertEqual(r["attempted"],1);self.assertEqual(why,"confirmed_budget_exhausted")
        r,why=self.run_collect(lambda *a:self.fail("lower header allowance replenished"))
        self.assertEqual(why,"confirmed_budget_exhausted")
    def test_git_archive_exact_remote_cas_with_local_bare_repository(self):
        bare=self.root/"bare"; checkout=self.root/"checkout"; other=self.root/"other"
        def git(root,*args):
            return subprocess.check_output(["git","-C",str(root),*args],stderr=subprocess.DEVNULL).decode().strip()
        git(self.root,"init","--bare",str(bare))
        git(self.root,"init",str(checkout))
        git(checkout,"config","user.name","Offline test")
        git(checkout,"config","user.email","offline@example.invalid")
        (checkout/"history.json").write_text("[]")
        git(checkout,"add","history.json");git(checkout,"commit","-m","fixture")
        git(checkout,"remote","add","origin",str(bare));git(checkout,"push","origin","HEAD:ttbt-state")
        env={**os.environ,"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
             "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1",
             "SPORT_SPLIT_ENABLED":"on","TTBT_SPORTSAPI365_HISTORY_ENABLED":"on",
             "DATA_REPO":"BackstageTalks/TTBT","CONFIRM_FREE":"true","SPORT_DATA_TOKEN":"invented-token"}
        w=m.GitArchive(checkout,env)
        wrapper=self.root/"offline-git.sh";wrapper.write_text('exec git "$@"\n')
        w.wrapper=wrapper
        path=m.receipt_path(TODAY,"elite",DAY,1)
        w.write(path,{"fixture":True})
        self.assertEqual(git(bare,"show",f"ttbt-state:{path}"),'{"fixture":true}')
        git(self.root,"clone","--branch","ttbt-state",str(bare),str(other))
        git(other,"config","user.name","Other test");git(other,"config","user.email","other@example.invalid")
        (other/"unrelated.json").write_text("[]")
        git(other,"add","unrelated.json");git(other,"commit","-m","unrelated")
        git(other,"push","origin","HEAD:ttbt-state")
        with self.assertRaisesRegex(m.Stop,"private_state_advanced"):
            w.write(m.page_path("elite",DAY,1),{"fixture":True})
        self.assertFalse((checkout/m.page_path("elite",DAY,1)).exists())

    def test_terminal_first_page_duplicate_is_not_completed(self):
        c=card()
        def f(*a):return payload(events=[c,c]),"a"*64,49
        with self.assertRaisesRegex(m.Stop,"pagination_overlap"):self.run_collect(f)
        result=m.file_obj(self.root,m.page_path("elite",DAY,1))
        self.assertEqual(result["pagination_issue"],"pagination_overlap")
        self.assertEqual(result["counts"]["unique_source_rows"],1)
        self.assertEqual(result["counts"]["duplicate_native_id"],1)
        with self.assertRaisesRegex(m.Stop,"pagination_integrity_unproven"):
            self.run_collect(lambda *a:self.fail("duplicate terminal accepted"))
        with self.assertRaisesRegex(m.Stop,"same_day_pagination_integrity_unproven"):
            self.run_collect(lambda *a:self.fail("rotated past pagination ambiguity"),start=DAY+dt.timedelta(days=1),end=DAY+dt.timedelta(days=1))
    def test_terminal_first_page_previously_quarantined_is_not_completed(self):
        a=card();b=copy.deepcopy(a);b["awayScore"]["period1"]=8
        with self.assertRaisesRegex(m.Stop,"pagination_overlap"):
            self.run_collect(lambda *z:(payload(events=[a,b]),"a"*64,49))
        other=DAY+dt.timedelta(days=1)
        nextday=lambda:NOW+dt.timedelta(days=1)
        with self.assertRaisesRegex(m.Stop,"pagination_overlap"):
            self.run_collect(lambda *z:(payload(events=[card(day=other)]),"a"*64,49),
                             start=other,end=other,clk=nextday)
        result=m.file_obj(self.root,m.page_path("elite",other,1))
        self.assertEqual(result["counts"]["previously_quarantined"],1)
        self.assertEqual(result["counts"]["unique_source_rows"],0)
        self.assertEqual(result["pagination_issue"],"pagination_overlap")
    def test_reloaded_terminal_page_arithmetic_rejected(self):
        self.run_collect(lambda *a:(payload(),"a"*64,49))
        p=self.root/m.page_path("elite",DAY,1)
        obj=json.loads(p.read_bytes());obj["reported_total"]=500;obj["reported_total_pages"]=5
        p.write_bytes(m.canonical(obj))
        with self.assertRaisesRegex(m.Stop,"pagination_count_inconsistent"):
            self.run_collect(lambda *a:self.fail("false terminal accepted"))
    def test_corrupted_archive_checksums_fail_before_network(self):
        self.run_collect(lambda *a:(payload(),"a"*64,49))
        p=self.root/m.page_path("elite",DAY,1);obj=json.loads(p.read_bytes());obj["rows"][0]["home_name"]="corrupted"
        p.write_bytes(m.canonical(obj))
        with self.assertRaisesRegex(m.Stop,"archive_integrity"):
            self.run_collect(lambda *a:self.fail("corrupt archive accepted"))

if __name__=="__main__":unittest.main()
