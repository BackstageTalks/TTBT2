import json
import os
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

import ttbt_sap_identity_pilot as m


NOW=datetime(2026,12,31,9,tzinfo=timezone.utc)
RESET="2027-01-01T00:00:00Z"


def event(day, league, mid, home_id=1, away_id=2, swapped=False):
    names=["Alpha Player","Beta Player"]
    ids=[home_id,away_id]
    scores=[{"current":3,"period1":11,"period2":11,"period3":11},
            {"current":0,"period1":5,"period2":6,"period3":7}]
    if swapped:
        names=names[::-1]; ids=ids[::-1]; scores=scores[::-1]
    return {"id":mid,"startTimestamp":int(datetime.fromisoformat(day+"T12:00:00+00:00").timestamp()),
        "status":{"type":"finished"},"tournament":{"uniqueTournament":{"id":100,"name":league}},
        "homeTeam":{"name":names[0],"id":ids[0]},"awayTeam":{"name":names[1],"id":ids[1]},
        "homeScore":scores[0],"awayScore":scores[1]}


def archive(day, league, mid):
    return (league,[mid,day+"T12:00:00Z","Alpha Player","Beta Player",league,"finished",
                    [3,0],[[11,5],[11,6],[11,7]]])


def stats():
    return {"statistics":[{"period":"ALL","groups":[{"statisticsItems":[
        {"name":"Service points won","homeValue":18,"awayValue":8},
        {"name":"Receiver points won","homeValue":15,"awayValue":10}]}]}]}


def complete_fixture():
    refs={}; events={}
    for i,day in enumerate(m.DATES):
        refs[day]={}; events[day]=[]
        for j,league in enumerate(m.LEAGUES):
            index=i*10+j
            refs[day][100+index]=archive(day,league,100+index)
            events[day].append(event(day,league,200+index,1000+2*index,1001+2*index))
    return refs,events


