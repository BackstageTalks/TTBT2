from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from ttbt_clock import missing


class ClockTest(unittest.TestCase):
    def test_only_recent_missing_dispatch(self):
        now = datetime(2026, 12, 31, 10, 8, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            previous = [{"created_at":"2026-12-31T08:45:23Z"}]
            self.assertIsNone(missing(now, [], root))
            self.assertEqual(missing(now, previous, root), "2026-12-31T09:45:00+00:00")
            for delta in (-10, 6, 780):
                self.assertIsNone(missing(now + timedelta(minutes=delta), previous, root))
            for status in ("queued", "failure", "success"):
                self.assertIsNone(missing(now, previous + [{"created_at":"2026-12-31T09:45:33Z",
                                                 "status":status}], root))
            # The next Tipsport dispatch is unrelated.
            other = previous + [{"created_at":"2026-12-31T10:00:25Z"}]
            self.assertTrue(missing(now, other, root))
            (root/"2026-12-31-h1108.calls").write_text('{"book":"fortuna"}')
            self.assertIsNone(missing(now, other, root))
