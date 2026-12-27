import datetime as dt
import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_pulse_recent as p

NOW = dt.datetime(2026, 12, 27, 9, 0, tzinfo=p.UTC)
HEADERS = {"x-ratelimit-limit": "1", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "1798362000"}

def row(event="1", day=26, **updates):
    r = dict(eventId=event, sport="table_tennis", startTime=f"2026-12-{day}T08:30:00Z",
             home="Test Home", away="Test Away", league="Synthetic",
             score={"home":"3","away":"1"}, settlement={"final":True,"inPlay":False,"state":"final","reason":"status"},
             matchClock={"periodId":"ENDED","running":False},
             periodScores={"home":[11,11,7,11],"away":[4,8,11,3],"labels":["1","2","3","4"]},
             markets=[{"odds":1.5}], settledOpportunities=[{"secret":"not public"}])
    r.update(updates)
    return r

def page(n, rows, more):
    return {"page":n,"results":rows,"hasNextPage":more,"sport":"table_tennis"}

class Recent(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state=Path(self.temp.name)
        (self.state/"pulse-archive").mkdir()
        (self.state/"pulse-archive/state.json").write_text(json.dumps({"used":{"2026-12":5397},"books":{}}))
        self.path=self.state/p.RESEARCH/"123"
        self.calls=[]
    def reserve(self, rid="123", book="fortuna-sk", start="2026-12-24", end="2026-12-27", cap="4", confirmed="true"):
        return p.reserve(self.state,rid,book,start,end,cap,confirmed,NOW)
    def capture(self, bodies, key="synthetic-key"):
        def get(book, n, k):
            self.calls.append((book,n,k))
            if isinstance(bodies[n-1], Exception):
                raise bodies[n-1]
            return bodies[n-1] if isinstance(bodies[n-1],tuple) else (bodies[n-1],HEADERS)
        return p.capture(self.state,"123",key,get=get,pause=lambda _:None,tick=lambda:0,clock=lambda:NOW)
    def test_reserve_full_once(self):
        r=self.reserve(cap=500)
        self.assertEqual(r["max_calls"],500)
        self.assertEqual(r["legacy_calls"],5397)
        with self.assertRaises(p.Stop):
            self.reserve()
        self.assertTrue((self.path/"reservation.json").exists())
    def test_confirm_required(self):
        with self.assertRaises(p.Stop): self.reserve(confirmed="false")
        self.assertFalse(self.path.exists())
    def test_unknown_book(self):
        with self.assertRaises(p.Stop): self.reserve(book="bet365")
    def test_date_window(self):
        for start,end in [("2026-12-19","2026-12-27"),("2026-12-25","2026-12-28"),
                          ("2026-12-26","2026-12-24"),("2026-12-XX","2026-12-26")]:
            with self.subTest(start=start,end=end),self.assertRaises(p.Stop): self.reserve(start=start,end=end)
    def test_bound(self):
        for cap in (0,-1,501,True,"abc"):
            with self.subTest(cap=cap),self.assertRaises(p.Stop): self.reserve(cap=cap)
    def test_missing_legacy(self):
        (self.state/"pulse-archive/state.json").unlink()
        with self.assertRaises(FileNotFoundError): self.reserve()
    def test_prior_receipts_count_full(self):
        (self.state/"pulse-archive/state.json").write_text(json.dumps({"used":{"2026-12":59500}}))
        self.reserve(cap=500)
        with self.assertRaises(p.Stop): self.reserve(rid="124",cap=1)
    def test_bad_ledger(self):
        (self.path).mkdir(parents=True)
        (self.path/"reservation.json").write_text("{}")
        with self.assertRaises(p.Stop): self.reserve(rid="124")
    def test_unknown_no_key(self):
        self.reserve()
        with self.assertRaises(p.Stop): self.capture([],key="")
        self.assertEqual(self.calls,[])
    def test_missing_receipt(self):
        with self.assertRaises(p.Stop): self.capture([])
    def test_capture_filter_and_private_whitelist(self):
        self.reserve()
        r=self.capture([page(1,[row("a",27),row("b",24),row("c",23)],False)])
        self.assertEqual((r["status"],r["calls"],r["kept"]),("last_page_observed",1,2))
        doc=json.loads(gzip.decompress((self.path/"pages/0001.json.gz").read_bytes()))
        self.assertEqual([x["eventId"] for x in doc["rows"]],["a","b"])
        self.assertNotIn("markets",doc["rows"][0]);self.assertNotIn("settledOpportunities",doc["rows"][0])
        self.assertFalse(r["complete_proof"])
        self.assertEqual(doc["rows"][0]["periodScores"]["home"],[11,11,7,11])
    def test_old_overlap(self):
        self.reserve(cap=4)
        r=self.capture([page(1,[row("a",26)],True),page(2,[row("b",23)],True),page(3,[row("c",22)],True)])
        self.assertEqual((r["status"],r["calls"],r["kept"]),("older_overlap_observed",3,1))
    def test_hard_cap(self):
        self.reserve(cap=1)
        r=self.capture([page(1,[row()],True)])
        self.assertEqual((r["status"],r["calls"]),("budget_exhausted",1))
        self.assertFalse(r["complete_proof"])
    def test_stop_first_429(self):
        self.reserve()
        r=self.capture([p.Stop("http_429"),page(2,[row()],False)])
        self.assertEqual((r["status"],r["calls"],r["kept"]),("http_429",1,0))
    def test_failure_retains_page(self):
        self.reserve()
        r=self.capture([page(1,[row()],True),ValueError("not allowed in log")])
        self.assertEqual((r["status"],r["calls"],r["kept"]),("unknown_failure",2,1))
        self.assertTrue((self.path/"pages/0001.json.gz").exists())
        self.assertNotIn("not allowed", (self.path/"report.json").read_text())
    def test_missing_rate_stop_one(self):
        self.reserve()
        r=self.capture([(page(1,[row()],True),{})])
        self.assertEqual((r["calls"],r["kept"]), (1,0))
    def test_date_disorder(self):
        self.reserve()
        r=self.capture([page(1,[row("a",24)],True),page(2,[row("b",25)],True)])
        self.assertEqual((r["status"],r["calls"],r["kept"]),("date_order_changed",2,1))
    def test_nonfinal_stop(self):
        self.reserve()
        r=self.capture([page(1,[row(settlement={"final":False,"inPlay":True})],True)])
        self.assertEqual((r["status"],r["calls"],r["kept"]),("not_explicitly_final",1,0))
    def test_wrong_sport(self):
        self.reserve()
        r=self.capture([page(1,[row(sport="tennis")],True)])
        self.assertEqual((r["status"],r["calls"],r["kept"]),("unexpected_sport",1,0))
    def test_createdat_not_kickoff(self):
        self.reserve()
        r=self.capture([page(1,[row(startTime=None,createdAt="2026-12-26T08:30:00Z")],False)])
        self.assertEqual((r["status"],r["kept"]),("invalid_kickoff",0))
    def test_repeat_identity(self):
        self.reserve()
        r=self.capture([page(1,[row()],True),page(2,[row()],False)])
        self.assertEqual((r["duplicates"],r["kept"]), (1,1))
    def test_conflicting_repeat(self):
        self.reserve()
        r=self.capture([page(1,[row()],True),page(2,[row(score={"home":"3","away":"2"})],False)])
        self.assertEqual((r["status"],r["calls"],r["kept"]),("conflicting_repeat",2,1))
    def test_no_bilateral_score(self):
        self.reserve()
        r=self.capture([page(1,[row(score={"home":"3"})],False)])
        self.assertEqual((r["no_score"],r["kept"],r["held"]),(1,0,1))
        doc=json.loads(gzip.decompress((self.path/"held/0001.json.gz").read_bytes()))
        self.assertEqual(doc["rows"][0]["heldReason"],"missing_score")
    def test_replay_never_calls(self):
        self.reserve()
        self.capture([page(1,[row()],False)])
        self.calls.clear()
        with self.assertRaises(p.Stop): self.capture([])
        self.assertEqual(self.calls,[])
    def test_stale_reservation(self):
        self.reserve()
        with self.assertRaises(p.Stop):
            p.capture(self.state,"123","synthetic-key",get=lambda *_:self.fail("network"),clock=lambda:NOW+dt.timedelta(minutes=4))
    def test_http_redirect_and_429_never_retry(self):
        for code in (302,429,500):
            with self.subTest(code=code),patch.object(p,"build_opener") as opener:
                opener.return_value.open.side_effect=HTTPError("https://example.invalid",code,"synthetic",None,None)
                with self.assertRaisesRegex(p.Stop,f"http_{code}"):
                    p.fetch("tipsport",1,"synthetic-key")
                self.assertEqual(opener.return_value.open.call_count,1)

    def test_legacy_and_recent_share_full_reservations(self):
        (self.state/"pulse-archive/state.json").write_text(json.dumps({"used":{"2026-12":59500}}))
        p.reserve_legacy(self.state,"122",["fortuna-sk"],499,"true",NOW)
        r=self.reserve(cap=1)
        self.assertEqual(r["earlier_reserved_calls"],499)
        with self.assertRaises(p.Stop):
            p.reserve_legacy(self.state,"124",["tipsport"],1,"true",NOW)
    def test_legacy_reservation_cannot_be_recent(self):
        p.reserve_legacy(self.state,"123",["fortuna-sk"],10,"true",NOW)
        with self.assertRaises(p.Stop): self.capture([])
        self.assertEqual(self.calls,[])
    def test_reserved_legacy_preserves_done_and_historical_baseline(self):
        import ttbt_pulse_archive as legacy
        root=self.state/"pulse-archive"
        (root/"state.json").write_text(json.dumps({"used":{"2026-12":5397},
            "books":{"fortuna-sk results":{"done":True,"page":1491}}}))
        calls=[]
        def get(book,feed,n,key):
            calls.append((book,feed,n))
            return {"page":n,feed:[row(str(n))],"hasNextPage":True}
        r=legacy.run(root,"synthetic-key",["fortuna-sk"],NOW,get=get,pause=lambda _:None,
                     tick=lambda:0,reserved_cap=2,wall=lambda:NOW)
        self.assertEqual(calls,[("fortuna-sk","events",1),("fortuna-sk","events",2)])
        self.assertEqual((r["used"],r["actual_calls"],r["aborted"]),(5397,2,False))
        d=json.loads((root/"state.json").read_text())
        self.assertEqual(d["books"]["fortuna-sk results"],{"done":True,"page":1491})
        self.assertEqual(d["used"]["2026-12"],5397)
    def test_reserved_legacy_first_error_stops_every_book_and_feed(self):
        import ttbt_pulse_archive as legacy
        calls=[]
        def get(book,feed,n,key):
            calls.append((book,feed,n))
            raise HTTPError("https://example.invalid",429,"synthetic",None,None)
        r=legacy.run(self.state/"pulse-archive","synthetic-key",["fortuna-sk","nike-sk"],NOW,get=get,
            pause=lambda _:None,tick=lambda:0,reserved_cap=20,wall=lambda:NOW)
        self.assertEqual(calls,[("fortuna-sk","results",1)])
        self.assertEqual((r["used"],r["actual_calls"],r["aborted"]),(5397,1,True))
    def test_legacy_bad_envelope_stops(self):
        import ttbt_pulse_archive as legacy
        r=legacy.run(self.state/"pulse-archive","synthetic-key",["fortuna-sk"],NOW,
            get=lambda *a:{"results":[row()]},pause=lambda _:None,tick=lambda:0,reserved_cap=20,wall=lambda:NOW)
        self.assertEqual((r["actual_calls"],r["aborted"]),(1,True))
    def test_legacy_month_boundary_no_request(self):
        import ttbt_pulse_archive as legacy
        r=legacy.run(self.state/"pulse-archive","synthetic-key",["fortuna-sk"],NOW,
            get=lambda *a:self.fail("network"),pause=lambda _:None,tick=lambda:0,reserved_cap=20,
            wall=lambda:NOW+dt.timedelta(days=6))
        self.assertEqual((r["actual_calls"],r["aborted"]),(0,True))
    def test_crash_after_legacy_claim_is_charged(self):
        (self.state/"pulse-archive/state.json").write_text(json.dumps({"used":{"2026-12":59500}}))
        p.reserve_legacy(self.state,"122",["fortuna-sk"],500,"true",NOW)
        directory, receipt = p.claim(self.state,"122","legacy",NOW)
        self.assertEqual(receipt["max_calls"],500)
        self.assertTrue((directory/"started.json").exists())
        with self.assertRaises(p.Stop): self.reserve(cap=1)
        with self.assertRaises(p.Stop): p.claim(self.state,"122","legacy",NOW)

    def test_native_final_terminal_metadata_preserved(self):
        r=row(settlement={"final":True,"inPlay":False,"state":"final","reason":"status",
                          "source":"nike","finalAt":"2026-12-26T08:45:00Z"},
              moreInfo={"status":"FINISHED","ended":True})
        _,_,item=p.observed(r,NOW)
        self.assertEqual(item["settlement"]["state"],"final")
        self.assertEqual(item["settlement"]["reason"],"status")
        self.assertEqual(item["settlement"]["source"],"nike")
        self.assertEqual(item["moreInfo"]["status"],"FINISHED")
        self.assertEqual(item["settlement"]["finalAt"],"2026-12-26T08:45:00+00:00")
    def test_administrative_void_retired_native_marker_held(self):
        self.reserve()
        bad=row("bad",settlement={"final":True,"inPlay":False,"state":"void","endedHow":"retired"})
        r=self.capture([page(1,[bad,row("good")],False)])
        self.assertEqual((r["kept"],r["held"],r["calls"]),(1,1,1))
        d=json.loads(gzip.decompress((self.path/"held/0001.json.gz").read_bytes()))
        self.assertEqual(d["rows"][0]["settlement"]["state"],"void")
        self.assertEqual(d["rows"][0]["settlement"]["endedHow"],"retired")
        self.assertEqual(d["rows"][0]["heldReason"],"administrative_terminal_marker")
        self.assertNotIn("markets",d["rows"][0])
    def test_native_state_required(self):
        with self.assertRaises(p.Held) as r:
            p.observed(row(settlement={"final":True,"inPlay":False}),NOW)
        self.assertEqual(r.exception.reason,"native_state_not_final")
    def test_unknown_terminal_reason_held_and_redacted(self):
        with self.assertRaises(p.Held) as r:
            p.observed(row(settlement={"final":True,"inPlay":False,"state":"final","reason":"Unknown private marker"}),NOW)
        self.assertEqual(r.exception.record["settlement"]["reason"],"unknown_marker")
        self.assertEqual(r.exception.reason,"unrecognized_terminal_reason")
    def test_live_flag_true_and_nonboolean_held(self):
        for v in (True,1,"true"):
            with self.subTest(v=v),self.assertRaises(p.Held) as r:
                p.observed(row(live=v),NOW)
            self.assertEqual(r.exception.reason,"live_terminal_conflict")
    def test_invalid_equal_or_incomplete_tallies_held(self):
        for pair in ((0,0),(2,2),(2,1),(3,3),(4,4),(5,0)):
            with self.subTest(pair=pair),self.assertRaises(p.Held) as r:
                p.observed(row(score={"home":pair[0],"away":pair[1]},periodScores=None),NOW)
            self.assertEqual(r.exception.reason,"invalid_final_set_score")
    def test_target_best_of_five_rejects_four_set_winner(self):
        with self.assertRaises(p.Held) as r:
            p.observed(row(league="Synthetic TT Elite Series", score={"home":4,"away":0},
                           periodScores={"home":[11]*4,"away":[5]*4}),NOW)
        self.assertEqual(r.exception.reason,"target_best_of_five")
    def test_best_of_seven_requires_valid_complete_set_arithmetic(self):
        base=dict(league="Synthetic world event",score={"home":4,"away":2})
        pts={"home":[11,4,11,11,3,11],"away":[4,11,8,7,11,2]}
        _,_,item=p.observed(row(**base,periodScores=pts),NOW)
        self.assertEqual(item["score"],{"home":4,"away":2})
        for malformed in (None,{"home":[11]*4,"away":[3]*4}, {"home":[12,4,11,11,3,11],"away":[4,11,8,7,11,2]}):
            with self.subTest(pts=malformed),self.assertRaises(p.Held):
                p.observed(row(**base,periodScores=malformed),NOW)
    def test_complete_native_final_no_points_is_result_evidence_only(self):
        _,_,item=p.observed(row(periodScores=None),NOW)
        self.assertEqual(item["score"],{"home":3,"away":1})
        self.assertNotIn("periodScores",item)
    def test_incomplete_or_conflicting_set_points_held(self):
        for pts in ({"home":[11,11],"away":[3,4]},
                    {"home":[11,11,11,11],"away":[4,8,4,3]},
                    {"home":[11,11,7,11],"away":[4,8,11,10]},
                    {"home":[11,11,None,11],"away":[4,8,11,3]}):
            with self.subTest(pts=pts),self.assertRaises(p.Held) as r:
                p.observed(row(periodScores=pts),NOW)
            self.assertEqual(r.exception.reason,"inconsistent_period_scores")
    def test_cancelled_and_retired_native_moreinfo_are_held(self):
        for status in ("CANCELLED","Skreč Synthetic Name"):
            with self.subTest(status=status),self.assertRaises(p.Held) as r:
                p.observed(row(moreInfo={"status":status,"ended":True}),NOW)
            self.assertEqual(r.exception.reason,"administrative_terminal_marker")
            self.assertNotIn("Synthetic Name",str(r.exception.record["moreInfo"]))
    def test_reschedule_and_stale_terminal_held(self):
        with self.assertRaises(p.Held) as r:
            p.observed(row(settlement={"final":True,"inPlay":False,"state":"final",
                                      "postponedAt":"2026-12-26T08:32:00Z"}),NOW)
        self.assertEqual(r.exception.reason,"administrative_schedule_marker")
        with self.assertRaises(p.Held) as r:
            p.observed(row(moreInfo={"scoreStale":True}),NOW)
        self.assertEqual(r.exception.reason,"unconfirmed_terminal_score")
    def test_native_final_score_conflict_held(self):
        with self.assertRaises(p.Held) as r:
            p.observed(row(moreInfo={"resultFinal":"3:2"}),NOW)
        self.assertEqual(r.exception.reason,"conflicting_native_final_score")
    def test_held_identity_repeat_then_valid_stop_and_preserve_earlier_receipt(self):
        self.reserve()
        bad=row("id",moreInfo={"status":"CANCELLED"})
        good=row("id")
        r=self.capture([page(1,[bad],True),page(2,[good],False)])
        self.assertEqual((r["held"],r["kept"],r["status"]),(1,0,"conflicting_repeat"))
        self.assertTrue((self.path/"held/0001.json.gz").exists())
        self.assertFalse((self.path/"pages/0002.json.gz").exists())

    def test_deciding_set_must_be_last(self):
        with self.assertRaises(p.Held) as r:
            p.observed(row(periodScores={"home":[11,11,11,3],"away":[4,8,2,11]}),NOW)
        self.assertEqual(r.exception.reason,"inconsistent_period_scores")
    def test_non_boolean_terminal_flag_is_not_inactive(self):
        for v in (0,"false"):
            with self.subTest(v=v), self.assertRaises(p.Held) as r:
                p.observed(row(moreInfo={"scoreStale":v}),NOW)
            self.assertEqual(r.exception.reason,"unconfirmed_terminal_score")
    def test_hyphenated_target_rejects_bo7(self):
        with self.assertRaises(p.Held) as r:
            p.observed(row(league="Synthetic TT-Cup",score={"home":4,"away":0},
                           periodScores={"home":[11]*4,"away":[5]*4}),NOW)
        self.assertEqual(r.exception.reason,"target_best_of_five")
    def test_midpage_abort_does_not_count_unsaved_held_receipt(self):
        self.reserve()
        r=self.capture([page(1,[row("a",moreInfo={"status":"CANCELLED"}),row("b",sport="tennis")],False)])
        self.assertEqual((r["held"],r["held_by_reason"],r["kept"],r["status"]),(0,{},0,"unexpected_sport"))
        self.assertFalse((self.path/"held/0001.json.gz").exists())

    def test_native_statistics_agreement_retained_separately(self):
        points={"home":[11,11,7,11],"away":[4,8,11,3]}
        _,_,item=p.observed(row(periodScores=points,
                               statistics={"sets":dict(points,homeServe=True),"other":{"odds":1.5}}),NOW)
        self.assertEqual(item["periodScores"],points)
        self.assertEqual(item["statistics"]["sets"],dict(points,homeServe=True))
        self.assertEqual(set(item["statistics"]),{"sets"})
    def test_two_valid_native_point_channels_that_disagree_are_held(self):
        self.reserve()
        points1={"home":[11,11,7,11],"away":[4,8,11,3]}
        points2={"home":[11,11,7,11],"away":[5,8,11,3]}
        bad=row("conflict",periodScores=points1,statistics={"sets":points2,"other":{"odds":1.5}})
        r=self.capture([page(1,[bad,row("good")],False)])
        self.assertEqual((r["kept"],r["held"],r["calls"]),(1,1,1))
        doc=json.loads(gzip.decompress((self.path/"held/0001.json.gz").read_bytes()))
        held=doc["rows"][0]
        self.assertEqual(held["heldReason"],"conflicting_period_sources")
        self.assertEqual(held["periodScores"],points1)
        self.assertEqual(held["statistics"],{"sets":points2})
        self.assertNotIn("markets",held)
    def test_stats_only_exact_valid_points_stay_native(self):
        pts={"home":[11,11,7,11],"away":[4,8,11,3]}
        _,_,item=p.observed(row(periodScores=None,statistics={"sets":pts}),NOW)
        self.assertEqual(item["score"],{"home":3,"away":1})
        self.assertEqual(item["statistics"],{"sets":pts})
        self.assertNotIn("periodScores",item)
    def test_stats_only_invalid_arithmetic_or_tally_is_held(self):
        for pts in ({"home":[11,11],"away":[4,8]},
                    {"home":[11,11,11,11],"away":[4,8,7,3]},
                    {"home":[11,11,7,11],"away":[4,8,11,10]},
                    {"home":[11,11,11,3],"away":[4,8,4,11]},
                    {"home":[11,11,None,11],"away":[4,8,11,3]}):
            with self.subTest(pts=pts),self.assertRaises(p.Held) as r:
                p.observed(row(periodScores=None,statistics={"sets":pts}),NOW)
            self.assertEqual(r.exception.reason,"inconsistent_statistics_sets")
    def test_malformed_stats_not_ignored_when_periods_present(self):
        with self.assertRaises(p.Held) as r:
            p.observed(row(statistics={"sets":"unknown"}),NOW)
        self.assertEqual(r.exception.reason,"conflicting_period_sources")
        self.assertTrue(r.exception.record["statistics"]["sets"]["invalid_sets"])
    def test_stats_only_bo7_requires_complete_legal_arithmetic(self):
        base=dict(league="Synthetic world event",score={"home":4,"away":2},periodScores=None)
        points={"home":[11,4,11,11,3,11],"away":[4,11,8,7,11,2]}
        _,_,item=p.observed(row(**base,statistics={"sets":points}),NOW)
        self.assertEqual(item["score"],{"home":4,"away":2})
        self.assertEqual(item["statistics"]["sets"],points)
        self.assertNotIn("periodScores",item)
        with self.assertRaises(p.Held):
            p.observed(row(**base,statistics={"sets":{"home":[11]*4,"away":[5]*4}}),NOW)
    def test_empty_stats_do_not_claim_points_or_overwrite_periods(self):
        _,_,item=p.observed(row(statistics={"sets":{"home":[],"away":[]}}),NOW)
        self.assertEqual(item["statistics"]["sets"],{"home":[],"away":[]})
        self.assertTrue(item["periodScores"]["home"])
    def test_native_stats_shape_conflict_even_same_length(self):
        points={"home":[11,11,7,11],"away":[4,8,11,3]}
        flipped={"home":[4,8,11,3],"away":[11,11,7,11]}
        with self.assertRaises(p.Held) as r:
            p.observed(row(periodScores=points,statistics={"sets":flipped}),NOW)
        self.assertEqual(r.exception.reason,"conflicting_period_sources")

if __name__=="__main__":
    unittest.main()