def fake_transport(events, force_two_pages=False, bad_header=False):
    calls=[]; left=100
    details={e["id"]:e for rows in events.values() for e in rows}
    def transport(key,path):
        nonlocal left
        assert key=="test-key"
        calls.append(path); left-=1
        if path==m.STATUS:
            return {"success":True,"account":{"plan":"Free"},"usage":{
                "daily_limit":100,"remaining":left,"requests_today":100-left,"reset_at":RESET}},{}
        headers={"x-ratelimit-limit":"100","x-ratelimit-remaining":str(left),
                 "x-ratelimit-reset":RESET}
        if bad_header:
            headers={}
        if path.startswith("/api/schedule/"):
            day=path.split("/")[3].split("?")[0]; page=int(path.rsplit("=",1)[-1])
            rows=events[day]
            if force_two_pages:
                return {"events":rows[:1] if page==1 else rows[1:],"page":page,
                    "totalPages":2,"hasMore":page==1},headers
            return {"events":rows,"page":page,"totalPages":1,"hasMore":False},headers
        if path.endswith("/statistics"):
            return stats(),headers
        return {"event":details[int(path.rsplit("/",1)[1])]},headers
    return transport,calls


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.day=m.DATES[0]; self.league=m.LEAGUES[0]
        self.refs={self.day:{20:archive(self.day,self.league,20)}}
        self.e=event(self.day,self.league,30)

    def test_exact_native_scope_not_canonical(self):
        proof,counts=m.join(self.refs,{self.day:[self.e]})
        item=proof[0][0]
        self.assertEqual((item["sap_event_id"],item["sap_home_id"],item["sap_away_id"]),(30,1,2))
        self.assertEqual(item["archive_match_id"],20)
        self.assertFalse(item["canonical_ready"])
        self.assertEqual(counts[self.league]["exact"],1)
        self.assertEqual(counts[self.league]["numeric_id_equal"],0)

    def test_same_id_requires_exact_tuple(self):
        self.e["id"]=20
        self.e["awayScore"]["period1"]=4
        proof,counts=m.join(self.refs,{self.day:[self.e]})
        self.assertFalse(proof)

    def test_equal_id_reported_separately(self):
        self.e["id"]=20
        proof,counts=m.join(self.refs,{self.day:[self.e]})
        self.assertEqual(counts[self.league]["numeric_id_equal"],1)

    def test_reversed_sides(self):
        proof,_=m.join(self.refs,{self.day:[event(self.day,self.league,30,1,2,True)]})
        self.assertTrue(proof[0][0]["reversed"])
        self.assertEqual((proof[0][0]["sap_home_id"],proof[0][0]["sap_away_id"]),(1,2))

    def test_same_names_wrong_set_points(self):
        self.e["awayScore"]["period1"]=4
        self.assertFalse(m.join(self.refs,{self.day:[self.e]})[0])

    def test_same_names_wrong_utc(self):
        self.e["startTimestamp"]+=60
        self.assertFalse(m.join(self.refs,{self.day:[self.e]})[0])

    def test_two_candidates_held(self):
        proof,counts=m.join(self.refs,{self.day:[self.e,event(self.day,self.league,31,3,4)]})
        self.assertFalse(proof)
        self.assertEqual(counts[self.league]["held"],1)

    def test_duplicate_source_tuple_held(self):
        self.refs[self.day][21]=archive(self.day,self.league,21)
        proof,counts=m.join(self.refs,{self.day:[self.e]})
        self.assertFalse(proof)
        self.assertEqual(counts[self.league]["held"],2)

    def test_duplicate_sap_id_other_day_held(self):
        other=m.DATES[1]
        proof,counts=m.join(self.refs,{self.day:[self.e],other:[event(other,self.league,30)]})
        self.assertFalse(proof)

    def test_conflicting_numeric_id_quarantined(self):
        bad=event(self.day,self.league,20); bad["awayScore"]["period1"]=4
        proof,counts=m.join(self.refs,{self.day:[self.e,bad]})
        self.assertFalse(proof)
        self.assertEqual(counts[self.league]["numeric_id_conflict"],1)

    def test_initial_and_missing_native_rejected(self):
        for name,id_ in [("A. Player",1),("Alpha Player",None),("Alpha Player",2)]:
            self.e["homeTeam"]={"name":name,"id":id_}
            self.assertFalse(m.join(self.refs,{self.day:[self.e]})[0])

    def test_large_score_rejected_before_iteration(self):
        self.e["homeScore"]["current"]=10**12
        with self.assertRaises(m.Stop):
            m.parse_event(self.e,self.day)

    def test_no_trailing_placeholder_or_live(self):
        self.e["homeScore"]["period4"]=0
        self.assertFalse(m.join(self.refs,{self.day:[self.e]})[0])
        self.e["homeScore"].pop("period4")
        self.e["status"]["type"]="inprogress"
        self.assertFalse(m.join(self.refs,{self.day:[self.e]})[0])

    def test_detail_identity_includes_participant_ids(self):
        hit=m.parse_event(self.e,self.day)
        self.assertTrue(m.detail_matches({"event":self.e},hit))
        self.e["homeTeam"]["id"]=77
        self.assertFalse(m.detail_matches({"event":self.e},hit))

    def test_stats_reconcile_both_players(self):
        hit=m.parse_event(self.e,self.day)
        self.assertEqual(m.statistics(stats(),hit),{"service_won":[18,8],"receiver_won":[15,10]})
        payload=stats(); payload["statistics"][0]["groups"][0]["statisticsItems"][0]["awayValue"]=9
        self.assertIsNone(m.statistics(payload,hit))

    def test_stats_not_percentage_or_duplicate(self):
        hit=m.parse_event(self.e,self.day)
        s=stats(); s["statistics"][0]["groups"][0]["statisticsItems"][0]["homeValue"]="18%"
        self.assertIsNone(m.statistics(s,hit))
        s=stats(); s["statistics"][0]["groups"][0]["statisticsItems"]+=s["statistics"][0]["groups"][0]["statisticsItems"][:1]
        self.assertIsNone(m.statistics(s,hit))
        s=stats(); s["eventId"]=999
        self.assertIsNone(m.statistics(s,hit))


