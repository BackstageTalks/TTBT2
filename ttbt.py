from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import math
import random
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path

UTC = dt.timezone.utc
LAG = dt.timedelta(days=2)
MIN_HISTORY = 15
MAX_IDLE = dt.timedelta(days=90)
MODEL_VERSION = "ttbt-elo-v1"
DEFAULT_BEGIN = dt.date(2020, 1, 1)


def parse_time(value: str) -> dt.datetime:
    result = dt.datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("timestamp needs an explicit UTC offset")
    return result.astimezone(UTC)


def player(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def plain(name):
    """The official schedule has no diacritics: Zrčál Fiktoš is Zrcal Fiktos there."""
    return ''.join(c for c in unicodedata.normalize('NFKD',name) if not unicodedata.combining(c)).replace('ł','l').replace('Ł','L')


def competitor_keys(a: str, b: str, a_id: str | None, b_id: str | None) -> tuple[str,str]:
    if not a_id and not b_id:
        return player(a),player(b)
    if not a_id or not b_id or not all(
            re.fullmatch(r"[a-z0-9._-]+:[A-Za-z0-9._:-]+", identity)
            for identity in (a_id,b_id)):
        raise ValueError("use both namespaced player IDs or neither")
    return "id|"+a_id, "id|"+b_id


def price(value: str | None) -> float | None:
    try:
        p = float((value or "").strip().replace(",", "."))
    except ValueError:
        return None
    return p if math.isfinite(p) and p > 1 else None


@dataclass(frozen=True)
class Match:
    identity: str
    day: dt.date
    a: str
    b: str
    sets_a: int
    sets_b: int
    odds_a: float | None
    odds_b: float | None

    @property
    def y(self) -> int:
        return int(self.sets_a > self.sets_b)


@dataclass
class Source:
    files: list[dict] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)


