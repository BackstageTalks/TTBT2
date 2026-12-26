import datetime as dt
import io
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from ttbt import UTC
from ttbt_elite_backfill import Blocked, Site, list_archives, parse_archive, run

NOW = dt.datetime(2025,12,21,20,tzinfo=UTC)
N = {900001:"Vexalto, Aldor",900002:"Vornex, Mivon",900003:"Nexalo, Jorvo"}


def link(p):
    return f'<a href="https://x/ranking-test/?ttes_player={p}">{N[p]}</a>'


def page(rows, table):
    a = "".join(f"<tr><td>{i}</td><td>{link(p)}</td>"+"".join(f"<td>{v}</td>" for v in t)
                +"<td>4:14 (0.29)</td><td><strong>1</strong></td></tr>" for i,(p,t) in enumerate(table.items(),1))
    b = "".join(f"<tr><td>{t}</td><td>{link(x)}</td><td><strong>{s}</strong></td><td>{link(y)}</td></tr>"
                for t,x,s,y in rows)
    return f"<article><table>{a}</table><table><tr><th>Time</th></tr>{b}</table></article>"


ROWS = [("01:30",900001,"1 : 3",900002),("01:55",900003,"3 : 2",900002),("02:20",900001,"3 : 1",900003)]
TABLE = {900001:(1,1,4,4),900002:(1,1,5,4),900003:(1,1,4,5)}
CARD = ('<article class="event"><span>Archive</span><div>2025-10-18</div><h3>9999. Result 18.10.2025</h3>'
        '<a href="?ttes_archive=9900001&amp;ttes_mod_date=2025-10-18">x</a></article>')


class BackfillTest(unittest.TestCase):
    def parse(self, rows=ROWS, table=TABLE, day=dt.date(2025,10,18)):
        c = Counter()
        return parse_archive(page(rows,table),"9900001",day,NOW,c),c

    def test_night_is_next_calendar_day(self):
        rows,c = self.parse()
        self.assertEqual(rows[0][1],"2025-10-18T23:30:00+00:00")
        self.assertEqual(rows[0][2:10],["Aldor Vexalto","Mivon Vornex",1,3,"TT Elite Series","final",
                                       "official-elite:900001","official-elite:900002"])
        self.assertEqual(c["archive_verified"],1)

    def test_evening_rolls_over_midnight(self):
        rows,_ = self.parse([("23:55",*ROWS[0][1:]),("00:20",*ROWS[1][1:]),("00:40",*ROWS[2][1:])],
                            day=dt.date(2025,6,16))
        self.assertEqual([r[1][:16] for r in rows],["2025-06-16T21:55","2025-06-16T22:20","2025-06-16T22:40"])

    def test_standings_mismatch_is_quarantined(self):
        rows,c = self.parse(table={**TABLE,900002:(2,0,6,1)})
        self.assertEqual((rows,c["archive_quarantined"]),([],1))

    def test_bad_score_is_quarantined(self):
        self.assertEqual(self.parse([("01:30",900001,"2 : 1",900002),*ROWS[1:]])[0],[])

    def test_set_points(self):
        raw = page(ROWS,TABLE).replace("1 : 3</strong>",'1 : 3</strong><div class="ttes-set-points">11:8 · 7:11 · 6:11 · 9:11</div>')
        raw = raw.replace("3 : 2</strong>",'3 : 2</strong><div class="ttes-set-points">9:11 · 7:11</div>')
        games,c = {},Counter()
        self.assertEqual(len(parse_archive(raw,"1",dt.date(2025,10,18),NOW,c,games)),3)
        self.assertEqual(games,{"official-elite-archive:1:1":[(11,8),(7,11),(6,11),(9,11)]})
        self.assertEqual((c["archive_points_inconsistent"],c["archive_points_missing"]),(1,1))

    def test_listing(self):
        self.assertEqual(list_archives(CARD),{"9900001":dt.date(2025,10,18)})

    def test_run_resumes_and_repeats_identically(self):
        calls = []
        def opener(url,timeout):
            calls.append(url)
            return io.BytesIO((CARD if "ttes_archive" not in url else page(ROWS,TABLE)).encode())
        with tempfile.TemporaryDirectory() as t:
            out = Path(t)
            (out/"pages").mkdir()
            go = lambda: run(out,dt.date(2025,10,18),dt.date(2025,10,18),
                             Site(out/"pages",0,opener,lambda s:None),NOW+dt.timedelta(days=3650))
            first = go()
            body = (out/"archive.json").read_bytes()
            self.assertEqual((first["archive_matches"],len(calls)),(3,2))
            self.assertEqual(go()["requests"],0)
            self.assertEqual((out/"archive.json").read_bytes(),body)
            self.assertEqual(len(json.loads(body)),3)

    def test_verification_page_stops(self):
        with tempfile.TemporaryDirectory() as t:
            site = Site(Path(t),0,lambda u,timeout:io.BytesIO(b"<title>One moment, please...</title>"),lambda s:None)
            with self.assertRaises(Blocked):
                site.get("u","x")
            self.assertEqual(list(Path(t).iterdir()),[])


if __name__=="__main__":
    unittest.main()