class PilotTests(unittest.TestCase):
    def test_full_entry_execution_19_total_including_status(self):
        refs,events=complete_fixture(); transport,calls=fake_transport(events,True)
        report={"attempts":0,"reserved_day":NOW.date().isoformat()}
        proof=m.execute(refs,"test-key",report,transport,lambda:NOW)
        self.assertEqual((len(calls),report["attempts"],report["quota_last"]),(19,19,81))
        self.assertEqual(report["status"],"completed_research")
        self.assertEqual(report["detail_verified"],6)
        self.assertEqual(len(proof),9)
        self.assertEqual(sum("service_return_wins" in p for p in proof),6)
        self.assertTrue(all(not p["canonical_ready"] for p in proof))

    def test_statistics_404_continues_and_counts_by_league(self):
        refs,events=complete_fixture(); transport,calls=fake_transport(events,True)
        n=0
        def missing(key,path):
            nonlocal n
            payload,headers=transport(key,path)
            if path.endswith("/statistics"):
                n+=1
                if n in (1,4):
                    return None,headers
            return payload,headers
        report={"attempts":0,"reserved_day":NOW.date().isoformat()}
        proof=m.execute(refs,"test-key",report,missing,lambda:NOW)
        self.assertEqual((len(calls),len(proof),report["detail_verified"],report["detail_stats_missing"]),(19,9,4,2))
        self.assertEqual(sum(report["detail_stats_missing_by_league"].values()),2)
        self.assertEqual(report["status"],"completed_research")

    def test_statistics_404_missing_headers_stops(self):
        refs,events=complete_fixture(); transport,calls=fake_transport(events)
        def missing(key,path):
            payload,headers=transport(key,path)
            return (None,{}) if path.endswith("/statistics") else (payload,headers)
        report={"attempts":0,"reserved_day":NOW.date().isoformat()}
        m.execute(refs,"test-key",report,missing,lambda:NOW)
        self.assertEqual((report["reason"],len(calls)),("missing_quota_headers",6))
        self.assertNotIn("detail_stats_missing",report)

    def test_statistics_404_inconsistent_quota_stops(self):
        refs,events=complete_fixture(); transport,calls=fake_transport(events)
        def missing(key,path):
            payload,headers=transport(key,path)
            if path.endswith("/statistics"):
                headers["x-ratelimit-remaining"]="99"
                return None,headers
            return payload,headers
        report={"attempts":0,"reserved_day":NOW.date().isoformat()}
        m.execute(refs,"test-key",report,missing,lambda:NOW)
        self.assertEqual((report["reason"],len(calls)),("quota_drift",6))

    def test_http404_only_exact_statistics_route(self):
        from urllib.error import HTTPError
        from unittest.mock import Mock
        for path in (m.STATUS,"/api/schedule/2026-07-01","/api/match/42","/api/match/42/statistics", "/api/match/42/statistics?extra=1"):
            with patch.object(m,"build_opener",return_value=Mock(open=Mock(side_effect=HTTPError("https://unused.invalid",404,"missing",{"X-RateLimit-Limit":"100"},None)))):
                if path == "/api/match/42/statistics":
                    self.assertEqual(m.fetch("test-key",path),(None,{"x-ratelimit-limit":"100"}))
                else:
                    with self.assertRaisesRegex(m.Stop,"http_404"):
                        m.fetch("test-key",path)

    def test_quota_header_drift_stops_before_next_call(self):
        refs,events=complete_fixture(); transport,calls=fake_transport(events,bad_header=True)
        report={"attempts":0,"reserved_day":NOW.date().isoformat()}
        self.assertFalse(m.execute(refs,"test-key",report,transport,lambda:NOW))
        self.assertEqual((len(calls),report["reason"]),(2,"missing_quota_headers"))

    def test_partial_schedule_stops(self):
        refs,events=complete_fixture()
        transport,calls=fake_transport(events)
        def partial(key,path):
            payload,headers=transport(key,path)
            if path!=m.STATUS:
                payload["partial"]=True
            return payload,headers
        report={"attempts":0,"reserved_day":NOW.date().isoformat()}
        self.assertFalse(m.execute(refs,"test-key",report,partial,lambda:NOW))
        self.assertEqual((len(calls),report["reason"]),(2,"partial_schedule"))

    def test_page_cap(self):
        refs,events=complete_fixture(); transport,calls=fake_transport(events)
        def more(key,path):
            payload,headers=transport(key,path)
            if path.startswith("/api/schedule/"):
                page=int(path.rsplit("=",1)[-1])
                payload.update(page=page,totalPages=10,hasMore=True)
            return payload,headers
        report={"attempts":0,"reserved_day":NOW.date().isoformat()}
        self.assertFalse(m.execute(refs,"test-key",report,more,lambda:NOW))
        self.assertEqual((len(calls),report["reason"]),(7,"schedule_page_cap"))

    def test_status_not_free(self):
        refs,events=complete_fixture(); transport,calls=fake_transport(events)
        def paid(key,path):
            payload,headers=transport(key,path)
            payload["account"]["plan"]="Pro"
            return payload,headers
        report={"attempts":0,"reserved_day":NOW.date().isoformat()}
        self.assertFalse(m.execute(refs,"test-key",report,paid,lambda:NOW))
        self.assertEqual((len(calls),report["reason"]),(1,"not_free_plan"))

    def test_cap_20th_attempt_denied(self):
        report={"attempts":19,"reserved_day":NOW.date().isoformat()}
        def bad(*args):
            self.fail("unexpected contact")
        with self.assertRaisesRegex(m.Stop,"pilot_cap"):
            m.Budget("test-key",bad,lambda:NOW,report).call(m.STATUS)

    def test_changed_day_no_contact(self):
        report={"attempts":0,"reserved_day":m.DATES[0]}
        with self.assertRaisesRegex(m.Stop,"utc_day_changed"):
            m.Budget("test-key",lambda *a: self.fail(),lambda:NOW,report).call(m.STATUS)

    def test_preflight_reset_safety(self):
        now=datetime(2026,12,31,23,59,tzinfo=timezone.utc)
        with self.assertRaisesRegex(m.Stop,"reset_too_close"):
            m.utc_reset(RESET,now)

    def test_default_off_cli(self):
        with patch.dict(os.environ,{},clear=True),patch.object(m,"reserve") as reserve:
            with self.assertRaisesRegex(m.Stop,"not_approved"):
                m.main()
            reserve.assert_not_called()

    def test_approval_scope(self):
        e={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
           "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1","SPORT_SPLIT_ENABLED":"on",
           "DATA_REPO":"BackstageTalks/TTBT","TTBT_SAP_IDENTITY_PILOT_ENABLED":"on",
           "SAP_PILOT_APPROVAL":m.APPROVAL,"SAP_FREE_NO_TOPUP_CONFIRMED":"true",
           "GITHUB_SHA":"a"*40,"SAP_APPROVED_SHA":"a"*40,"GITHUB_RUN_ID":"12"}
        self.assertTrue(m.allowed(e))
        for k in e:
            self.assertFalse(m.allowed({**e,k:"wrong"}),k)

    def test_reservation_before_status_no_provider(self):
        # No filesystem writes: supply tracked paths in memory to verify the
        # reserve command never calls provider and reserves the full 19 attempts.
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"is_symlink",return_value=False), \
             patch.object(m,"read_original") as original,patch.object(m,"source_ref",return_value="a"*40),patch.object(m,"write") as writer, \
             patch.object(m,"fetch") as fetch:
            m.reserve(Path("sap-state"),NOW,"123",Path("state"))
            original.assert_called_once_with(Path("state"))
            self.assertEqual(writer.call_args_list[0].args[0],Path("sap-state")/m.RECEIPT)
            self.assertEqual(writer.call_args_list[0].args[1]["original_commit"],"a"*40)
            self.assertEqual(writer.call_count,2)
            self.assertEqual(writer.call_args_list[0].args[1]["reserved_attempts"],19)
            self.assertEqual(writer.call_args_list[1].args[1]["daily_limit"],100)
            fetch.assert_not_called()

    def test_isolated_git_cas_live_advance_does_not_block_completion(self):
        import subprocess
        import tempfile
        from shutil import copyfile
        def git(cwd,*args):
            return subprocess.run(["git","-C",str(cwd),*args],check=True,capture_output=True,text=True).stdout.strip()
        def init(path):
            path.mkdir()
            git(path,"init","-q")
            git(path,"config","user.name","test")
            git(path,"config","user.email","test@example.invalid")
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw); remote=root/"remote.git"; remote.mkdir()
            git(remote,"init","--bare","-q")
            live=root/"state"; init(live)
            (live/"live.txt").write_text("live original")
            git(live,"add","."); git(live,"commit","-qm","live")
            git(live,"remote","add","origin",str(remote))
            git(live,"push","origin","HEAD:refs/heads/ttbt-state")
            initial=git(live,"rev-parse","HEAD")
            sap=root/"sap-state"; init(sap)
            (sap/"README").write_text("separate research")
            git(sap,"add","."); git(sap,"commit","-qm","isolated")
            git(sap,"remote","add","origin",str(remote))
            git(sap,"push","origin","HEAD:refs/heads/sap-tt-research")
            scripts=root/"scripts"; scripts.mkdir()
            (scripts/"private-git.sh").write_text('#!/bin/bash\nexec git "$@"\n')
            target=scripts/"save-sap-tt-identity-pilot.sh"
            copyfile(Path(__file__).resolve().parent/"scripts"/target.name,target)
            env={**os.environ,"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main",
                "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_RUN_ATTEMPT":"1","SPORT_SPLIT_ENABLED":"on",
                "DATA_REPO":"BackstageTalks/TTBT","TTBT_SAP_IDENTITY_PILOT_ENABLED":"on",
                "SAP_PILOT_APPROVAL":m.APPROVAL,"SAP_FREE_NO_TOPUP_CONFIRMED":"true",
                "GITHUB_SHA":"a"*40,"SAP_APPROVED_SHA":"a"*40,"GITHUB_RUN_ID":"12"}
            def save(mode):
                return subprocess.run(["bash",str(target),mode],cwd=root,env=env,capture_output=True,text=True)
            with patch.object(m,"read_original"):
                m.reserve(sap,NOW,"12",live)
            self.assertEqual(save("reserve").returncode,0)
            self.assertEqual(save("verify").returncode,0)
            self.assertEqual(git(remote,"rev-parse","refs/heads/ttbt-state"),initial)
            # Ordinary state gains a commit after reservation. The SAP ref remains independent.
            (live/"live.txt").write_text("live advanced")
            git(live,"add","."); git(live,"commit","-qm","live advanced")
            git(live,"push","origin","HEAD:refs/heads/ttbt-state")
            advanced=git(live,"rev-parse","HEAD")
            self.assertEqual(save("verify").returncode,0)
            receipt=sap/m.RECEIPT; claim=json.loads(receipt.read_text())
            self.assertEqual(claim["original_commit"],initial)
            claim.update(status="completed_research",attempts=8)
            m.write(receipt,claim); m.write(sap/m.RESULT,{"canonical_ready":False,"rows":[]})
            result=save("complete")
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(git(remote,"rev-parse","refs/heads/ttbt-state"),advanced)
            self.assertEqual(git(remote,"show",f"refs/heads/sap-tt-research:{m.RESULT.as_posix()}"),(sap/m.RESULT).read_text().strip())
            self.assertNotEqual(save("reserve").returncode,0)

    def test_durable_commit_mismatch_blocks(self):
        with patch.object(m.subprocess,"run") as process:
            process.side_effect=[type("Result",(),{"stdout":b"a"})(),type("Result",(),{"stdout":b"b"})()]
            with self.assertRaisesRegex(m.Stop,"reservation_not_durable"):
                m.durable(Path("state"),NOW.date().isoformat())

    def test_existing_claim_blocks_reservation(self):
        with patch.object(Path,"exists",return_value=True),patch.object(m,"write") as writer:
            with self.assertRaisesRegex(m.Stop,"already_reserved"):
                m.reserve(Path("sap-state"),NOW,"123",Path("state"))
            writer.assert_not_called()


if __name__=="__main__":
    unittest.main()