def read_history(paths: list[Path], league: str, normalized: list[Path] | None = None,
                 as_of: dt.datetime | None = None) -> tuple[list[Match], Source]:
    """Archive adapter plus optional owned normalized results; no odds enter rating updates."""
    ledger = Source()
    matches: dict[str, Match] = {}
    conflicts: set[str] = set()
    archive_end: dt.date | None = None
    for path, is_normalized in [(p, False) for p in paths] + [(p, True) for p in normalized or []]:
        raw = path.read_bytes()
        ledger.files.append({"name": path.name, "sha256": hashlib.sha256(raw).hexdigest(),
                             "format": "normalized-results-v1" if is_normalized else "bet-done"})
        stream = raw.decode("utf-8-sig").splitlines()
        reader = csv.DictReader(stream, delimiter="," if is_normalized else ";")
        if not reader.fieldnames:
            raise ValueError(f"{path.name}: empty CSV")
        names = {name.casefold().strip(): name for name in reader.fieldnames}
        if is_normalized:
            required = {"event_id", "start_utc", "player_a", "player_b", "sets_a", "sets_b",
                        "competition", "status"}
        else:
            required = {"event date", "event time (utc)", "tournament", "player 1", "player 2", "match result (sets)",
                        "player 1 closing odds", "player 2 closing odds"}
        if not required <= names.keys():
            raise ValueError(f"{path.name}: missing columns {sorted(required - names.keys())!r}")
        for original in reader:
            row = {k: (original[n] or "").strip() for k, n in names.items()}
            ledger.counts["raw"] += 1
            if is_normalized:
                if row["competition"] != league or row["status"] != "final":
                    ledger.counts["skipped_status_or_competition"] += 1
                    continue
                try:
                    kickoff = parse_time(row["start_utc"])
                    date = kickoff.date()
                    if row.get("retrieved_at_utc"):
                        observed_at = parse_time(row["retrieved_at_utc"])
                        if observed_at <= kickoff or (as_of is not None and observed_at > as_of):
                            ledger.counts["result_retrieval_outside_cutoff"] += 1
                            continue
                    score = int(row["sets_a"]), int(row["sets_b"])
                except ValueError:
                    ledger.counts["invalid_date_or_score"] += 1
                    continue
                if archive_end is not None and date <= archive_end:
                    raise ValueError(f"{path.name}: normalized data overlap the Bet-Done archive ({date} <= {archive_end})")
                identity = row["event_id"]
                a,b = competitor_keys(row["player_a"],row["player_b"],
                                      row.get("player_a_id"),row.get("player_b_id"))
                oa = ob = None
                if ":" not in identity or identity.startswith("betdone:"):
                    raise ValueError("normalized event_id must be namespaced to a non-Bet-Done provider")
            else:
                if row["tournament"] != league:
                    ledger.counts["skipped_status_or_competition"] += 1
                    continue
                try:
                    start = dt.datetime.strptime(
                        f"{row['event date']} {row['event time (utc)']}", "%d.%m.%Y %H:%M")
                    date = start.date()
                except ValueError:
                    ledger.counts["invalid_date_or_score"] += 1
                    continue
                a, b = player(row["player 1"]), player(row["player 2"])
                key = json.dumps([league, start.isoformat(), *sorted((a,b))], ensure_ascii=False)
                identity = "betdone:" + hashlib.sha256(key.encode()).hexdigest()[:24]
                m = re.fullmatch(r"([0-3])\s*[:-]\s*([0-3])", row["match result (sets)"])
                if not m:
                    ledger.counts["invalid_date_or_score"] += 1
                    continue
                score = int(m[1]), int(m[2])
                oa, ob = price(row["player 1 closing odds"]), price(row["player 2 closing odds"])
            if not identity or not a or not b or a == b or sorted(score) not in ([0, 3], [1, 3], [2, 3]):
                ledger.counts["invalid_identity_or_score"] += 1
                continue
            if a > b:
                a, b, score, oa, ob = b, a, score[::-1], ob, oa
            match = Match(identity, date, a, b, *score, oa, ob)
            if identity in matches:
                if matches[identity] != match:
                    conflicts.add(identity)
                else:
                    ledger.counts["duplicate"] += 1
                continue
            matches[identity] = match
            if not is_normalized and (archive_end is None or date > archive_end):
                archive_end = date
    ledger.counts["conflicting_ids"] = len(conflicts)
    ordered = sorted((m for m in matches.values() if m.identity not in conflicts),
                     key=lambda m: (m.day, m.identity))
    ledger.counts["accepted"] = len(ordered)
    return ordered, ledger


def logistic(x: float) -> float:
    return 1 / (1 + math.exp(-max(-30, min(30, x))))


def elo(delta: float) -> float:
    return logistic(math.log(10) * delta / 400)


def best_of_five(s: float) -> float:
    return s**3 * (1 + 3 * (1 - s) + 6 * (1 - s)**2)


@dataclass
class Ratings:
    result: dict[str, float] = field(default_factory=dict)
    sets: dict[str, float] = field(default_factory=dict)
    last: dict[str, dt.date] = field(default_factory=dict)
    n: Counter = field(default_factory=Counter)

    def effective(self, values: dict[str, float], name: str, day: dt.date) -> float:
        last = self.last.get(name)
        return values.get(name, 0) * (0.5**(max(0, (day-last).days)/180) if last else 0)

    def predict(self, a: str, b: str, day: dt.date) -> tuple[float, float]:
        base = elo(self.result.get(a, 0) - self.result.get(b, 0))
        ps = elo(self.effective(self.sets, a, day) - self.effective(self.sets, b, day))
        return base, best_of_five(ps)

    def eligible(self, a: str, b: str, day: dt.date) -> bool:
        return all(self.n[p] >= MIN_HISTORY and day - self.last[p] <= MAX_IDLE for p in (a, b))

    def apply(self, day: dt.date, matches: list[Match]) -> None:
        d0: dict[str, float] = defaultdict(float)
        d1: dict[str, float] = defaultdict(float)
        for m in matches:
            p, _ = self.predict(m.a, m.b, day)
            ps = elo(self.effective(self.sets, m.a, day) - self.effective(self.sets, m.b, day))
            e0 = 18 * (m.y - p)
            # One match has equal total weight, even though it may have 3, 4 or 5 sets.
            e1 = 14 * (m.sets_a / (m.sets_a + m.sets_b) - ps)
            d0[m.a] += e0
            d0[m.b] -= e0
            d1[m.a] += e1
            d1[m.b] -= e1
            self.n.update((m.a, m.b))
        for p in d0:
            self.result[p] = self.result.get(p, 0) + d0[p]
            self.sets[p] = self.effective(self.sets, p, day) + d1[p]
            self.last[p] = day


