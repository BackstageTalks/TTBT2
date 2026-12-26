import datetime as dt
import unittest
from collections import Counter

from ttbt import UTC, competitor_keys
from ttbt_official_elite import list_tournaments, local_to_utc, parse_tournament, verified_score

HEAD = ("<table><thead><tr><th>Nr</th><th>Godzina</th><th>Zawodnik 1</th><th>Wynik</th>"
        "<th>Zawodnik 2</th></tr></thead><tbody>")


def row(n,t,score):
    return (f'<tr><td>{n}</td><td>{t}</td>'
            '<td><a href="?ttes_player=123">Zelvoro, Jan</a></td>'
            f'<td>{score}</td><td><a href="?ttes_player=456">Voryxo, Anavo</a></td></tr>')


class TestOfficial(unittest.TestCase):
    def test_midnight_and_utc_rollover(self):
        raw = HEAD + row(1,"23:50","–") + row(2,"00:20","–") + row(3,"02:00","–") + "</tbody></table>"
        counts = Counter()
        p = parse_tournament(raw,"45",dt.datetime(2026,12,21,23),dt.datetime(2026,12,21,11,tzinfo=UTC),counts)
        self.assertEqual([x.time.isoformat() for x in p],
                         ["2026-12-21T22:50:00+00:00","2026-12-21T23:20:00+00:00","2026-12-22T01:00:00+00:00"])
        self.assertEqual((p[0].name_a,p[0].player_a_id),("Jan Zelvoro","official-elite:123"))
        self.assertEqual(p[0].fixture()[6:8], ["",""])

    def test_score_requires_valid_detail_and_end_of_match(self):
        self.assertEqual(verified_score("3:1","11:5, 12:10, 9:11, 11:2"),(3,1))
        self.assertIsNone(verified_score("3:1","11:5, 12:10, 11:5, 2:11"))
        self.assertIsNone(verified_score("3:0","11:10, 12:10, 11:5"))
        self.assertIsNone(verified_score("3:0",None))
        self.assertIsNone(verified_score("3:3","11:5, 12:10, 11:5"))

    def test_disagreeing_details_are_not_fixtures(self):
        raw = HEAD + row(1,"13:00",'3:0<div class="ttes-muted">11:5, 4:11, 11:8</div>') + "</tbody></table>"
        counts = Counter()
        p = parse_tournament(raw,"45",dt.datetime(2026,12,21,13),dt.datetime(2026,12,21,13,tzinfo=UTC),counts)
        self.assertEqual(p,[])
        self.assertEqual(counts["unclassified_or_inconsistent_score"],1)

    def test_ambiguous_or_nonexistent_dst_is_rejected(self):
        with self.assertRaises(ValueError):
            local_to_utc(dt.datetime(2026,10,25,2,30))
        with self.assertRaises(ValueError):
            local_to_utc(dt.datetime(2026,3,29,2,30))

    def test_list_links_and_semantic_schema(self):
        raw = ('<article class="event"><div class="date">2026-12-21 · 23:00</div>'
               '<a href="/tournaments/?ttes_tournament=45&#038;tees_mod_page=2">More</a></article>')
        self.assertEqual(list_tournaments(raw),{"45":dt.datetime(2026,12,21,23)})

    def test_namespaced_ids_not_accidental_name_merge(self):
        a,b = competitor_keys("Sam","Sam","example:1","example:2")
        self.assertNotEqual(a,b)
        with self.assertRaises(ValueError):
            competitor_keys("Sam","Sam","example:1","")


if __name__ == "__main__":
    unittest.main()
