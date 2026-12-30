"""Private Czech Liga Pro research ledger. Only fresh Fortuna boards can issue picks."""
import csv
import json
import math
import tempfile
from pathlib import Path
from datetime import timedelta

from ttbt_totals import band
from ttbt_coverage import paired, snapshots
from ttbt import forecasts, parse_time, read_history
from ttbt_pulse_daily import TZ, timestamp, write_once
from ttbt_pulsescore import FIXTURE_FIELDS, RESULT_FIELDS, LEAGUES, normalize

LEAGUE = LEAGUES["czech"][0]
REPORTS = Path(__file__).parent/"reports"


def save_csv(path, fields, rows):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(rows)


def merge(history, rows):
    ids = {r[12]: key for key, r in history.items()}
    for row in rows:
        key = row[0]
        if ids.setdefault(row[12], key) != key:
            raise ValueError("conflicting betradar ID")
        old = history.setdefault(key, row)
        if old[:8] + old[12:] != row[:8] + row[12:]:
            raise ValueError("conflicting final, refusing overwrite")
    return history


def issue(history, fixtures, now, prior, official=None, links=None):
    league = LEAGUE if official is None else LEAGUES["elite"][0]
    fresh = [f for f in fixtures if f[6] and f[0] not in prior and f[0] not in history
             and timedelta(0) <= now - parse_time(f[11]) <= timedelta(minutes=10)
             and parse_time(f[3]) > now + timedelta(minutes=2)]
    with tempfile.TemporaryDirectory() as temp:
        results, board = Path(temp)/"history.csv", Path(temp)/"board.csv"
        if official is None:
            save_csv(results, RESULT_FIELDS, history.values())
            save_csv(board, FIXTURE_FIELDS, fresh)
        else:
            from ttbt_official_elite import RESULT_FIELDS as OFFICIAL_FIELDS
            save_csv(results, OFFICIAL_FIELDS, (r for r in official.values() if r[7]=="final"))
            fresh = [f+links[f[0]]["ids"] for f in fresh if f[0] in links]
            save_csv(board, FIXTURE_FIELDS+["player_a_id","player_b_id"],fresh)
        matches, ledger = read_history([], league, [results], as_of=now)
        if (official is None and len(matches)!=len(history)) or not matches:
            raise ValueError("incomplete history import")
        shadow = []
        report = forecasts(matches, board, now, "blend", league, shadow_rows=shadow)
        report["shadow"] = shadow
    bands = load(REPORTS/"czech-top.json")["train_2024"]
    for trial in shadow:
        trial["match_name"] = f"{trial['player_a']} – {trial['player_b']}"
        trial["issued_at_utc"] = now.isoformat()
        if official is None:
            trial["totals_research"] = bands[band(trial["market_probability"])]
        else:
            trial["official"] = links[trial["event_id"]]
    eligible = [t for t in shadow if t["probability"]>=.60 and t["odds"]>=1.50]
    report["model"] = "market-ratings-top-v1"
    report["model_version"] = "top-1.0"
    report["matched_candidates"] = len(eligible)
    report["skipped"].pop("below_1_50_or_no_model_edge", None)
    report["skipped"]["below_top_threshold"] = len(shadow)-len(eligible)
    report["top"] = sorted(eligible,key=lambda t:(-t["probability"],t["start_utc"],t["event_id"]))[:5]
    report["history_count"] = len(matches)
    report["fresh_unissued"] = len(fresh)
    return report


