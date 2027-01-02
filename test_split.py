"""Offline migration safety checks, using invented responses and no provider credentials."""
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import private_repo
from ttbt_keys import KEYS

ROOT = Path(__file__).parent
REPO = "BackstageTalks/Invented-private"
TOKEN = "invented-token"


class Fake:
    def __init__(self,*responses):
        self.responses = iter(responses)
        self.calls = []
    def open(self,request,timeout):
        self.calls.append(request)
        return io.BytesIO(json.dumps(next(self.responses)).encode())


class SplitSecurity(unittest.TestCase):
    def test_only_confirmed_private_repository(self):
        for invalid in ("BackstageTalks/TTBT2","BackstageTalks/HBT2","another/repo","BackstageTalks/..","BackstageTalks/x?y"):
            opener = Fake()
            with self.assertRaises(ValueError):
                private_repo.verify(invalid,TOKEN,opener)
            self.assertFalse(opener.calls)
        for response in (dict(private=False,full_name=REPO),dict(private=True,full_name=REPO+"-other")):
            opener = Fake(response)
            with self.assertRaises(ValueError):
                private_repo.verify(REPO,TOKEN,opener)
        opener = Fake(dict(private=True,full_name=REPO))
        self.assertTrue(private_repo.verify(REPO,TOKEN,opener))
        self.assertEqual(opener.calls[0].full_url,"https://api.github.com/repos/"+REPO)
        self.assertIsNone(private_repo.NoRedirect().redirect_request(None,None,None,None,None,None))

    def test_display_retrieves_only_board_and_no_private_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)/"state"
            opener = Fake(dict(private=True,full_name=REPO),dict(items=[]))
            private_repo.display(REPO,TOKEN,state,opener)
            self.assertEqual(sorted(p.name for p in state.iterdir()),["TTBT.json"])
            self.assertEqual(json.loads((state/"TTBT.json").read_bytes()),dict(items=[]))
            self.assertEqual(len(opener.calls),2)
            self.assertEqual(opener.calls[1].full_url,"https://api.github.com/repos/"+REPO+"/contents/TTBT.json?ref=ttbt-state")
            state2 = Path(tmp)/"state2"
            with self.assertRaises(ValueError):
                private_repo.display(REPO,TOKEN,state2,Fake(dict(private=True,full_name=REPO),[]))
            self.assertFalse(state2.exists())

    def test_private_cli_rejects_pull_request_even_with_fake_token(self):
        env = dict(os.environ, GITHUB_REPOSITORY="BackstageTalks/TTBT2",GITHUB_REF="refs/heads/main",
                   GITHUB_EVENT_NAME="pull_request", DATA_REPO=REPO, SPORT_DATA_TOKEN=TOKEN)
        for script in ("private-git.sh","read-state.sh"):
            r = subprocess.run(["bash",str(ROOT/"scripts"/script)],cwd=ROOT,env=env,capture_output=True)
            self.assertNotEqual(r.returncode,0)
        r = subprocess.run(["python3",str(ROOT/"scripts/private_repo.py")],cwd=ROOT,env=env,capture_output=True)
        self.assertEqual(r.returncode,2)

    def test_wrong_model_pin_stops_before_state_access(self):
        env = dict(os.environ, GITHUB_REPOSITORY="BackstageTalks/TTBT2",GITHUB_REF="refs/heads/main",
                   GITHUB_EVENT_NAME="workflow_dispatch",DATA_MODEL_REF="0"*40)
        with tempfile.TemporaryDirectory() as tmp:
            for mode in ("models","template"):
                r = subprocess.run(["bash",str(ROOT/"scripts/read-state.sh"),mode],cwd=tmp,env=env,capture_output=True)
                self.assertNotEqual(r.returncode,0)
                self.assertFalse((Path(tmp)/"state").exists())

    def test_console_guard_hides_stdout_and_stderr_keeps_exit_status(self):
        script = str(ROOT/"scripts/quiet.sh")
        r = subprocess.run(["bash","-c",'source "$1"; echo invented-sensitive; echo "::error::invented-sensitive" >&2; exit 7',
                            "_",script],capture_output=True,text=True)
        self.assertEqual(r.returncode,7)
        self.assertRegex(r.stdout,r"^status=7 time=[0-9TZ:-]+\n$")
        self.assertEqual(r.stderr,"")

    def test_workflows_never_give_data_credentials_to_pr_or_attach_artifacts(self):
        for p in sorted((ROOT/".github/workflows").glob("*.yml")):
            text = p.read_text()
            self.assertNotIn("upload-artifact",text,p)
            self.assertNotIn("pull_request_target",text,p)
            self.assertNotIn("github.event.repository.private",text,p)
            self.assertNotIn("git push",text,p)
            self.assertNotIn("git pull",text,p)
            if p.name == "settlement-watch.yml":
                self.assertNotIn("secrets.",text,p)
                self.assertNotIn("uses:",text,p)
                self.assertIn("gh workflow run settle.yml",text,p)
            else:
                self.assertNotIn("schedule:",text,p)
            if "pull_request:" in text:
                self.assertNotIn("secrets.",text,p)
                self.assertNotIn("id-token: write",text,p)
            else:
                self.assertIn("github.repository == 'BackstageTalks/TTBT2'",text,p)
                self.assertIn("vars.SPORT_SPLIT_ENABLED == 'on'",text,p)
            if p.name == "settlement-watch.yml":
                continue  # No checkout, private commands or data in this metadata-only job.
            for run in text.split("run: |")[1:]:
                self.assertIn("scripts/quiet.sh",run.splitlines()[1],p)
        self.assertTrue((ROOT/".github/workflows/display.yml").is_file())
        for p in ("daily.yml","hourly.yml"):
            text=(ROOT/".github/workflows"/p).read_text()
            self.assertLess(text.index("private-git.sh push origin HEAD:ttbt-state"),text.index("PULSE_M:"))
            self.assertNotIn("PULSE_PRO",text)    # stays with tennis and handball
            for book,key in KEYS.items():
                self.assertIn(f"{key}: ${{{{ env.BOOK == '{book}' && secrets.{key} || '' }}}}",text)
            self.assertEqual(text.count("secrets.PULSE"),4)
            self.assertEqual(text.count("secrets.PULSE_B }}"),1)
            fallback = text.split("name: Read only the reserved Fortuna fallback")[1].split("- name:")[0]
            self.assertIn("steps.backup.outputs.ready == 'true'",fallback)
            self.assertIn("PULSE_B: ${{ secrets.PULSE_B }}",fallback)
            self.assertNotIn("SPORT_DATA_TOKEN",fallback)
            self.assertIn('git add "claims/$slot" "claims/$slot.calls"',text)
            self.assertIn("steps.reserve.outputs.active == 'true'",text)

if __name__ == "__main__":
    unittest.main()
