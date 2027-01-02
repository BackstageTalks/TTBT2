"""Provider-free staging of previously archived 2025 AllSports facts.

Source facts only: never load this output into active history or Elo automatically.
"""
import argparse
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

ROOT = Path("research/allsports-history/v1/days")
BET = Path("research/tdb-betdone-historical/v1")
ACTIVE = Path("research/tdb-apish-other-three/v1")
OUT = Path("research/tdb-allsports-2025-selective/v1")
APPROVAL = "OWNER_APPROVED_TDB_ALLSPORTS_2025_SOURCE_STAGE"
LABELS = {
    "1369": {"Czech Liga Pro Czech Republic": "Czech Liga Pro", "TT Cup Czech Republic": "TT Cup"},
    "1713": {"Setka Cup Ukraine": "Setka Cup"},
}
BET_FILES = {"Czech Liga Pro": "czech-liga-pro.csv.gz",
             "TT Cup": "tt-cup.csv.gz", "Setka Cup": "setka-cup.csv.gz"}
FIRST = {"1369": dt.date(2025, 3, 22), "1713": dt.date(2025, 3, 23)}
LAST = dt.date(2025, 12, 31)


class Stop(Exception):
    pass


def require(ok, code):
    if not ok:
        raise Stop(code)


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(root, rel, pins):
    path = root / rel
    require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()),
            "missing_or_unsafe_source")
    data = path.read_bytes()
    pins[str(rel)] = {"sha256": sha(data), "bytes": len(data)}
    return data


def stamp(value):
    t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(t.utcoffset() is not None, "naive_time")
    return t.astimezone(dt.timezone.utc).isoformat()


def ident(value):
    return str(value) if type(value) in (str, int) and re.fullmatch(r"[1-9][0-9]{0,20}", str(value)) else None


@lru_cache(maxsize=16384)
def tokens(value):
    if not isinstance(value, str):
        return ()
    norm = unicodedata.normalize("NFKD", value.casefold())
    norm = "".join(c for c in norm if not unicodedata.combining(c))
    return tuple(sorted(re.findall(r"[^\W_]+", norm, re.UNICODE)))


def compatible(a, b):
    """Conservative possible alias only for holding competing claims, never linking."""
    if len(a) < 2 or len(b) < 2:
        return bool(a and b and set(a) & set(b))
    if a == b:
        return True
    for x, y in ((a, b), (b, a)):
        initials = [v for v in x if len(v) == 1]
        full = [v for v in x if len(v) > 1]
        rest = [v for v in y if v not in x]
        if len(initials) == 1 and full and all(v in y for v in full) and len(rest) == 1 and rest[0].startswith(initials[0]):
            return True
    return False


def legal(sets, points):
    if (not isinstance(sets, list) or len(sets) != 2 or not all(type(v) is int for v in sets)
            or sorted(sets) not in ([0, 3], [1, 3], [2, 3]) or not isinstance(points, list)
            or len(points) != sum(sets)):
        return False
    wins = [0, 0]
    for pair in points:
        if not isinstance(pair, list) or len(pair) != 2 or not all(type(v) is int and v >= 0 for v in pair):
            return False
        hi, lo = max(pair), min(pair)
        if max(wins) >= 3 or not (hi == 11 and lo <= 9 or hi > 11 and hi - lo == 2):
            return False
        wins[int(pair[1] > pair[0])] += 1
    return wins == sets


def fact(row, category, day):
    if not isinstance(row, list) or len(row) < 6 or row[4] not in LABELS[category] or row[5] != "finished":
        return None
    require(len(row) >= 9, "missing_native")
    t = stamp(row[1])
    if t[:10] != day:
        return None
    event = ident(row[0])
    ids = row[8]
    require(event and isinstance(ids, list) and len(ids) == 2 and all(ident(v) for v in ids)
            and ident(ids[0]) != ident(ids[1]), "invalid_native")
    require(legal(row[6], row[7]) and all(len(tokens(n)) >= 2 for n in row[2:4]), "invalid_result")
    return {"league": LABELS[category][row[4]], "scheduled_utc": t,
            "source": "allsports", "native_event_id": event,
            "native_player_ids": [ident(v) for v in ids], "names": row[2:4],
            "sets": row[6], "points": row[7], "canonical_ready": False}


