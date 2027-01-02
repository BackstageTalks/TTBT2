"""One-day SAP V2 Elite gap proof, default off. No canonical writes."""
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import ttbt_sap_identity_pilot as sap
import sportmicro_elite_probe as elite

DAY = elite.DAY
TOURNAMENT = 19041
ATTEMPTS = 3
APPROVAL = "SAP TT ELITE 2026-10-18 THREE ATTEMPTS"
PREFIX = sap.PREFIX / "elite-gap-20261018"
RECEIPT = PREFIX / "reservation.json"
RESULT = PREFIX / "aggregate-proof.json"
CANDIDATES = PREFIX / "candidate-proof.json"
ARCHIVE = Path("state/research/tdb-apish-enriched/v1/history-enriched.json.gz")
INVENTORY = Path("docs/tdb-gap-inventory-20270101.json")
STATUS = sap.STATUS
ROUTES = tuple(f"/api/schedule/{DAY}?timezoneName=UTC&page={n}" for n in (1, 2))

def regular_final(row, scores):
    status = sap.obj(row.get("status"))
    if status.get("type") != "finished":
        return False
    if "code" in status and status["code"] != 100:
        return False
    for field in ("description", "reason"):
        if field in status and status[field] is not None:
            value = status[field]
            if not isinstance(value, str) or value.strip().casefold() not in (
                    "ended", "finished", "full time", "completed"):
                return False
    score = tuple(s.get("current") for s in scores)
    if not all(sap.number(v) for v in score) or max(score) != 3 or min(score) >= 3:
        return False
    winner = 0 if score[0] == 3 else 1
    if "winnerCode" in row and (type(row["winnerCode"]) is not int or row["winnerCode"] != winner + 1):
        return False
    n = sum(score)
    points = tuple(tuple(s.get(f"period{i}") for s in scores) for i in range(1, n+1))
    # A best-of-five match cannot contain any set after the third winning set.
    return sap.valid_scores(score, points) and points[-1][winner] > points[-1][1-winner]

def adapt(rows):
    """Filter the documented Elite tournament; preserve namespace and ordering."""
    out, seen, identities = [], set(), set()
    counts = {}
    for row in rows:
        if isinstance(row, dict) and sap.positive(row.get('id')):
            counts[row['id']] = counts.get(row['id'], 0) + 1
    for row in rows:
        sap.need(isinstance(row, dict), "bad_event")
        t = sap.obj(row.get("tournament"))
        u = sap.obj(t.get("uniqueTournament"))
        labels = (u.get("name"), t.get("name"))
        if u.get("id") != TOURNAMENT:
            sap.need(elite.LEAGUE not in labels, "tournament_conflict")
            continue
        category = sap.obj(t.get("category")).get("name")
        ucategory = sap.obj(u.get("category")).get("name")
        sap.need(elite.LEAGUE in labels and "Poland" in (category, ucategory)
                 and all(v in (None, "Poland") for v in (category, ucategory)),
                 "league_conflict")
        mid = row.get("id")
        sap.need(sap.positive(mid) and counts[mid] == 1 and mid not in seen, "duplicate_event")
        seen.add(mid)
        stamp = row.get("startTimestamp")
        sap.need(sap.positive(stamp), "bad_timestamp")
        time = datetime.fromtimestamp(stamp, timezone.utc)
        sap.need(time.date().isoformat() == DAY, "wrong_day")
        teams = [sap.obj(row.get(s+"Team")) for s in ("home", "away")]
        names = tuple(sap.normalize_name(t.get("name")) for t in teams)
        identity = (time, tuple(sorted(names)))
        sap.need(identity not in identities, "duplicate_identity")
        identities.add(identity)
        scores = [sap.obj(row.get(s+"Score")) for s in ("home", "away")]
        status = "finished" if regular_final(row, scores) else "unusable"
        def convert(score):
            return {"current": score.get("current"), **{
                f"period_{n}": score.get(f"period{n}") for n in range(1,8)}}
        out.append({
            "id": mid, "tournament_id": TOURNAMENT,
            "league_id": elite.LEAGUE_ID, "league_name": elite.LEAGUE, "class_name": "Poland",
            "start_time": time.isoformat(),
            "status_type": status,
            "status": {"type": status, "reason": "Ended"} if status == "finished" else {},
            "home_team_id": teams[0].get("id"), "away_team_id": teams[1].get("id"),
            "home_team_name": teams[0].get("name"), "away_team_name": teams[1].get("name"),
            "home_team_score": convert(scores[0]), "away_team_score": convert(scores[1])
        })
    return out

