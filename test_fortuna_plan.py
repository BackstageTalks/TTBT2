import unittest
from datetime import datetime
from ttbt_fortuna_plan import proposal


class TestReplacement(unittest.TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2027-01-01T10:00+01:00")
        self.slots = [{"at": f"2027-01-01T{hour}:45+01:00", "book": "leagues"} for hour in range(17, 22)]
        self.target = self.slots[2]["at"]
        self.plan = dict(complete=True, month="2027-01", slots=self.slots)

    def test_exact_cap(self):
        out = proposal(self.plan, self.target, 490, self.now)
        self.assertEqual(out["reserve"], 0)
        self.assertEqual(out["additional_slots"], 0)
        self.assertEqual(out["after"]["inputs"]["book"], "fortuna")
        self.assertEqual(self.slots[2]["book"], "leagues")

    def test_holds(self):
        for changed in [dict(complete=False), dict(month="2026-12"), dict(slots=self.slots[:-1]),
                        dict(slots=self.slots + self.slots[:1]), dict(slots=self.slots[1:]),
                        dict(slots=self.slots + [dict(at="2027-01-01T22:15+01:00", book="daily")])]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                proposal({**self.plan, **changed}, self.target, 490, self.now)

    def test_wrong_target(self):
        for target in ["2027-01-01T18:45Z", "2027-01-01T19:44+01:00", "2027-01-01T19:45"]:
            with self.assertRaises(ValueError):
                proposal(self.plan, target, 0, self.now)
        self.slots[2]["book"] = "fortuna"
        with self.assertRaises(ValueError):
            proposal(self.plan, self.target, 0, self.now)