def from_bet(raw, expected_league):
    rows = []
    for row in csv.DictReader(io.StringIO(gzip.decompress(raw).decode("utf-8-sig"))):
        if row["league"] != expected_league:
            raise Stop("wrong_betdone_league")
        t = stamp(row["scheduled_utc"])
        if t[:4] != "2025":
            continue
        sets = [int(row[k]) for k in ("sets_home", "sets_away")]
        points = [[int(v) for v in p.split("-")] for p in row["set_scores"].split()]
        require(legal(sets, points) and row["canonical_ready"].casefold() in ("false", "0"),
                "unexpected_betdone_row")
        names = [row["home_name"], row["away_name"]]
        require(all(tokens(n) for n in names), "unexpected_betdone_names")
        # No odds included. Stable whole-source identity, not a row number alone.
        ref = [row["source_sha256"], row["source_row"]]
        require(re.fullmatch(r"[a-f0-9]{64}", ref[0]) and re.fullmatch(ref[0]+r":\d+", ref[1]), "invalid_betdone_ref")
        rows.append({"league": expected_league, "scheduled_utc": t, "names": names, "sets": sets,
                     "points": points, "betdone_ref": ref})
    return rows


def orientations(a, b, full=False):
    a_names = [tokens(n) for n in a["names"]]
    b_names = [tokens(n) for n in b["names"]]
    match = (lambda x, y: x == y and len(x) >= 2 and all(len(w) > 1 for w in x)) if full else compatible
    return [flip for flip in (False, True) if
            all(match(a_names[i], b_names[1-i if flip else i]) for i in (0, 1))]


def exact(a, b, flip):
    return (a["scheduled_utc"] == b["scheduled_utc"] and
            a["sets"] == (b["sets"][::-1] if flip else b["sets"]) and
            a["points"] == ([p[::-1] for p in b["points"]] if flip else b["points"]))


def classify(facts, bet):
    """Stage exact full-name-orientable matches or separable source-only candidates.

    Keep both categories source-only. Any source-native duplicate event, a simultaneous
    same-player appearance, multiple exact references, or compatible pair with inconsistent
    kickoff/vector remains held. No global name mapping or inferred canonical player ID.
    """
    by_day, by_native, appearances, name_appearances = defaultdict(list), defaultdict(list), Counter(), Counter()
    refs = Counter(tuple(r["betdone_ref"]) for r in bet)
    bet_appearances = Counter()
    for b in bet:
        by_day[b["league"], b["scheduled_utc"][:10]].append(b)
        for n in b["names"]:
            bet_appearances[b["league"], b["scheduled_utc"], tokens(n)] += 1
    for a in facts:
        by_native[a["native_event_id"]].append(a)
        appearances.update((a["scheduled_utc"], p) for p in a["native_player_ids"])
        name_appearances.update((a["league"], a["scheduled_utc"], tokens(n)) for n in a["names"])
    candidates, matched, report = [], [], defaultdict(Counter)
    for a in facts:
        counts = report[a["league"]]
        counts["legal_observations"] += 1
        if len(by_native[a["native_event_id"]]) != 1 or any(
                appearances[a["scheduled_utc"], p] != 1 for p in a["native_player_ids"]) or any(
                name_appearances[a["league"], a["scheduled_utc"], tokens(n)] != 1 for n in a["names"]):
            counts["held_duplicate_or_simultaneous"] += 1
            continue
        related, eligible = [], []
        for b in by_day[a["league"], a["scheduled_utc"][:10]]:
            possible = orientations(a, b)
            if possible or (a["scheduled_utc"] == b["scheduled_utc"] and
                    (any(compatible(tokens(n), tokens(m)) for n in a["names"] for m in b["names"])
                     or any(exact(a, b, flip) for flip in (False, True)))):
                related.append(b)
            full = orientations(a, b, full=True)
            valid = [flip for flip in full if exact(a, b, flip)]
            if len(valid) == 1 and refs[tuple(b["betdone_ref"])] == 1 and all(
                    bet_appearances[b["league"], b["scheduled_utc"], tokens(n)] == 1 for n in b["names"]):
                eligible.append((b, valid[0]))
        if len(eligible) == 1:
            b, flip = eligible[0]
            matched.append((a, b, flip))
        elif related or eligible:
            counts["held_compatible_or_conflict"] += 1
        else:
            candidates.append(dict(a, classification="source_only_vs_betdone"))
            counts["source_only_vs_betdone"] += 1
    claims = Counter(tuple(b["betdone_ref"]) for _, b, _ in matched)
    for a, b, flip in matched:
        counts = report[a["league"]]
        if claims[tuple(b["betdone_ref"])] != 1:
            counts["held_multiple_betdone_claim"] += 1
            continue
        candidates.append(dict(a, classification="exact_betdone_identity_candidate",
                               betdone_ref=b["betdone_ref"], reversed_betdone=flip))
        counts["exact_betdone_identity_candidate"] += 1
    return sorted(candidates, key=lambda a: (a["league"], a["scheduled_utc"], a["native_event_id"])), {
        league: dict(counts) for league, counts in sorted(report.items())}