def execute(refs, key, report, request, now, capture=None):
    """One status, up to 2 pages, only explicit continuation; no default transport."""
    def fixed_request(key, path):
        sap.need(path in (STATUS, *ROUTES), "wrong_route")
        return request(key, path)
    budget = sap.Budget(key, fixed_request, now, report, cap=ATTEMPTS)
    report["status"] = "stopped"
    rows = []
    declared_pages = None
    try:
        budget.call(STATUS)
        for page, route in enumerate(ROUTES, 1):
            payload = budget.call(route)
            batch, more, explicit = sap.page_events(payload, page)
            flags = [payload[k] for k in ("hasMore", "has_more") if k in payload]
            if "totalPages" in payload:
                total = payload["totalPages"]
                sap.need(declared_pages is None or total == declared_pages, "page_metadata_conflict")
                sap.need(total <= len(ROUTES), "page_cap_insufficient")
                declared_pages = total
                flags.append(total > page)
            elif declared_pages is not None:
                flags.append(declared_pages > page)
            sap.need(not flags or all(flag == flags[0] for flag in flags),
                     "page_metadata_conflict")
            sap.need(not flags or more == flags[0], "page_metadata_conflict")
            rows.extend(batch)
            report["pages"] = page
            report["pagination_metadata_present"] = explicit
            if not more:
                break
        sap.need(not more, "incomplete_capture")
        # A missing explicit end marker is source evidence only, not a complete-day claim.
        report["pagination_terminal_proven"] = explicit
        report["all_sport_rows"] = len(rows)
        report["counts"] = elite.audit(refs, adapt(rows), capture=capture)
        report["status"] = "completed_research"
    except sap.Stop as exc:
        report["reason"] = str(exc)
    except Exception:
        report["reason"] = "unexpected_validation_error"
    return report

def allowed(env):
    return (env.get("GITHUB_REPOSITORY")=="BackstageTalks/TTBT2"
            and env.get("GITHUB_REF")=="refs/heads/main"
            and env.get("GITHUB_EVENT_NAME")=="workflow_dispatch"
            and env.get("GITHUB_RUN_ATTEMPT")=="1"
            and env.get("SPORT_SPLIT_ENABLED")=="on"
            and env.get("DATA_REPO")=="BackstageTalks/TTBT"
            and env.get("TTBT_SAP_ELITE_GAP_ENABLED")=="on"
            and env.get("SAP_PILOT_APPROVAL")==APPROVAL
            and env.get("SAP_FREE_NO_TOPUP_CONFIRMED")=="true"
            and env.get("SAP_NO_PRIOR_OCT18_CONFIRMED")=="true"
            and re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA","")) is not None
            and env.get("SAP_APPROVED_SHA")==env.get("GITHUB_SHA")
            and env.get("GITHUB_RUN_ID","").isdecimal())

def reserve(root, now, run_id):
    # Same private SAP account ledger, with fixed scope receipt; never reclaim.
    day = now.date().isoformat()
    sap.need(not any((root/p).exists() or (root/p).is_symlink()
                     for p in (RECEIPT, RESULT, CANDIDATES, sap.daily_path(day))), "already_reserved")
    sap.need(not (root/sap.PREFIX).is_symlink() and
             not (root/sap.daily_path(day).parent).is_symlink() and not (root/PREFIX).is_symlink())
    elite.read_archive(ARCHIVE, INVENTORY)
    origin = sap.source_ref(Path("state"))
    claim = {"reserved_day":day, "reserved_attempts":ATTEMPTS,
             "daily_limit":sap.DAILY_LIMIT, "run_id":run_id, "status":"reserved",
             "attempts":0, "reserved_at":now.isoformat(), "original_commit":origin}
    sap.write(root/RECEIPT, claim, True)
    sap.write(root/sap.daily_path(day), ledger(day, run_id), True)

def ledger(day, run_id):
    return {"day":day,"reserved_attempts":ATTEMPTS,"daily_limit":sap.DAILY_LIMIT,
            "run_id":run_id,"purpose":"elite-gap-20261018"}

