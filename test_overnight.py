"""Offline contracts for the overnight settlement fallback. No network or provider."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from ttbt_display import project
from ttbt_settle_display import SOURCE, pending
from ttbt_top5 import betting_day, outcome, parse_time

ROOT = Path(__file__).parent / ".github/workflows"


class Overnight(unittest.TestCase):
    def test_writer_and_readback(self):
        for name in ("hourly", "daily", "settle"):
            workflow = (ROOT / (name + ".yml")).read_text()
            self.assertIn("group: ttbt-fortuna-daily", workflow)
            self.assertIn("cancel-in-progress: false", workflow)
        settle = (ROOT / "settle.yml").read_text()
        self.assertIn("workflow_dispatch:", settle)
        # Both writers must use exactly one identical invocation under quiet.sh.
        wrapped = (ROOT.parent.parent / "ttbt_settle_checked.py").is_file()
        script = "ttbt_settle_checked.py" if wrapped else "ttbt_settle_display.py"
        for name in ("hourly", "settle"):
            workflow = (ROOT / (name + ".yml")).read_text()
            self.assertEqual(workflow.count("python3 ttbt_settle_"), 1)
            self.assertIn("source scripts/quiet.sh\n          python3 " + script + "\n", workflow)
        if wrapped:
            import ttbt_settle_checked
            with patch("ttbt_settle_display.refresh") as refresh:
                ttbt_settle_checked.main()
                refresh.assert_called_once_with(Path("state"))
        self.assertNotIn("PULSE_PRO", settle)
        display = (ROOT / "display.yml").read_text()
        self.assertIn('"TTBT TT settlement"', display)
        self.assertIn("github.event.workflow_run.event == 'workflow_dispatch'", display)

    def test_clock_isolated(self):
        path = ROOT / "settlement-watch.yml"
        self.assertTrue(path.is_file())
        workflow = path.read_text()
        for value in ("schedule:", "47 23,2 * * *", "github.event_name == 'schedule'",
                      "github.ref == 'refs/heads/main'", "vars.TTBT_DAILY == 'enabled'",
                      "vars.SPORT_SPLIT_ENABLED == 'on'", "actions: write"):
            self.assertIn(value, workflow)
        for value in ("secrets.", "checkout", "id-token:", "PULSE", "SPORT_DATA_TOKEN", "uses:"):
            self.assertNotIn(value, workflow)

    def test_dispatch_only_when_uncovered(self):
        path = ROOT / "settlement-watch.yml"
        self.assertTrue(path.is_file())
        script = textwrap.dedent(path.read_text().split("run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as tmp:
            gh = Path(tmp) / "gh"
            gh.write_text("""#!/bin/bash
case "$1" in
  run) echo "$ROWS"; exit "$RC";;
  workflow) echo "$@" >> calls;;
  *) exit 99;;
esac
""")
            gh.chmod(0o700)
            for status, conclusion, when, rc, expected in [
                ("completed", "success", "2099-01-01T00:00:00Z", 0, False),
                ("queued", "", "2000-01-01T00:00:00Z", 0, False),
                ("in_progress", "", "2000-01-01T00:00:00Z", 0, False),
                ("completed", "failure", "2099-01-01T00:00:00Z", 0, True),
                ("completed", "success", "2000-01-01T00:00:00Z", 0, True),
                ("completed", "success", "2000-01-01T00:00:00Z", 1, False),
            ]:
                calls = Path(tmp) / "calls"
                calls.unlink(missing_ok=True)
                rows = [dict(workflowName="TTBT TT hourly", status=status,
                             conclusion=conclusion, createdAt=when)]
                env = dict(PATH=tmp + os.pathsep + os.environ["PATH"], ROWS=json.dumps(rows),
                           RC=str(rc), GITHUB_REPOSITORY="BackstageTalks/TTBT2")
                result = subprocess.run(["bash", "-c", script], cwd=tmp, env=env)
                self.assertEqual(result.returncode == 0, rc == 0)
                self.assertEqual(calls.exists(), expected)
                if expected:
                    self.assertEqual(calls.read_text().splitlines(),
                                     ["workflow run settle.yml -R BackstageTalks/TTBT2 --ref main"])

    def test_yesterday_stays_in_history(self):
        now = parse_time("2026-02-08T08:00:00+00:00")
        start = "2026-02-07T22:05:00+00:00"
        issued = "2026-02-07T19:00:00+00:00"
        ids = ["official-elite:1", "official-elite:2"]
        uid = "official-elite:80:1"
        pick = dict(start=start, ids=ids, players=["A", "B"], side=1, rank=1, price=1.6,
                    probability=.7, frozen=issued, books=[], quote=dict(observed=issued, bookmaker="B"))
        card = [uid, start, "A", "B", None, None, "TT Elite Series", "scheduled", *ids, issued, SOURCE+"80"]
        cards = {uid:card}
        batches = [dict(picks={uid:pick})]
        self.assertIn(uid, pending(batches, cards, now))
        self.assertEqual(outcome(uid, pick, cards, now), ("pending", None))
        card[4:6], card[7], card[10] = [1,3], "final", now.isoformat()
        status, score = outcome(uid, pick, cards, now)
        self.assertEqual(status, "won")
        self.assertFalse(pending(batches, cards, now))
        entry = dict(items=[dict(pick, status=status, score=score)])
        board = project(dict(daily150={"all":entry}, winners=entry, generated=now.isoformat()),
                        betting_day(now))
        self.assertFalse(board["items"])
        for section in ("history", "winners"):
            self.assertEqual(board[section]["2026-02-07"][0]["score"], [1,3])
