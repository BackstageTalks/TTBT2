import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError

from ttbt import parse_time
from ttbt_pulse_daily import LEAGUE, capture, choose_key, plan
from ttbt_pulsescore import normalize

AT = parse_time("2026-12-21T05:30:00Z")


class FakeResponse(io.BytesIO):
    status=200

    def __init__(self,body):
        super().__init__(gzip.compress(json.dumps(body).encode()))
        self.headers={"Content-Encoding":"gzip","x-ratelimit-remaining":"0","x-ratelimit-reset":"1"}


class FakeOpen:
    def __init__(self,*responses):
        self.items=list(responses)
        self.calls=[]

    def open(self,request,timeout):
        self.calls.append((request.full_url,dict(request.header_items()),timeout))
        out=self.items.pop(0)
        if isinstance(out,Exception):
            raise out
        return FakeResponse(out)


def board():
    return {"total":0,"events":[]}


def page():
    return {"page":1,"limit":20,"hasNextPage":True,"results":[]}


class DailyTests(unittest.TestCase):
    def test_board_can_grow_without_accepting_truncation(self):
        from ttbt_pulse_daily import validated_shape
        body = {"total":60,"events":[{"sport":"table_tennis","league":LEAGUE}]*60}
        self.assertEqual(validated_shape(body,"events"),60)
        body["total"] += 1
        with self.assertRaises(ValueError):
            validated_shape(body,"events")

    def test_exact_urls_and_two_only(self):
        p=plan()
        self.assertEqual(len(p),2)
        self.assertIn("Czech%20Liga%20Pro%20-%20mu%C5%BEi/events?page=1&limit=30",p[0]["url"])
        self.assertIn("sport=table-tennis&league=Czech+Liga+Pro+-+mu%C5%BEi&final=true&page=1&limit=20",p[1]["url"])
        self.assertNotIn("secret",json.dumps(p).lower())

    def test_one_key_and_no_unconfigured_claim(self):
        self.assertEqual(choose_key({"PULSE_BT":"b","PULSE_M":""}),("BT","b"))
        with self.assertRaises(ValueError):
            choose_key({"PULSE_PRO":"p","PULSE_M":"m"})
        with self.assertRaises(ValueError):
            choose_key({"PULSE_PRO":" m"})
        with tempfile.TemporaryDirectory() as work:
            opener=FakeOpen()
            with self.assertRaisesRegex(ValueError,"exactly one"):
                capture(work,{},opener=opener,now=lambda:AT,pause=lambda _:None)
            self.assertEqual(list(Path(work).iterdir()),[])
            self.assertFalse(opener.calls)

    def test_two_successes_and_no_repeat_and_adapter_compatible(self):
        with tempfile.TemporaryDirectory() as work:
            opener=FakeOpen(board(),page())
            m=capture(work,{"PULSE_PRO":"secret-m"},
                      opener=opener,now=lambda:AT,pause=lambda _:None)
            folder=Path(work)/"czech-fortuna-sk-2026-12-21"
            self.assertEqual(m["status"],"complete")
            self.assertEqual(len(opener.calls),2)
            self.assertTrue(all(c[1].get("X-secret")=="secret-m" for c in opener.calls))
            self.assertNotIn("secret-m",json.dumps(m))
            self.assertEqual(m["attempts"][1]["rows"],0)
            self.assertEqual(len(normalize([folder/"board.json",folder/"results.json"],"czech",AT)[0]),0)
            with self.assertRaisesRegex(ValueError,"already claimed"):
                capture(work,{"PULSE_PRO":"secret-m"},opener=opener,now=lambda:AT,pause=lambda _:None)
            self.assertEqual(len(opener.calls),2)

    def test_stop_on_429_no_d_and_no_retry(self):
        with tempfile.TemporaryDirectory() as work:
            opener=FakeOpen(HTTPError("https://unused",429,"ignored",{},None))
            m=capture(work,{"PULSE_PRO":"m"},
                      opener=opener,now=lambda:AT,pause=lambda _:None)
            self.assertEqual(m["status"],"stopped_http")
            self.assertEqual(m["attempts"][0]["http_status"],429)
            self.assertEqual(len(opener.calls),1)
            self.assertEqual(opener.calls[0][1].get("X-secret"),"m")

    def test_preserve_first_success_on_transport_failure(self):
        with tempfile.TemporaryDirectory() as work:
            opener=FakeOpen(board(),URLError("timeout"))
            m=capture(work,{"PULSE_PRO":"d"},opener=opener,now=lambda:AT,pause=lambda _:None)
            self.assertEqual(m["status"],"stopped_transport_or_storage")
            folder=Path(work)/"czech-fortuna-sk-2026-12-21"
            self.assertTrue((folder/"board.json").is_file())
            self.assertTrue((folder/"attempt-2.json").is_file())
            self.assertFalse((folder/"results.json").exists())
            self.assertEqual(len(opener.calls),2)

    def test_long_reset_skips_second(self):
        class LongReset(FakeOpen):
            def open(self,*args,**kwargs):
                response=super().open(*args,**kwargs)
                response.headers["x-ratelimit-reset"]="3600"
                return response
        with tempfile.TemporaryDirectory() as work:
            opener=LongReset(board())
            m=capture(work,{"PULSE_PRO":"m"},opener=opener,now=lambda:AT,pause=lambda _:None)
            self.assertEqual(len(opener.calls),1)
            self.assertEqual(m["status"],"stopped_rate_budget")

    def test_malformed_league_skips_second(self):
        with tempfile.TemporaryDirectory() as work:
            opener=FakeOpen({"total":1,"events":[{"sport":"table_tennis","league":"Setka Cup"}]})
            m=capture(work,{"PULSE_PRO":"m"},opener=opener,now=lambda:AT,pause=lambda _:None)
            self.assertEqual(len(opener.calls),1)
            self.assertEqual(m["status"],"stopped_invalid_response")


if __name__=="__main__":
    unittest.main()