def evaluate(prior, history, now):
    settled, pending, overdue = {}, 0, 0
    for key, p in prior.items():
        row = history.get(key)
        if not row:
            pending += 1
            overdue += parse_time(p["start_utc"]) < now - timedelta(hours=24)
            continue
        if row[1:4] != [p["start_utc"], p["player_a"], p["player_b"]] or row[12] != p["betradar_id"]:
            raise ValueError("settlement identity mismatch")
        win = p["selection"] == row[2 if row[4] > row[5] else 3]
        item = {"won": win, "profit": p["odds"] - 1 if win else -1}
        for field in ("probability", "market_probability"):
            q = p[field]
            item[field] = -math.log(max(1e-15, q if win else 1-q))
        if "totals_research" in p:
            model = p["totals_research"]
            points = sum(map(int,(row[13]+";"+row[14]).split(";")))
            item["points_error"] = abs(points-model["points"])
            item["sets_error"] = abs(row[4]+row[5]-model["sets"])
        settled[key] = item
    n = len(settled)
    def mean(field):
        return sum(item[field] for item in settled.values())/n if n else None
    totals = [item for item in settled.values() if "sets_error" in item]
    return {"totals_n":len(totals),
            **{k+"_mae":sum(t[k+"_error"] for t in totals)/len(totals) if totals else None
               for k in ("sets","points")}, "settled": n, "pending": pending, "overdue": overdue, "accuracy": mean("won"),
            "roi": mean("profit"), "model_log_loss": mean("probability"),
            "market_log_loss": mean("market_probability"), "details": settled}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def publish(root, receipts, now, targets=(), code="czech", other_issued=0, board_only=False,scope=None):
    if scope is not None and (code!="elite" or not board_only):
        raise ValueError("Scoped Elite board only")
    league = LEAGUES[code][0]
    history = load(root/"history.json")
    prior, trials = {}, {}
    for path in sorted(root.glob("issues/*/*.json")):
        for trial in load(path)["shadow"]:
            trials[trial["event_id"]] = trial
        for pick in load(path)["top"]:
            if pick["event_id"] in prior:
                raise ValueError("duplicate issue")
            prior[pick["event_id"]] = pick
    rows, fixtures, audit = normalize(receipts, code, now)
    if board_only and (code!="elite" or len(receipts)!=1 or audit["inputs"][0]["kind"]!="events"):
        raise ValueError("Elite board only")
    if (not rows and not board_only) or audit["counts"]["quarantined_conflicting_ids"]:
        raise ValueError("missing or ambiguous finals")
    merge(history, rows)
    day = now.astimezone(TZ).date().isoformat()
    folder = root/"issues"/day
    issued = sum(len(load(path)["top"]) for path in folder.glob("*.json"))
    seen = {p["betradar_id"] for p in prior.values()} | {r[12] for r in history.values()}
    official = links = None
    if code=="elite":
        from ttbt_elite_live import link, audit_finals
        official = load(root/"official.json")
        audit["official_finals"] = audit_finals(official,rows,now)
        if audit["official_finals"].get("conflict"):
            raise ValueError("conflicting Elite final")
        links = link(official,fixtures,now)
        if scope is not None:
            # Full link first: filtering before matching can hide ambiguity.
            fixtures = [f for f in fixtures if f[0] in links
                        and links[f[0]]["official_event"] in scope]
            links = {f[0]:links[f[0]] for f in fixtures}
    report = issue(history, [f for f in fixtures if f[13] not in seen], now, prior,official,links)
    if code=="elite":
        claimed={k for path in (root/"nike").glob("*.json") for k in load(path)["picks"]}
        report["top"]=[t for t in report["top"] if t["official"]["official_event"] not in claimed]
    report["top"] = report["top"][:max(0, 5-issued-other_issued)]
    report["board"] = snapshots(fixtures,report,history,prior,now)
    if official is not None:
        for record in report["board"]:
            ref = links.get(record["event_id"])
            record["official"] = ref
            record["history_a"],record["history_b"] = ref["counts"] if ref else (None,None)
            if not ref:
                record["decision"] = "unmatched_official"
    report["shadow"] = [t for t in report["shadow"] if t["event_id"] not in trials]
    from ttbt_markets import attach
    attach(receipts,report["board"])
    report["audit"] = audit
    report["targets"] = list(targets)
    if official is not None:
        from ttbt_elite_live import settle
        history_for_score = settle(history,official,{**trials,**prior})
    else:
        history_for_score = history
    score = evaluate(prior, history_for_score, now)
    score["paired"] = {league:{
        "top":paired(prior,history_for_score),
        "first_eligible":paired(trials,history_for_score),
        "never_top":paired({k:t for k,t in trials.items() if k not in prior},history_for_score)}}
    score["pending"] += len(report["top"])
    score["shadow"] = evaluate(trials, history_for_score, now)
    score["shadow"]["pending"] += len(report["shadow"])
    folder.mkdir(parents=True, exist_ok=True)
    write_once(folder/(now.strftime("%H%M%S")+".json"), report)
    for name, value in (("history", history), ("performance", score)):
        (root/(name+".json")).write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False),
                                         encoding="utf-8")
    today = [p for path in folder.glob("*.json") for p in load(path)["top"]]
    print(f"Finals {len(history)}, issued today {len(today)}, settled {score['settled']}, overdue {score['overdue']}")
    return report, today, score

def preview(today, fixtures, now, league=LEAGUE):
    """Only still-confirmed frozen prices, with a client-enforced expiry."""
    current = {f[0]:f for f in fixtures if f[6]}
    top = []
    for p in today:
        f = current.get(p["event_id"])
        if not f or f[3:6] != [p["start_utc"],p["player_a"],p["player_b"]]:
            continue
        if f[13:17] != [p[k] for k in ("betradar_id","market_id","home_selection_id","away_selection_id")]:
            continue
        if list(map(float,f[6:8])) != [p["odds_a"],p["odds_b"]] or f[10]!="Fortuna SK":
            continue
        expiry = min(parse_time(f[3]),parse_time(f[11])+timedelta(minutes=10),parse_time(f[8])+timedelta(hours=6))
        if not parse_time(f[11]) <= now < expiry:
            continue
        top.append({**{k:p[k] for k in ("event_id","start_utc","player_a","player_b","selection",
                                         "probability","odds","bookmaker","source")},
                    "match_name":f"{f[4]} – {f[5]}", "odds_a":p["odds_a"], "odds_b":p["odds_b"],
                    "verified_at":f[11],"expires_at":expiry.isoformat()})
    return {"schema":"ttbt.top.v1","research_only":True,"generated_at":now.isoformat(),
            "league":league,"top":sorted(top,key=lambda p:p["start_utc"])}
