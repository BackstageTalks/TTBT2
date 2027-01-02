"""One-off Sportmicro Direct TT Elite read-only proof. Fixed scope, no raw retention."""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

import sportmicro_elite_probe as p
from scripts.private_repo import verify as verify_private_repo

HOST = "https://table-tennis.sportmicro.com/matches"
ARCHIVE = Path("state/research/tdb-apish-enriched/v1/history-enriched.json.gz")
INVENTORY = Path("docs/tdb-gap-inventory-20270101.json")
CLAIM = Path("state/research/sportmicro-elite/v1/reservations/2026-10-18.json")
APPROVAL = "OWNER_APPROVED_SMI_FREE_ELITE_20261018_8"
LOCK_REF = "refs/heads/ttbt-smi-reservation-20261018"
LOCK_URL = "https://api.github.com/repos/BackstageTalks/TTBT/git/refs"
MAX_PAGE_BYTES = 1_000_000


def utcnow():
    return datetime.now(timezone.utc)


def check_window(now, then):
    p.need(now.tzinfo == timezone.utc and then.tzinfo == timezone.utc, "clock_zone")
    p.need(now.date() == then.date(), "utc_rollover")
    p.need(now.hour != 23 or now.minute < 55, "utc_boundary")


def preflight(env, now):
    for k, v in {
        "GITHUB_REPOSITORY": "BackstageTalks/TTBT2",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_RUN_ATTEMPT": "1",
        "DATA_REPO": "BackstageTalks/TTBT",
        "SPORT_SPLIT_ENABLED": "on",
        "OWNER_APPROVAL": APPROVAL,
        "CONFIRM_FREE": "true",
        "CONFIRM_TEMPORARY": "true",
    }.items():
        p.need(env.get(k) == v, "gate")
    p.need(len(env.get("APPROVED_MAIN_SHA", "")) == 40 and
           env["APPROVED_MAIN_SHA"] == env.get("GITHUB_SHA"), "sha_gate")
    rem = int(env.get("CONFIRMED_REMAINING", "-1"))
    p.need(8 <= rem <= 300, "headroom")
    proved = datetime.strptime(env["ACCOUNT_CHECKED_UTC"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    check_window(now, proved)
    p.need(timedelta(0) <= now - proved <= timedelta(minutes=5), "account_evidence_stale")
    return proved, rem


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_page(key, offset):
    query = urlencode([
        ("league_id", "eq.11528"),
        ("start_time", "gte.2026-10-18"),
        ("start_time", "lt.2026-10-19"),
        ("offset", str(offset)),
        ("limit", "50"),
    ])
    request = Request(HOST + "?" + query, method="GET",
                      headers={"Authorization": "Bearer " + key, "Accept": "application/json",
                               "Accept-Encoding": "identity"})
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=30) as response:
        p.need(response.status == 200, "http_status")
        raw = response.read(MAX_PAGE_BYTES + 1)
        p.need(len(raw) <= MAX_PAGE_BYTES, "response_too_large")
        p.need(response.headers.get_content_type() == "application/json", "content_type")
        return json.loads(raw)


def claim_record(env, now):
    proved, remaining = preflight(env, now)
    # Leave three minutes of the five-minute evidence window for CAS/readback.
    p.need(now - proved <= timedelta(minutes=2), "insufficient_reservation_margin")
    return {"schema": 1, "scope": p.DAY, "provider": "sportmicro-direct",
            "reserved_attempts": p.CAP, "run_id": env["GITHUB_RUN_ID"],
            "sha": env["GITHUB_SHA"], "reserved_utc": now.isoformat(),
            "account_checked_utc": proved.isoformat(), "confirmed_remaining": remaining}


def validate_claim(env, now, claim):
    proved, rem = preflight(env, now)
    expected = {"schema": 1, "scope": p.DAY, "provider": "sportmicro-direct",
                "reserved_attempts": p.CAP, "run_id": env["GITHUB_RUN_ID"],
                "sha": env["GITHUB_SHA"], "account_checked_utc": proved.isoformat(),
                "confirmed_remaining": rem}
    p.need(set(claim) == set(expected) | {"reserved_utc"} and
           all(claim[k] == v for k, v in expected.items()), "claim_mismatch")
    reserved = datetime.fromisoformat(claim["reserved_utc"])
    check_window(now, reserved)
    p.need(timedelta(0) <= now - reserved <= timedelta(minutes=3), "claim_stale")
    return proved


def create_reservation_ref(env, now, claim, base, *, opener=None, verify=verify_private_repo):
    """Atomic create-only lock independent of production state. Never retry/delete."""
    validate_claim(env, now, claim)
    p.need(isinstance(base, str) and re.fullmatch("[a-f0-9]{40}", base) is not None,
           "base_sha")
    token = env.get("SPORT_DATA_TOKEN", "")
    p.need(bool(token), "private_data_token_missing")
    opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    p.need(verify("BackstageTalks/TTBT", token, opener) is True, "private_repo_unverified")
    payload = json.dumps({"ref": LOCK_REF, "sha": base}).encode("utf-8")
    req = Request(LOCK_URL, data=payload, method="POST", headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
    })
    # GitHub's create-ref endpoint is atomic and returns 422 if the ref exists.
    # An ambiguous network result is terminal; subsequent runs must not delete it.
    with opener.open(req, timeout=20) as response:
        p.need(response.status == 201, "lock_ref_not_created")
        raw = response.read(65_537)
        p.need(len(raw) <= 65_536, "lock_ref_response_large")
        obj = json.loads(raw)
        p.need(obj.get("ref") == LOCK_REF and obj.get("object", {}).get("sha") == base,
               "lock_ref_readback_mismatch")


