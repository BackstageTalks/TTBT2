"""Only synthetic exceptions, with no external requests."""
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_settle_checked as checked


class CheckedSettlement(unittest.TestCase):
    def test_wiring(self):
        for workflow in ("hourly", "settle"):
            path = Path(__file__).parent / ".github/workflows" / (workflow + ".yml")
            self.assertEqual(path.read_text().count(
                "source scripts/quiet.sh\n          python3 ttbt_settle_checked.py"), 1)

    def test_success_calls_existing_settlement_once_without_public_output(self):
        with patch.object(checked, "settle") as settle, patch.object(checked.os, "write") as write:
            checked.main()
            settle.assert_called_once_with(Path("state"))
            write.assert_not_called()

    def test_fixed_codes_and_original_failure(self):
        for exc, code in [
            (HTTPError("private", 403, "private", {}, None), "HTTP_403"),
            (HTTPError("private", 429, "private", {}, None), "HTTP_429"),
            (HTTPError("private", 503, "private", {}, None), "HTTP_OTHER"),
            (ValueError("private"), "VALIDATION"),
            (ValueError("missing tournament listing"), "LISTING"),
            (UnicodeError("private"), "DECODE"),
            (TimeoutError("private"), "TIMEOUT"),
            (OSError("private"), "IO"),
            (RuntimeError("private"), "OTHER"),
        ]:
            with patch.object(checked, "settle", side_effect=exc) as settle, patch.object(checked.os, "write") as write:
                with self.assertRaises(type(exc)) as failure:
                    checked.main()
                self.assertIs(failure.exception, exc)
                settle.assert_called_once()
                write.assert_called_once_with(3, ("tt_settle_error=" + code + "\n").encode())

    def test_quiet_shell_output(self):
        script = """source scripts/quiet.sh
python3 - <<'PY'
import ttbt_settle_checked as checked
def fail(root):
    print("private")
    raise ValueError("private")
checked.settle = fail
checked.main()
PY
"""
        result = subprocess.run(["bash", "-c", script], cwd=Path(__file__).parent,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "")
        self.assertRegex(result.stdout, r"^tt_settle_error=VALIDATION\nstatus=1 time=[0-9TZ:-]+\n$")
