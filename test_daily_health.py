import io
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock
from contextlib import redirect_stdout
from scripts.daily_alert import alert, seen


class AlertTests(unittest.TestCase):
    def test_daily_marker(self):
        get = Mock(side_effect=[
            {"workflow_runs": [{"status":"in_progress"}, {"status":"completed", "id":12}]},
            {"jobs":[{"check_run_url":"https://example.invalid/check-runs/34"}]},
            [{"message":"other"}, {"message":"same"}]])
        self.assertTrue(seen("daily.yml", "same", datetime(2026,12,30,12,tzinfo=timezone.utc), get))
        self.assertIn("2026-12-29T23:00:00Z", get.call_args_list[0].args[0])
        self.assertIn("/check-runs/34/annotations", get.call_args.args[0])

    def test_repeat_and_outage(self):
        output = io.StringIO()
        with redirect_stdout(output):
            alert("daily.yml", "TIMEOUT", lookup=Mock(return_value=True))
            alert("daily.yml", "TIMEOUT", lookup=Mock(side_effect=OSError("sensitive")))
        self.assertEqual(output.getvalue().count("::error::"), 1)
        self.assertNotIn("sensitive", output.getvalue())

from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.error import HTTPError
from ttbt_daily_health import official, notify


class HealthTests(unittest.TestCase):
    def test_rate_limit_single_request(self):
        read = Mock(side_effect=HTTPError("private",429,"secret",{},None))
        out = io.StringIO()
        with TemporaryDirectory() as tmp, self.assertRaises(HTTPError):
            official(None, Path(tmp), datetime.now(timezone.utc), out, read)
        self.assertEqual(out.getvalue(), "health=FAILED_HTTP_429\n")
        read.assert_called_once()

    def test_partial_and_unknown(self):
        send = Mock()
        notify("COMPLETE", False, send)
        send.assert_not_called()
        notify("PARTIAL_CONFLICT", False, send)
        send.assert_called_once_with("daily.yml", "PARTIAL_CONFLICT", "warning")
        notify("FAILED_private", True, send)
        send.assert_called_with("daily.yml", "DAILY_FAILED")

    def test_readback_before_dispatch(self):
        text = Path(".github/workflows/daily.yml").read_text()
        save = text.split("- name: Save private results")[1].split("- name: Publish to BlinQ")[0]
        self.assertEqual(save.count("private-git.sh fetch"), 2)
        self.assertIn('test "$(git rev-parse FETCH_HEAD)" = "$(git rev-parse HEAD)"', save)
        self.assertIn('python3 ttbt_daily_health.py >&3', text)
        self.assertEqual(text.count("python3 ttbt_run.py"), 1)
