import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest.mock import patch

import sportmicro_elite_probe as p
from ttbt_sap_identity_pilot import Stop

STAMP = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)
POINTS = ((11, 5), (11, 7), (11, 8))
NAMES = ("Adam Novak", "Peter Polak")


def ref(mid=1, time=STAMP, points=POINTS, names=NAMES, ids=("off:1", "off:2")):
    return dict(id=str(mid), time=time, names=tuple(map(p.normalize_name, names)),
                players=ids, score=(3, 0), points=points)


def event(mid=1, time=STAMP, names=NAMES, ids=(101, 102), reverse=False):
    a = dict(current=3, period_1=11, period_2=11, period_3=11)
    b = dict(current=0, period_1=5, period_2=7, period_3=8)
    if reverse:
        a, b = b, a
        names, ids = names[::-1], ids[::-1]
    return {
        "id": mid, "tournament_id": 88, "league_id": 11528, "league_name": "TT Elite Series",
        "class_name": "Poland", "start_time": time.isoformat(),
        "status_type": "finished", "status": {"type": "finished", "reason": "Ended"},
        "home_team_id": ids[0], "away_team_id": ids[1], "home_team_name": names[0],
        "away_team_name": names[1], "home_team_score": a, "away_team_score": b,
    }


def capture(*pages):
    return {"provider": "sportmicro-direct", "day": p.DAY,
            "pages": [{"offset": 50*i, "http_status": 200, "rows": r} for i, r in enumerate(pages)]}


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.later = STAMP.replace(hour=13)
        self.refs = [ref(), ref(2, self.later, None)]
        self.rows = [event(), event(2, self.later, reverse=True)]

    def test_exact_oriented_anchored(self):
        c = p.audit(self.refs, self.rows)
        self.assertEqual(c["exact_point_anchor"], 1)
        self.assertEqual(c["anchored_gap_candidates"], 1)
        self.assertEqual(c["gaps_remaining_if_approved"], 0)

    def test_gap_without_anchor(self):
        c = p.audit(self.refs, self.rows[1:])
        self.assertEqual(c["held_unproven_player_id"], 1)
        self.assertEqual(c["gaps_remaining_if_approved"], 1)

    def test_conflicting_native_identity(self):
        self.rows[1]["away_team_id"] = 103
        c = p.audit(self.refs, self.rows)
        self.assertEqual(c["held_unproven_player_id"], 1)
        self.assertEqual(c["conflicting_official_players"], 1)

    def test_bad_anchor_not_support(self):
        self.rows[0]["away_team_score"]["period_1"] = 4
        c = p.audit(self.refs, self.rows)
        self.assertEqual(c["anchor_points_conflict"], 1)
        self.assertEqual(c["held_unproven_player_id"], 1)

    def test_invalid_point_and_not_ended(self):
        self.rows[0]["away_team_score"]["period_1"] = 10
        self.rows[1]["status"]["reason"] = "Retired"
        self.assertEqual(p.audit(self.refs, self.rows)["unusable"], 2)

    def test_extra_set(self):
        self.rows[0]["home_team_score"]["period_4"] = 0
        self.assertEqual(p.audit(self.refs, self.rows)["unusable"], 1)

    def test_duplicate_provider_id_quarantines_snapshot(self):
        self.rows[1]["id"] = 1
        with self.assertRaises(Stop):
            p.audit(self.refs, self.rows)

    def test_wrong_league_quarantines_snapshot(self):
        self.rows[1]["league_id"] = 1785
        with self.assertRaises(Stop):
            p.audit(self.refs, self.rows)

    def test_wrong_date_quarantines_snapshot(self):
        self.rows[1]["start_time"] = STAMP.replace(day=17).isoformat()
        with self.assertRaises(Stop):
            p.audit(self.refs, self.rows)

    def test_no_fuzzy_identity(self):
        self.rows[1]["away_team_name"] = "Adam Nowak"
        self.assertEqual(p.audit(self.refs, self.rows)["unmatched_provider"], 1)

    def test_duplicate_signature_not_joined(self):
        self.rows.append(event(3, self.later))
        c = p.audit(self.refs, self.rows)
        self.assertEqual(c["ambiguous"], 2)
        self.assertEqual(c["gaps_remaining_if_approved"], 1)

    def test_valid_capture(self):
        self.assertEqual(p.parse_pages(capture([event()])), ([event()], 1))

    def test_no_continuation_after_short_page(self):
        with self.assertRaises(Stop):
            p.parse_pages(capture([], []))

    def test_incomplete_capture(self):
        with self.assertRaises(Stop):
            p.parse_pages(capture(*([[event()]*50]*8)))

    def test_cap(self):
        with self.assertRaises(Stop):
            p.parse_pages(capture(*([[]]*9)))

    def test_non_success_status(self):
        c = capture([])
        c["pages"][0]["http_status"] = 429
        with self.assertRaises(Stop):
            p.parse_pages(c)

    def test_offset(self):
        c = capture([])
        c["pages"][0]["offset"] = 50
        with self.assertRaises(Stop):
            p.parse_pages(c)

    @patch.object(p, "read_archive", side_effect=ValueError("private secret"))
    def test_cli_no_exception_text(self, _):
        o = io.StringIO()
        with redirect_stdout(o):
            self.assertEqual(p.main(["--archive", "a", "--inventory", "i", "--capture", "c"]), 1)
        self.assertNotIn("secret", o.getvalue())
        self.assertIn('"canonical_write": false', o.getvalue())


if __name__ == "__main__":
    unittest.main()
