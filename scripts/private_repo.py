"""Validate the configured data repository without logging private response contents."""
import json
import os
import re
import sys
from pathlib import Path
from urllib.request import build_opener, HTTPRedirectHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def verify(repo, token, opener=None):
    if not re.fullmatch(r"BackstageTalks/[A-Za-z0-9._-]+", repo) or repo.rsplit("/", 1)[-1] in (".", "..") or repo.casefold().endswith(("/ttbt2", "/hbt2")):
        raise ValueError("invalid private repository")
    if not token:
        raise ValueError("missing private data token")
    req = Request("https://api.github.com/repos/" + repo, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
    opener = opener or build_opener(NoRedirect())
    with opener.open(req, timeout=15) as response:
        payload = json.load(response)
    if payload.get("private") is not True or payload.get("full_name") != repo:
        raise ValueError("private data repository not confirmed")
    return True


def display(repo, token, folder=Path("state"), opener=None):
    """Fetch only the state branch's board, using the raw media type rather than a full clone."""
    opener = opener or build_opener(NoRedirect())
    verify(repo, token, opener)
    req = Request("https://api.github.com/repos/" + repo + "/contents/TTBT.json?ref=ttbt-state",
        headers={"Authorization":"Bearer "+token, "Accept":"application/vnd.github.raw+json"})
    with opener.open(req, timeout=30) as response:
        raw = response.read(100_000_001)
    if not raw or len(raw)>100_000_000 or not isinstance(json.loads(raw),dict):
        raise ValueError("invalid private display board")
    folder.mkdir()
    (folder/"TTBT.json").write_bytes(raw)


if __name__ == "__main__":
    if (os.environ.get("GITHUB_REPOSITORY") != "BackstageTalks/TTBT2"
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or os.environ.get("GITHUB_EVENT_NAME") not in {"workflow_dispatch", "workflow_run"}):
        raise SystemExit(2)
    command = display if sys.argv[1:] == ["display"] else verify
    command(os.environ["DATA_REPO"], os.environ["SPORT_DATA_TOKEN"])
