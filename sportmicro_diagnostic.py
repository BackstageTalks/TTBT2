"""One distinct diagnostic call after Sportmicro 403; no historical import."""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from sportmicro_elite_live_pilot import NoRedirect, LOCK_URL, check_window
from scripts.private_repo import verify

URL = "https://table-tennis.sportmicro.com/matches-by-date-league?date=eq.2026-10-18&league_id=eq.11528&offset=0&limit=1"
REF = "refs/heads/ttbt-smi-diagnostic-20270102"
OLD_REF = "refs/heads/ttbt-smi-reservation-20261018"
CLAIM = Path("state/research/sportmicro-elite/v1/reservations/diagnostic-20270102.json")
APPROVAL = "OWNER_APPROVED_SMI_DIAGNOSTIC_FREE_1"
MAX = 1_000_000


def need(value):
    if not value:
        raise ValueError("guard")


def guard(env, now):
    required = {"GITHUB_REPOSITORY": "BackstageTalks/TTBT2", "GITHUB_REF": "refs/heads/main",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
                "DATA_REPO": "BackstageTalks/TTBT", "SPORT_SPLIT_ENABLED": "on",
                "OWNER_APPROVAL": APPROVAL, "CONFIRM_FREE": "true",
                "CONFIRM_TEMPORARY": "true"}
    need(all(env.get(k) == v for k, v in required.items()))
    need(re.fullmatch("[a-f0-9]{40}", env.get("GITHUB_SHA", "")) is not None)
    need(env.get("APPROVED_MAIN_SHA") == env["GITHUB_SHA"])
    proved = datetime.strptime(env["ACCOUNT_CHECKED_UTC"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    check_window(now, proved)
    need(timedelta(0) <= now - proved <= timedelta(minutes=5))
    need(9 <= int(env["CONFIRMED_REMAINING"]) <= 300)
    return {"run_id": env["GITHUB_RUN_ID"], "sha": env["GITHUB_SHA"],
            "scope": "2026-10-18/11528/date-league", "reserved_attempts": 1,
            "prior_run": "53295310980", "prior_reserved": 8,
            "account_checked_utc": proved.isoformat()}


def validate_old(old):
    need(old.get("run_id") == "53295310980" and old.get("reserved_attempts") == 8
         and old.get("scope") == "2026-10-18" and old.get("provider") == "sportmicro-direct"
         and old.get("sha") == "b6f33652835975562d6b0cbfeec9a717994acac6")


def lock(env, now, old, base, *, opener=None):
    claim = guard(env, now)
    validate_old(old)
    need(re.fullmatch("[a-f0-9]{40}", base) is not None)
    token = env["SPORT_DATA_TOKEN"]
    need(bool(token))
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    need(verify("BackstageTalks/TTBT", token, opener) is True)
    req = Request(LOCK_URL, data=json.dumps({"ref": REF, "sha": base}).encode(),
                  method="POST", headers={"Authorization": "Bearer " + token,
                  "Accept": "application/vnd.github+json", "Content-Type": "application/json"})
    with opener.open(req, timeout=20) as r:
        need(r.status == 201)
        raw = r.read(65537)
        need(len(raw) <= 65536)
        obj = json.loads(raw)
        need(obj.get("ref") == REF and obj.get("object", {}).get("sha") == base)
    return claim


def category(error):
    # Bounded read, fixed enum only; never echo provider text or request headers.
    try:
        raw = error.read(8193)
        if len(raw) > 8192:
            return "other"
        s = raw.decode("utf-8", "replace").lower()
        if "subscription" in s: return "subscription"
        if "permission" in s or "forbidden" in s: return "permission"
        if "invalid api key" in s or "unauthorized" in s: return "authentication"
        if "not found" in s: return "not_found"
        if "limit" in s or "requests" in s: return "limit"
    except Exception:
        pass
    return "other"


def probe(key, *, opener=None):
    need(bool(key) and key == key.strip() and not any(c.isspace() for c in key))
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    req = Request(URL, method="GET", headers={"Authorization": "Bearer " + key,
                  "Accept": "application/json", "Accept-Encoding": "identity"})
    try:
        with opener.open(req, timeout=30) as r:
            need(r.status == 200)
            raw = r.read(MAX + 1)
            need(len(raw) <= MAX and r.headers.get_content_type() == "application/json")
            rows = json.loads(raw)
            need(isinstance(rows, list) and len(rows) <= 1)
            for row in rows:
                need(isinstance(row, dict) and row.get("league_id") == 11528
                     and row.get("date") == "2026-10-18" and isinstance(row.get("matches"), list))
            matches = rows[0]["matches"] if rows else []
            need(all(isinstance(x, dict) for x in matches))
            return {"state": "ok", "http_status": 200, "matches": len(matches),
                    "with_final_score": sum(isinstance(x.get("home_team_score"), int) and
                                            isinstance(x.get("away_team_score"), int) for x in matches)}
    except HTTPError as e:
        return {"state": "provider_error", "http_status": int(e.code), "category": category(e)}
    except Exception:
        return {"state": "response_rejected"}


def main():
    try:
        now = datetime.now(timezone.utc)
        if sys.argv[1] == "reserve":
            old = json.loads(sys.stdin.read(4096))
            claim = lock(os.environ, now, old, sys.argv[2])
            CLAIM.parent.mkdir(parents=True, exist_ok=True)
            with CLAIM.open("x") as f: json.dump(claim, f, sort_keys=True)
            return 0
        need(sys.argv[1] == "capture")
        need(json.loads(CLAIM.read_bytes()) == guard(os.environ, now))
        key = os.environ.get("SMI", "")
        need(bool(key) and key == key.strip() and not any(c.isspace() for c in key))
        result = probe(key)
        print(json.dumps(dict(result, provider_attempts=1, canonical_write=False), sort_keys=True))
        return 0 if result["state"] == "ok" else 1
    except Exception:
        print('{"state":"preflight_rejected","provider_attempts":0,"canonical_write":false}')
        return 1


if __name__ == "__main__":
    sys.exit(main())