def proof(candidates, claim, recipe_sha):
    sap.need(re.fullmatch(r"[a-f0-9]{40}",recipe_sha) is not None,"recipe_pin")
    sap.need(claim["status"]=="completed_research" or not candidates,"stopped_candidates")
    ids=[r["official_match_id"] for r in candidates]
    native=[r["source_event_id"] for r in candidates]
    sap.need(len(ids)==len(set(ids)) and len(native)==len(set(native)),"duplicate_candidate")
    sap.need(len(candidates)<=247 and len(candidates)<=claim.get("counts",{}).get("anchored_gap_candidates",0),
             "candidate_count")
    artifact={"schema":"sap-elite-candidate-v1","canonical_ready":False,
              "provider":"sportsapipro-v2","source_scope":"sap_native","target_scope":"official-elite-archive",
              "source_player_id_order":"official_home_away",
              "scope":DAY,"archive_blob":elite.ARCHIVE_BLOB,"archive_sha256":elite.ARCHIVE_SHA256,
              "inventory_blob":elite.INVENTORY_BLOB,"baseline_commit":claim["original_commit"],
              "recipe_commit":recipe_sha,"rows":sorted(candidates,key=lambda r:r["official_match_id"])}
    digest=hashlib.sha256((json.dumps(artifact,sort_keys=True,ensure_ascii=False)+"\n").encode()).hexdigest()
    manifest={"canonical_ready":False,"schema":"sap-elite-aggregate-v2",
              "scope":DAY,"counts":claim.get("counts",{}),"status":claim["status"],
              "candidate_rows":len(candidates),"candidate_sha256":digest,
              "archive_blob":elite.ARCHIVE_BLOB,"inventory_blob":elite.INVENTORY_BLOB,
              "baseline_commit":claim["original_commit"],"recipe_commit":recipe_sha}
    return artifact,manifest

def collect(root, key, run_id, now):
    sap.need(isinstance(key,str) and bool(key) and key.strip()==key and
             not any(c in key for c in "\r\n"), "invalid_key")
    claim=json.loads((root/RECEIPT).read_text())
    day=now.date().isoformat()
    sap.need(claim["status"]=="reserved" and claim["attempts"]==0 and
             claim["reserved_attempts"]==ATTEMPTS and claim["daily_limit"]==sap.DAILY_LIMIT
             and claim["run_id"]==run_id and claim["reserved_day"]==day
             and not (root/RESULT).exists() and not (root/CANDIDATES).exists(), "reservation_mismatch")
    sap.need(json.loads((root/sap.daily_path(day)).read_text())==ledger(day,run_id),
             "reservation_mismatch")
    import subprocess
    def git(*args):
        return subprocess.run(["git","-C",str(root),*args],check=True,capture_output=True,timeout=10).stdout
    sap.need(git("rev-parse","HEAD")==git("rev-parse","FETCH_HEAD"),"reservation_not_durable")
    for path in (RECEIPT,sap.daily_path(day)):
        sap.need(not (root/path).is_symlink() and
                 git("show","HEAD:"+path.as_posix())==(root/path).read_bytes(),"reservation_not_durable")
    sap.need(claim["original_commit"]==sap.source_ref(Path("state")),"original_ref_changed")
    refs=elite.read_archive(ARCHIVE, INVENTORY)
    candidates=[]
    execute(refs,key,claim,sap.fetch,lambda:datetime.now(timezone.utc),capture=candidates)
    if claim["status"] != "completed_research":
        candidates=[]
    artifact, manifest = proof(candidates, claim, os.environ["GITHUB_SHA"])
    claim["candidate_rows"]=manifest["candidate_rows"]
    claim["candidate_sha256"]=manifest["candidate_sha256"]
    # Private isolated branch only. No raw payloads or names; all rows remain noncanonical.
    # Local files are staged with receipt in one CAS commit by the shared shell guard.
    sap.write(root/CANDIDATES,artifact,True)
    sap.need(hashlib.sha256((root/CANDIDATES).read_bytes()).hexdigest()==manifest["candidate_sha256"],
             "candidate_hash_mismatch")
    sap.write(root/RESULT,manifest,True)
    sap.write(root/RECEIPT,claim)
    return claim["status"]=="completed_research"

def main():
    sap.need(allowed(os.environ),"not_approved")
    now=datetime.now(timezone.utc)
    run_id=os.environ["GITHUB_RUN_ID"]
    if sys.argv[1:]==["reserve"]:
        reserve(Path("sap-state"), now, run_id)
    elif sys.argv[1:]==["collect"]:
        return 0 if collect(Path("sap-state"),os.environ.get("SAP_TTTBT"),run_id,now) else 1
    else:
        raise sap.Stop("invalid_command")
    return 0

if __name__=="__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(1)