def verify_active_scope(root, pins):
    raw = read(root, ACTIVE/"manifest.json", pins)
    m = json.loads(raw)
    for league in BET_FILES:
        require(set(m["staged_artifact"]["by_year"][league]) == {"2026"}, "active_archive_scope_changed")
    data = read(root, ACTIVE/"matches.csv.gz", pins)
    require(sha(data) == m["staged_artifact"]["sha256"], "active_archive_digest_mismatch")
    # Verify actual active archive date, without loading its historic odds or model config.
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
        for row in csv.DictReader(io.TextIOWrapper(gz, encoding="utf-8")):
            require(row["scheduled_utc"][:4] == "2026", "active_archive_year_changed")


def reconstruct(root):
    pins = {}
    verify_active_scope(root, pins)
    bet_manifest = json.loads(read(root, BET/"manifest.json", pins))
    bet = []
    for league, name in BET_FILES.items():
        raw = read(root, BET/name, pins)
        require(sha(raw) == bet_manifest["files"][league]["sha256"], "betdone_digest_mismatch")
        bet.extend(from_bet(raw, league))
    facts, invalid = [], Counter()
    for cat, first in FIRST.items():
        dates = [(first + dt.timedelta(days=i)).isoformat() for i in range((LAST-first).days+1)]
        for day in dates:
            rel = ROOT/cat/(day+".json.gz")
            rows = json.loads(gzip.decompress(read(root, rel, pins)))
            require(isinstance(rows, list), "wrong_source_shape")
            for row in rows:
                try:
                    a = fact(row, cat, day)
                    if a is not None:
                        a["source_path"] = str(rel)
                        a["source_sha256"] = pins[str(rel)]["sha256"]
                        facts.append(a)
                except (Stop, ValueError, TypeError, KeyError, IndexError, AttributeError):
                    invalid[cat] += 1
    rows, counts = classify(facts, bet)
    # Never claim canonical match completeness on the amount of source facts.
    blob = gzip.compress(canonical({"schema": "tdb-allsports-2025-source-v1", "canonical_ready": False,
                                    "rows": rows}), mtime=0)
    report = {"schema": "tdb-allsports-2025-stage-v1", "inputs_sha256": sha(canonical(pins)),
              "source_inputs": len(pins), "counts": counts, "invalid_held_by_category": dict(invalid),
              "candidate_rows": len(rows), "artifact_sha256": sha(blob),
              "artifact_bytes": len(blob), "provider_calls": 0, "canonical_write": False,
              "canonical_ready": 0, "classification_scope": "versus BetDone only; active API.SH archive 2026"}
    return blob, report


def guard(env, digest):
    expected = {"GITHUB_REPOSITORY": "BackstageTalks/TTBT2", "GITHUB_REF": "refs/heads/main",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
                "SPORT_SPLIT_ENABLED": "on", "DATA_REPO": "BackstageTalks/TTBT",
                "TTBT_ALLSPORTS_2025_STAGE_ENABLED": "on", "OWNER_APPROVAL": APPROVAL}
    require(all(env.get(k) == v for k, v in expected.items()), "stage_disabled")
    approved = env.get("APPROVED_MAIN_SHA", "")
    require(re.fullmatch(r"[a-f0-9]{40}", approved) and approved == env.get("GITHUB_SHA")
            and digest == env.get("APPROVED_INPUTS_SHA256"), "exact_approval_missing")


def write_stage(root, data, report):
    folder = root/OUT
    manifest = canonical(report)+b"\n"
    if folder.exists():
        require(folder.is_dir() and not folder.is_symlink() and folder.resolve().is_relative_to(root.resolve()) and
                (folder/"matches.json.gz").is_file() and not (folder/"matches.json.gz").is_symlink() and
                (folder/"manifest.json").is_file() and not (folder/"manifest.json").is_symlink() and
                (folder/"matches.json.gz").read_bytes() == data and
                (folder/"manifest.json").read_bytes() == manifest, "existing_stage_differs")
        return False
    require(not folder.is_symlink(), "unsafe_stage_path")
    require(folder.parent.resolve().is_relative_to(root.resolve()), "unsafe_stage_parent")
    folder.mkdir(parents=True, exist_ok=False)
    with (folder/"matches.json.gz").open("xb") as f:
        f.write(data)
    with (folder/"manifest.json").open("xb") as f:
        f.write(manifest)
    return True


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--perform", action="store_true")
    args = p.parse_args(argv)
    try:
        root = Path("state").resolve()
        data, report = reconstruct(root)
        if args.perform:
            guard(os.environ, report["inputs_sha256"])
            new = write_stage(root, data, report)
        else:
            new = False
        print(json.dumps({**report, "new_stage": new}, sort_keys=True))
        return 0
    except (Stop, ValueError, TypeError, KeyError, IndexError, AttributeError, OSError):
        print('{"state":"stopped_safely","provider_calls":0,"canonical_write":false}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
