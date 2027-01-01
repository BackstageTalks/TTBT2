import datetime as dt
import io,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from urllib.error import HTTPError
import ttbt_schedule_receipt as m
from ttbt_daily_health import official

NOW=dt.datetime(2027,1,1,10,tzinfo=dt.timezone.utc)
def card(uid="official-elite:11:1",start=None,seen=NOW):
    return [uid,(start or NOW+dt.timedelta(hours=3)).isoformat(),"A","B",None,None,"TT Elite Series","scheduled",
            "official-elite:1","official-elite:2",seen.isoformat(),m.SOURCE+uid.split(":")[1]]
def listing(day,tid):
    return f'<article class="event"><a href="?ttes_tournament={tid}">x</a><span class="date">{day} · 11:00</span></article>'
class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.pages=self.root/"pages";self.pages.mkdir()
        self.rows={"official-elite:11:1":card()}
        self.write_rows()
        for day,tid in zip(m._days(NOW),("11","12")):
            (self.pages/f"day-{day}-1.html").write_text(listing(day,tid))
            (self.pages/f"event-{tid}.html").write_text("actual read fixture")
    def write_rows(self):
        (self.root/"official.json").write_text(json.dumps(self.rows))
    def make(self):
        return m.make(self.root,self.pages,self.rows,NOW,NOW+dt.timedelta(seconds=5),{"11","12"})
    def test_exact_fresh_and_ttl(self):
        self.assertTrue(self.make())
        earlier=NOW+dt.timedelta(minutes=20)
        self.assertTrue(m.usable(self.root,earlier,m.REUSE))
        self.assertFalse(m.usable(self.root,NOW+dt.timedelta(minutes=76),m.REUSE))
        self.assertTrue(m.usable(self.root,NOW+dt.timedelta(minutes=76),m.CURRENT))
        self.assertFalse(m.usable(self.root,NOW+dt.timedelta(minutes=121),m.CURRENT))
    def test_missing_expected_day_or_page(self):
        (self.pages/f"day-{m._days(NOW)[1]}-1.html").unlink()
        self.assertFalse(self.make())
        self.assertFalse(m.usable(self.root,NOW+dt.timedelta(minutes=1),m.REUSE))
    def test_omitted_tournament_and_foreign_row(self):
        self.assertFalse(m.make(self.root,self.pages,self.rows,NOW,NOW+dt.timedelta(seconds=1),set()))
        self.rows["official-elite:11:1"][11]="https://foreign.invalid/"
        self.assertFalse(self.make())
    def test_changed_moved_or_new_row_and_quarantine(self):
        self.assertTrue(self.make())
        current=NOW+dt.timedelta(minutes=10)
        for k,v in ((1,(NOW+dt.timedelta(hours=2)).isoformat()),(8,"official-elite:3"),(10,(NOW+dt.timedelta(minutes=1)).isoformat()),(7,"final")):
            original=self.rows["official-elite:11:1"][:];self.rows["official-elite:11:1"][k]=v;self.write_rows()
            self.assertFalse(m.usable(self.root,current,m.REUSE))
            self.rows["official-elite:11:1"]=original;self.write_rows()
        self.rows["official-elite:11:2"]=card("official-elite:11:2",NOW+dt.timedelta(hours=2));self.write_rows()
        self.assertFalse(m.usable(self.root,current,m.REUSE))
        del self.rows["official-elite:11:2"];self.write_rows()
        (self.root/"official-quarantine.json").write_text(json.dumps({"schema":1,"tournaments":{"11":"FINAL_CONFLICT"}}))
        self.assertFalse(m.usable(self.root,current,m.REUSE))
    def test_default_off_never_cache(self):
        out=io.StringIO();read=Mock(return_value="COMPLETE")
        with patch.dict(os.environ,{},clear=True),patch("ttbt_daily_health.usable",side_effect=AssertionError("OFF cache read")):
            official(self.root,self.pages,NOW,out,read=read)
        read.assert_called_once();self.assertIn("COMPLETE",out.getvalue())
    def test_preflight_skip_and_429_fail_closed(self):
        out=io.StringIO();read=Mock(side_effect=HTTPError("https://example.invalid",429,"",{},None))
        with patch.dict(os.environ,{"TTBT_OFFICIAL_DAILY_CACHE":"on"},clear=True),patch("ttbt_daily_health.usable",return_value=NOW-dt.timedelta(minutes=1)):
            official(self.root,self.pages,NOW,out,read=read)
        read.assert_not_called();self.assertIn("PARTIAL_CACHED_SCHEDULE",out.getvalue())
        self.assertEqual((self.pages/"refresh-started").read_text(),(NOW-dt.timedelta(minutes=1)).isoformat())
        out=io.StringIO()
        with patch.dict(os.environ,{"TTBT_OFFICIAL_DAILY_CACHE":"on"},clear=True),patch("ttbt_daily_health.usable",return_value=False):
            with self.assertRaises(HTTPError):official(self.root,self.pages,NOW,out,read=read)
        read.assert_called_once();self.assertIn("FAILED_HTTP_429_NO_VALID_RECEIPT",out.getvalue())
    def test_429_exact_fallback_only_no_retry(self):
        out=io.StringIO();read=Mock(side_effect=HTTPError("https://example.invalid",429,"",{},None))
        with patch.dict(os.environ,{"TTBT_OFFICIAL_DAILY_CACHE":"on"},clear=True),patch("ttbt_daily_health.usable",side_effect=[False,NOW-dt.timedelta(minutes=80)]):
            official(self.root,self.pages,NOW,out,read=read)
        read.assert_called_once();self.assertIn("PARTIAL_CACHED_SCHEDULE",out.getvalue())
        self.assertEqual((self.pages/"refresh-started").read_text(),(NOW-dt.timedelta(minutes=80)).isoformat())
    def test_no_cache_fallback_on_validation_or_403(self):
        for exc in (ValueError("validation"),HTTPError("https://example.invalid",403,"",{},None)):
            out=io.StringIO();read=Mock(side_effect=exc)
            with patch.dict(os.environ,{"TTBT_OFFICIAL_DAILY_CACHE":"on"},clear=True),patch("ttbt_daily_health.usable",side_effect=[False,AssertionError("fallback disallowed")]):
                with self.assertRaises(type(exc)):official(self.root,self.pages,NOW,out,read=read)
            read.assert_called_once()
if __name__=="__main__":unittest.main()
