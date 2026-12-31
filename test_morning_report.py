import unittest
from ttbt_budget import ahead_of_pace
from ttbt_morning_report import summarize


class GateTests(unittest.TestCase):
    def test_pace(self):
        self.assertTrue(ahead_of_pace(17, "2027-01-01-h0800"))
        self.assertFalse(ahead_of_pace(500, "2027-01-31-h0800"))

    def test_time_and_label(self):
        item = dict(frozen="2027-01-02T06:00:00Z", start="2027-01-02T10:00:00Z",
                    status="won", probability=.8, model="elite-v5-01")
        result = summarize(dict(daily150={"all":{"items":[]}}, winners={"items":[item,dict(item, frozen=item["start"])]}))
        self.assertEqual(result["skipped"]["invalid_time"], 1)
        self.assertEqual(result["groups"]["2027-01/Elite/locks/elite-v5-01"]["hit"], 1)

    def test_warning_survives_quiet_shell(self):
        import subprocess
        import tempfile
        from pathlib import Path
        from ttbt_budget import save
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            folder = Path(tmp) / "claims"
            folder.mkdir()
            (folder / "2027-01-01-h0700").touch()
            import os
            if os.name == "nt":
                (Path(tmp) / "python3").write_bytes(b'#!/bin/sh\nexec python "$@"\n')
            cmd = ['bash', '-c', 'source scripts/quiet.sh; echo private; cd "$1"; slot=2027-01-01-h0800; book=nike; PATH="$PWD:$PATH"; source ../scripts/reserve.sh --reserve', 'test', Path(tmp).name]
            for used, status, warn in ((0, 0, False), (17, 0, True), (500, 3, True)):
                save(folder, "2027-01-01-h0700", "nike", used)
                proc = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(proc.returncode, status)
                self.assertEqual("::warning::" in proc.stdout, warn)
                for secret in ("private", "nike", "2027-01-01-h0700"):
                    self.assertNotIn(secret, proc.stdout + proc.stderr)