def replay(matches: list[Match], begin: dt.date = DEFAULT_BEGIN):
    series = [(day, list(group)) for day, group in groupby(
        (m for m in matches if m.day >= begin), lambda m: m.day)]
    ratings = Ratings()
    settled = 0
    for day, rows in series:
        while settled < len(series) and series[settled][0] <= day-LAG:
            ratings.apply(*series[settled])
            settled += 1
        for m in rows:
            yield m, ratings.predict(m.a, m.b, day), ratings.eligible(m.a, m.b, day)


def loss(p: float, y: int) -> float:
    p = max(1e-10, min(1 - 1e-10, p))
    return -math.log(p if y else (1-p))


@dataclass
class Metrics:
    count: int = 0
    correct: float = 0
    brier: float = 0
    logloss: float = 0

    def add(self, p: float, y: int):
        self.count += 1
        self.correct += .5 if abs(p - .5) < 1e-12 else (int(p > .5) == y)
        self.brier += (p - y)**2
        self.logloss += loss(p, y)

    def summary(self) -> dict:
        return {"n": self.count,
                "accuracy": self.correct / self.count if self.count else None,
                "brier": self.brier / self.count if self.count else None,
                "logloss": self.logloss / self.count if self.count else None}


NAMES = ("elo", "set_elo", "blend", "closing_market")


