"""Offline, aggregate-only Sportmicro Direct proof for one fixed Elite day.

No API client, credentials, workflow, DB writes or automatic follow-up. Input pages
are manually captured only after separate trial and rights gates. See docs.
"""
import argparse
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from ttbt_sap_identity_pilot import Stop, need, normalize_name, positive, number, valid_scores, utc

DAY = "2026-10-18"
NEXT_DAY = "2026-10-19"
LEAGUE_ID = 11528
LEAGUE = "TT Elite Series"
CAP, PAGE_SIZE, MAX_BYTES = 8, 50, 8_000_000
ARCHIVE_SHA256 = "e8e924e698670de22b0e75677be236145e839e5a5defd65107ac8b249c8e4c6d"
INVENTORY_BLOB = "cbf33f1b34bd8138e9fa0c1c91decbbe5336106e"
ARCHIVE_BLOB = "ad92c3950e361c8e0dde8ad8c6278672259f0d88"


def blob_sha(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def read_archive(path, inventory):
    raw = path.read_bytes()
    queue = inventory.read_bytes()
    need(hashlib.sha256(raw).hexdigest() == ARCHIVE_SHA256 and blob_sha(raw) == ARCHIVE_BLOB,
         "archive_pin_mismatch")
    need(blob_sha(queue) == INVENTORY_BLOB, "inventory_pin_mismatch")
    inv = json.loads(queue)
    need(inv["source_blobs"]["elite_enriched"] == ARCHIVE_BLOB, "inventory_archive_mismatch")
    need([v for v in inv["elite_known_missing_queue"] if v["date"] == DAY] ==
         [{"date": DAY, "missing": 247, "held_finals": 301}], "inventory_count_mismatch")
    source = json.loads(gzip.decompress(raw))
    result = []
    for mid, row in source["cards"].items():
        if row[1][:10] != DAY:
            continue
        need(row[0] == mid and row[6] == LEAGUE and row[7] == "final", "archive_shape")
        score = tuple(row[4:6])
        points = source["scores"].get(mid)
        need(points is None or valid_scores(score, points), "archive_points_invalid")
        result.append(dict(id=mid, time=utc(row[1]), names=tuple(map(normalize_name, row[2:4])),
                           players=tuple(row[8:10]), score=score,
                           points=None if points is None else tuple(map(tuple, points))))
    need(len(result) == 301 and sum(r["points"] is None for r in result) == 247,
         "archive_count_mismatch")
    return result


def read_pages(path):
    need(path.stat().st_size <= MAX_BYTES, "capture_too_large")
    return parse_pages(json.loads(path.read_bytes()))


def parse_pages(capture):
    """Fixed ordered offsets, no full-day claim if last page is still full."""
    need(isinstance(capture, dict) and set(capture) == {"provider", "day", "pages"}
         and capture["provider"] == "sportmicro-direct" and capture["day"] == DAY,
         "capture_scope")
    pages = capture["pages"]
    need(isinstance(pages, list) and 1 <= len(pages) <= CAP, "capture_page_cap")
    rows = []
    for i, page in enumerate(pages):
        need(isinstance(page, dict) and set(page) == {"offset", "http_status", "rows"} and
             type(page["offset"]) is int and page["offset"] == i * PAGE_SIZE and
             page["http_status"] == 200 and isinstance(page["rows"], list) and
             len(page["rows"]) <= PAGE_SIZE, "capture_page_invalid")
        need(i == len(pages) - 1 or len(page["rows"]) == PAGE_SIZE, "after_terminal_page")
        rows.extend(page["rows"])
    need(len(pages[-1]["rows"]) < PAGE_SIZE, "incomplete_capture")
    return rows, len(pages)


def parse_event(row):
    need(isinstance(row, dict) and row.get("league_id") == LEAGUE_ID and
         row.get("league_name") == LEAGUE and row.get("class_name") == "Poland", "wrong_league")
    stamp = utc(row["start_time"])
    need(stamp.date().isoformat() == DAY, "wrong_day")
    mid, tid = row.get("id"), row.get("tournament_id")
    ids = tuple(row.get(side + "_team_id") for side in ("home", "away"))
    need(positive(mid) and positive(tid) and all(positive(i) for i in ids) and ids[0] != ids[1],
         "missing_native_id")
    names = tuple(normalize_name(row[side + "_team_name"]) for side in ("home", "away"))
    need(names[0] != names[1], "same_name")
    if row.get("status_type") != "finished" or row.get("status") != {"type": "finished", "reason": "Ended"}:
        raise Stop("not_ended")
    s = tuple(row[side + "_team_score"] for side in ("home", "away"))
    need(all(isinstance(item, dict) for item in s), "invalid_score")
    score = tuple(v.get("current") for v in s)
    need(all(number(v) for v in score) and max(score) == 3 and min(score) < 3, "invalid_sets")
    n = sum(score)
    points = tuple(tuple(v.get(f"period_{i}") for v in s) for i in range(1, n + 1))
    need(all(v.get(f"period_{i}") is None for v in s for i in range(n + 1, 8)), "extra_period")
    need(valid_scores(score, points), "bad_points")
    return dict(id=mid, tournament=tid, time=stamp, names=names, players=ids, score=score, points=points)


def identity(r):
    return r["time"], tuple(sorted(r["names"]))


def oriented(ref, event):
    """Always in official home/away order; reverse every directional field together."""
    if event["names"] == ref["names"]:
        return event
    need(event["names"][::-1] == ref["names"], "orientation")
    return {**event, "names": event["names"][::-1], "players": event["players"][::-1],
            "score": event["score"][::-1], "points": tuple(p[::-1] for p in event["points"])}


def audit(refs, rows, capture=None):
    need(capture is None or (isinstance(capture, list) and not capture), "capture_not_empty")
    counts = Counter(official_finals=len(refs), known_gaps=sum(r["points"] is None for r in refs),
                     provider_rows=len(rows))
    references = defaultdict(list)
    for r in refs:
        references[identity(r)].append(r)
    need(all(len(v) == 1 for v in references.values()), "archive_ambiguous")
    # Reject snapshot scope violations or duplicate IDs even if a duplicate row is otherwise malformed.
    seen_ids = set()
    candidates = defaultdict(list)
    for row in rows:
        need(isinstance(row, dict) and row.get("league_id") == LEAGUE_ID and
             row.get("league_name") == LEAGUE and row.get("class_name") == "Poland",
             "capture_wrong_league")
        stamp = utc(row["start_time"])
        need(stamp.date().isoformat() == DAY, "capture_wrong_day")
        mid = row.get("id")
        need(positive(mid) and mid not in seen_ids, "capture_repeat_or_invalid_id")
        seen_ids.add(mid)
        try:
            event = parse_event(row)
        except (Stop, KeyError, TypeError, ValueError, OverflowError):
            counts["unusable"] += 1
            continue
        candidates[identity(event)].append(event)
        counts["legal_vectors"] += 1
    pairs, old_to_new, new_to_old = [], defaultdict(set), defaultdict(set)
    anchor = set()
    anchor_witness = defaultdict(list)
    blocked_official, blocked_provider = set(), set()
    for key, events in candidates.items():
        ref = references.get(key)
        if not ref:
            counts["unmatched_provider"] += len(events)
            continue
        if len(events) != 1:
            counts["ambiguous"] += len(events)
            continue
        ref = ref[0]
        event = oriented(ref, events[0])
        if ref["score"] != event["score"]:
            counts["set_result_conflict"] += 1
            blocked_official.update(ref["players"]); blocked_provider.update(event["players"])
            continue
        if ref["points"] is not None and ref["points"] != event["points"]:
            counts["anchor_points_conflict"] += 1
            blocked_official.update(ref["players"]); blocked_provider.update(event["players"])
            continue
        counts["exact_set_result"] += 1
        for official, provider in zip(ref["players"], event["players"]):
            old_to_new[official].add(provider)
            new_to_old[provider].add(official)
            if ref["points"] is not None:
                anchor.add((official, provider))
                if capture is not None:
                    anchor_witness[(official,provider)].append({"official_anchor_match_id":ref['id'],
                                                               "source_anchor_event_id":event['id'],
                                                               "utc":ref['time'].isoformat()})
        pairs.append((ref, event, events[0]["names"] != ref["names"]))
    for ref, event, reversed_sides in pairs:
        mapping = list(zip(ref["players"], event["players"]))
        stable = all(len(old_to_new[a]) == len(new_to_old[b]) == 1 and
                     (a, b) in anchor for a, b in mapping)
        if ref["points"] is not None:
            counts["exact_point_anchor"] += 1
            counts["stable_point_anchor"] += stable
        else:
            counts["exact_gap_candidates"] += 1
            counts["anchored_gap_candidates" if stable else "held_unproven_player_id"] += 1
            if capture is not None and stable:
                if set(ref["players"]) & blocked_official or set(event["players"]) & blocked_provider:
                    counts["artifact_held_conflicting_player"] += 1
                elif len(ref["players"]) != 2 or len(set(ref["players"])) != 2 or not all(
                        (isinstance(pid, str) and bool(pid) and pid.strip() == pid) or positive(pid)
                        for pid in ref["players"]):
                    counts["artifact_held_invalid_official_id"] += 1
                else:
                    capture.append({"official_match_id":ref["id"],
                                    "official_player_ids":list(ref["players"]),
                                    "source_event_id":event["id"],
                                    "source_player_ids":list(event["players"]),
                                    "source_tournament_id":event["tournament"],
                                    "utc":ref["time"].isoformat(),
                                    "reversed":reversed_sides,
                                    "player_anchor_witnesses":[sorted(anchor_witness[k],key=lambda w:(w["official_anchor_match_id"],w["source_anchor_event_id"]))[0] for k in mapping],
                                    "score":list(event["score"]),
                                    "points":[list(pair) for pair in event["points"]]})
    counts["gaps_remaining_if_approved"] = counts["known_gaps"] - (len(capture) if capture is not None else counts["anchored_gap_candidates"])
    if capture is not None:
        counts["artifact_candidate_rows"] = len(capture)
    counts["conflicting_official_players"] = sum(len(v) > 1 for v in old_to_new.values())
    counts["conflicting_provider_players"] = sum(len(v) > 1 for v in new_to_old.values())
    # All results are proof/candidates only: any conflicts require independent review.
    return dict(counts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--capture", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        refs = read_archive(args.archive, args.inventory)
        rows, pages = read_pages(args.capture)
        report = audit(refs, rows)
    except Exception:
        print(json.dumps({"state": "rejected", "provider_calls": 0, "canonical_write": False}))
        return 1
    print(json.dumps({"state": "offline_evidence", "day": DAY, "captured_pages": pages,
                      "provider_calls": 0, "canonical_write": False, "counts": report}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