def collect(key, refs, proved, *, fetch=request_page, clock=utcnow, wait=time.sleep, monotonic=time.monotonic):
    pages, seen, attempts = [], set(), 0
    prior = None
    try:
        for i in range(p.CAP):
            if prior is not None:
                wait(max(0, 10.1 - (monotonic() - prior)))
            now = clock()
            check_window(now, proved)
            prior = monotonic()
            attempts += 1
            rows = fetch(key, i * p.PAGE_SIZE)
            p.need(isinstance(rows, list) and len(rows) <= p.PAGE_SIZE, "page_shape")
            for row in rows:
                p.need(isinstance(row, dict) and row.get("league_id") == p.LEAGUE_ID and
                       row.get("league_name") == p.LEAGUE and row.get("class_name") == "Poland",
                       "capture_wrong_league")
                p.need(p.utc(row["start_time"]).date().isoformat() == p.DAY, "capture_wrong_day")
                mid = row.get("id")
                p.need(p.positive(mid) and mid not in seen, "repeat_or_invalid_id")
                seen.add(mid)
            pages.append({"offset": i * p.PAGE_SIZE, "http_status": 200, "rows": rows})
            if len(rows) < p.PAGE_SIZE:
                data, captured = p.parse_pages({"provider":"sportmicro-direct","day":p.DAY,"pages":pages})
                counts = p.audit(refs, data)
                return {"state":"offline_evidence", "provider_attempts":attempts,
                        "captured_pages":captured, "counts":counts, "canonical_write":False}
        return {"state":"incomplete_capture", "provider_attempts":attempts,
                "canonical_write":False}
    except HTTPError as e:
        return {"state":"provider_http_error", "http_status":int(e.code),
                "provider_attempts":attempts, "canonical_write":False}
    except Exception:
        return {"state":"capture_rejected", "provider_attempts":attempts, "canonical_write":False}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["claim", "lock-ref", "capture"])
    parser.add_argument("--base")
    args = parser.parse_args(argv)
    try:
        refs = p.read_archive(ARCHIVE, INVENTORY)
        now = utcnow()
        if args.mode == "claim":
            record = claim_record(os.environ, now)
            CLAIM.parent.mkdir(parents=True, exist_ok=True)
            with CLAIM.open("x", encoding="utf-8") as fh:
                json.dump(record, fh, sort_keys=True)
            return 0
        if args.mode == "lock-ref":
            create_reservation_ref(os.environ, now, json.loads(CLAIM.read_bytes()), args.base)
            return 0
        proved = validate_claim(os.environ, now, json.loads(CLAIM.read_bytes()))
        key = os.environ.get("SMI", "")
        p.need(bool(key) and key == key.strip() and not any(ch.isspace() for ch in key), "missing_key")
        report = collect(key, refs, proved)
        print(json.dumps(report, sort_keys=True))
        return 0 if report["state"] == "offline_evidence" else 1
    except Exception:
        print('{"state":"preflight_rejected","provider_attempts":0,"canonical_write":false}')
        return 1


if __name__ == "__main__":
    sys.exit(main())