def benchmark(matches: list[Match], source: Source, validation_year: int, test_year: int) -> dict:
    if validation_year >= test_year or validation_year < DEFAULT_BEGIN.year:
        raise ValueError("validation must precede the test and cannot predate the training epoch")
    scores = defaultdict(lambda: {name: Metrics() for name in NAMES})
    eligibility = Counter()
    weeks = defaultdict(lambda: [0., 0.])
    min_odd_scores = {key: Metrics() for key in NAMES}
    calibration = defaultdict(Metrics)
    probability_sums = Counter()
    choice = None
    for m, (e, s), eligible in replay(matches):
        year = m.day.year
        if year not in (validation_year, test_year):
            continue
        if year == test_year and choice is None:
            v = scores[validation_year]
            if not v["elo"].count:
                raise ValueError("no price-matched validation set")
            choice = min(NAMES[:3], key=lambda name: v[name].logloss)
        eligibility[f"{year}_settled"] += 1
        if not eligible:
            continue
        eligibility[f"{year}_model_ready"] += 1
        if m.odds_a is None or m.odds_b is None:
            continue
        eligibility[f"{year}_price_pair"] += 1
        q = m.odds_b / (m.odds_a + m.odds_b)
        pred = dict(zip(NAMES, (e, s, (e+s)/2, q), strict=True))
        for key, p in pred.items():
            scores[year][key].add(p, m.y)
        if year != test_year:
            continue
        assert choice is not None
        p = pred[choice]
        week = m.day - dt.timedelta(days=m.day.weekday())
        weeks[week][0] += loss(p, m.y) - loss(q, m.y)
        weeks[week][1] += 1
        if abs(p-.5) < 1e-12:
            continue
        winning_side = m.y if p > .5 else 1 - m.y
        prob = max(p, 1-p)
        band = min(9, int(prob * 10))
        calibration[band].add(prob, winning_side)
        probability_sums[band] += prob
        if (m.odds_a if p > .5 else m.odds_b) >= 1.50:
            for key, candidate in pred.items():
                min_odd_scores[key].add(candidate, m.y)
    if choice is None or not scores[test_year]["elo"].count:
        raise ValueError("no price-matched test data")
    blocks = list(weeks.values())
    rng = random.Random(42)
    boot = []
    for _ in range(1_000):
        sample = rng.choices(blocks, k=len(blocks))
        boot.append(sum(b[0] for b in sample)/sum(b[1] for b in sample))
    boot.sort()
    result = {k: {n: v.summary() for n, v in group.items()} for k, group in sorted(scores.items())}
    return {"model_version": MODEL_VERSION, "files": source.files, "import_counts": dict(source.counts),
            "coverage": dict(eligibility), "default_training_begin": DEFAULT_BEGIN.isoformat(),
            "validation_year": validation_year, "test_year": test_year,
            "model_selected_on_validation": choice, "same_match_metrics": result,
            "selected_side_odds_at_least_1_50_test": {k: v.summary() for k, v in min_odd_scores.items()},
            "logloss_delta_selected_minus_closing_95_percent_week_bootstrap":
                [boot[25], boot[974]] if len(blocks) >= 10 else None,
            "bootstrap_weeks": len(blocks),
            "test_calibration": {f"{i*10:02}-{(i+1)*10:02}%": {
                "n": v.count,
                "observed": v.correct/v.count,
                "mean_probability": probability_sums[i]/v.count,
                "brier": v.brier/v.count,
            } for i, v in sorted(calibration.items())}}


