import datetime as dt
import io
import json
import unittest
from pathlib import Path
from urllib.error import HTTPError
from scoraline_probe import ODDS, TT, books, count_events, run

DAY = dt.date(2026, 12, 28)
NEXT = dt.date(2026, 12, 30)


def event(ident, day, status="finished", a=3, b=1):
    return dict(id=ident, status=status, scheduled_start=f"{day}T10:00:00Z", extra={"period_scores": {"1": "x"}},
                participants=[dict(side="home", participant_id=1, name="Secret One", score=a),
                              dict(side="away", participant_id=2, name="Secret Two", score=b)])


class ScoralineProbe(unittest.TestCase):
    def test_counts(self):
        payload = dict(events=[event(1, DAY), event(1, DAY), event(2, NEXT), event(3, DAY, a=1, b=1), {}])
        counts, ids = count_events(payload, DAY, "finished")
        self.assertEqual((counts["matches"], counts["valid_set_scores"], counts["duplicates"]), (2, 1, 1))
        self.assertEqual((counts["malformed"], counts["other_day_or_status"], ids), (1, 1, [1, 3]))
        with self.assertRaises(ValueError):
            count_events({"error": "x"}, DAY, "finished")

    def test_four_requests_and_no_match_data_in_the_report(self):
        asked = []

        def get(host, path):
            asked.append((host, path))
            if host == TT:
                return dict(events=[event(7, NEXT, "scheduled")] if "scheduled" in path else [event(7, DAY)])
            if path == "/v1/sports":
                return [{"slug": "table_tennis"}]
            return {"odds": [{"bookmaker": "book", "jurisdiction": "xx", "opening": {"home": 1.87}}]}
        report = run(get, DAY, NEXT)
        self.assertEqual([h for h, _ in asked], [TT, TT, ODDS, ODDS])
        text = json.dumps(report)
        self.assertNotIn("Secret", text)
        self.assertNotIn("1.87", text)
        self.assertEqual(report["steps"]["odds_one_match"], {"bookmakers": [["book", "xx"]]})

    def test_refusal_stops_that_product(self):
        asked = []

        def get(host, path):
            asked.append(host)
            raise HTTPError("https://x.test", 403, "no", {}, io.BytesIO(b'{"message":"plan"}'))
        report = run(get, DAY, NEXT)
        self.assertEqual(asked, [TT, ODDS])
        self.assertEqual(report["steps"]["results"]["http_status"], 403)

    def test_one_key_only(self):
        text = Path(".github/workflows/scoraline-manual.yml").read_text()
        self.assertEqual(text.count("SCORALINE_KEY:"), 1)
        self.assertEqual(books({"a": 1}), [])


if __name__ == "__main__":
    unittest.main()
