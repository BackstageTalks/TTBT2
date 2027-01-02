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
def match_page(hour="14:00",ordinal="1"):
    return f'<table><tr><th>Zawodnik 1</th><th>Zawodnik 2</th><th>Wynik</th></tr><tr><td>{ordinal}</td><td>{hour}</td><td><a href="?ttes_player=1">A</a></td><td>–</td><td><a href="?ttes_player=2">B</a></td></tr></table>'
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
            (self.pages/f"event-{tid}.html").write_text(match_page())
        for p in self.pages.iterdir():os.utime(p,(NOW.timestamp(),NOW.timestamp()))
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
    def test_malformed_listing_and_page_with_skipped_row(self):
        p=self.pages/f"day-{m._days(NOW)[0]}-1.html"
        p.write_text(p.read_text()+'<article class="event">malformed</article>');os.utime(p,(NOW.timestamp(),NOW.timestamp()))
        self.assertFalse(self.make())
        p.write_text(listing(m._days(NOW)[0],"11")*2);os.utime(p,(NOW.timestamp(),NOW.timestamp()));self.assertFalse(self.make())
        p.write_text(listing(m._days(NOW)[0],"11"));os.utime(p,(NOW.timestamp(),NOW.timestamp()))
        p=self.pages/"event-12.html"
        for bad in ("not a match table",match_page(ordinal="x"),match_page().replace("</table>","<tr>broken</tr></table>"),match_page().replace("</table>","<tr><td>broken</td></tr></table>"),match_page().replace("</table>",match_page().split("</tr>")[1]+"</tr></table>")):
            p.write_text(bad);os.utime(p,(NOW.timestamp(),NOW.timestamp()));self.assertFalse(self.make())
    def test_actual_page_membership_and_original_mtime(self):
        self.rows["official-elite:11:1"][1]=(NOW+dt.timedelta(hours=4)).isoformat();self.write_rows()
        self.assertFalse(self.make())
        self.rows["official-elite:11:1"]=card();self.write_rows()
        p=self.pages/"event-11.html";os.utime(p,((NOW-dt.timedelta(seconds=1)).timestamp(),)*2)
        self.assertFalse(self.make())
    def test_oldest_observation_not_checked_ttl(self):
        self.assertTrue(m.make(self.root,self.pages,self.rows,NOW,NOW+dt.timedelta(minutes=45),{"11","12"}))
        self.assertFalse(m.usable(self.root,NOW+dt.timedelta(minutes=120),m.REUSE))
        self.assertTrue(m.usable(self.root,NOW+dt.timedelta(minutes=119),m.CURRENT))
    def test_cached_mode_disables_new_locks(self):
        import ttbt_issue_guard as guard
        from unittest.mock import patch
        with patch.object(guard,"load",side_effect=[{"x":{"quotes":[]}},{}]),patch.object(guard,"fresh_frozen_forecasts",return_value={"x"}),patch.object(guard,"write_once") as write:
            self.assertEqual(guard.prepare(self.root,self.pages,NOW,NOW-dt.timedelta(minutes=1),cached_schedule=True),{"x"})
            self.assertEqual(write.call_args.args[1]["locks"],[])
            self.assertEqual(set(write.call_args.args[1]["prior"]),{"x"})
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