def forecasts(matches: list[Match], fixtures: Path, as_of: dt.datetime, choice: str, league: str,
              include_model_only: bool = False, *, shadow_rows=None) -> dict:
    if as_of.utcoffset() is None or choice not in NAMES[:3]:
        raise ValueError("as_of must be timezoned and model must be non-market")
    as_of = as_of.astimezone(UTC)
    ratings = Ratings()
    for day, rows in groupby((m for m in matches if DEFAULT_BEGIN <= m.day <= as_of.date() - LAG),
                             lambda m: m.day):
        ratings.apply(day, list(rows))
    skips = Counter()
    pending: dict[str, dict] = {}
    model_only: dict[str, dict] = {}
    claimed: set[str] = set()
    with fixtures.open(encoding="utf-8-sig", newline="") as stream:
        r = csv.DictReader(stream)
        required = {"event_id","competition","status","start_utc","player_a","player_b",
                    "odds_a","odds_b","observed_at_utc","source"}
        if not required <= set(r.fieldnames or []):
            raise ValueError(f"fixture CSV is missing {sorted(required - set(r.fieldnames or []))!r}")
        for row in r:
            if row["competition"] != league or row["status"] != "scheduled":
                skips["wrong_competition_or_status"] += 1
                continue
            identity = row["event_id"].strip()
            if not identity or not row["source"].strip():
                skips["missing_event_id_or_source"] += 1
                continue
            if identity in claimed:
                skips["duplicate_fixture_id"] += 1
                pending.pop(identity, None)
                model_only.pop(identity, None)
                continue
            claimed.add(identity)
            try:
                kickoff = parse_time(row["start_utc"])
                observed = parse_time(row["observed_at_utc"])
            except ValueError:
                skips["invalid_timestamp"] += 1
                continue
            if not observed <= as_of < kickoff:
                skips["started_or_observed_after_cutoff"] += 1
                continue
            if (as_of-observed > dt.timedelta(hours=6)
                    or kickoff-as_of > dt.timedelta(hours=24)):
                skips["stale_quote_or_outside_horizon"] += 1
                continue
            try:
                a,b = competitor_keys(row["player_a"],row["player_b"],
                                      row.get("player_a_id"),row.get("player_b_id"))
            except ValueError:
                skips["invalid_player_ids"] += 1
                continue
            if not a or not b or a == b or not ratings.eligible(a, b, kickoff.date()):
                skips["unknown_stale_or_underobserved_players"] += 1
                continue
            e, s = ratings.predict(a, b, kickoff.date())
            prob_a = dict(zip(NAMES[:3], (e, s, (e+s)/2), strict=True))[choice]
            if abs(prob_a - .5) < 1e-12:
                skips["model_tie"] += 1
                continue
            prob = max(prob_a, 1-prob_a)
            record = {
                "event_id": identity, "start_utc": kickoff.isoformat(),
                "player_a": row["player_a"], "player_b": row["player_b"],
                "selection": row["player_a"] if prob_a > .5 else row["player_b"],
                "probability": prob,
                "observed_at_utc": observed.isoformat(), "source": row["source"],
            }
            pa, pb = price(row["odds_a"]), price(row["odds_b"])
            if pa is None or pb is None:
                skips["missing_paired_odds"] += 1
                if include_model_only:
                    model_only[identity] = {**record, "classification": "forecast-without-verified-price"}
                continue
            odd = pa if prob_a > .5 else pb
            quote_meta = {key: row[key].strip() for key in
                          ("bookmaker", "quote_a_observed_at_utc", "quote_b_observed_at_utc",
                           "retrieved_at_utc", "provider_updated_at_utc", "betradar_id",
                           "market_id", "home_selection_id", "away_selection_id") if row.get(key)}
            for key in ("quote_a_observed_at_utc","quote_b_observed_at_utc",
                        "retrieved_at_utc","provider_updated_at_utc"):
                if key in quote_meta:
                    try:
                        t = parse_time(quote_meta[key])
                    except ValueError:
                        skips["invalid_quote_metadata"] += 1
                        break
                    if t > as_of or (key != "retrieved_at_utc" and t != observed) or (key == "retrieved_at_utc" and t < observed):
                        skips["invalid_quote_metadata"] += 1
                        break
                    quote_meta[key] = t.isoformat()
            else:
                if shadow_rows is not None:
                    from ttbt_shadow import shadow
                    from ttbt_coverage import recent_predict
                    recent = recent_predict(ratings,a,b,kickoff.date())
                    q = pb / (pa + pb)
                    estimate = shadow(q, prob_a, 1.2, .05)
                    home = estimate > .5
                    shadow_rows.append({**record, **quote_meta, "odds_a": pa, "odds_b": pb,
                        "selection": row["player_a"] if home else row["player_b"],
                        "odds": pa if home else pb, "probability": max(estimate, 1-estimate),
                        "match_elo":e if home else 1-e, "set_elo":s if home else 1-s,
                        "recent_sets":recent if home else 1-recent,
                        "market_probability": q if home else 1-q,
                        "blend_probability": prob_a if home else 1-prob_a})
                if odd < 1.50 or prob * odd <= 1:
                    skips["below_1_50_or_no_model_edge"] += 1
                    continue
                pending[identity] = {**record, **quote_meta, "odds": odd}
    candidates = sorted(pending.values(), key=lambda c: (-c["probability"], c["start_utc"], c["event_id"]))
    return {"model_version": MODEL_VERSION, "model": choice, "as_of_utc": as_of.isoformat(),
            "classification": "experimental-analysis", "league": league,
            "history_latest_eligible_day": max(ratings.last.values()).isoformat() if ratings.last else None, "matched_candidates": len(candidates),
            "top": candidates[:5], "forecasts_without_verified_prices": list(model_only.values()),
            "skipped": dict(skips)}


def write_json(path: Path, payload: dict):
    # Exclusive creation makes reruns safe for as-issued outputs.
    with path.open("x", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2, allow_nan=False)
        file.write("\n")
