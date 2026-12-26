"""Normalize saved official TT Elite tournament pages. This script makes no HTTP requests."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import html as markup
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from ttbt import UTC, parse_time, write_json

LEAGUE = "TT Elite Series"
WARSAW = ZoneInfo("Europe/Warsaw")
SOURCE = "https://www.tt-series.com/tournaments/?ttes_tournament="
RESULT_FIELDS = ["event_id","start_utc","player_a","player_b","sets_a","sets_b",
                 "competition","status","player_a_id","player_b_id","retrieved_at_utc","source"]
FIXTURE_FIELDS = ["event_id","competition","status","start_utc","player_a","player_b",
                  "odds_a","odds_b","observed_at_utc","source","player_a_id","player_b_id"]


def plain(raw: str) -> str:
    return " ".join(markup.unescape(re.sub(r"<[^>]*>", "", raw)).split())


def display_name(raw: str) -> str:
    value = plain(raw)
    if "," in value:
        surname, personal = value.split(",",1)
        return f"{personal.strip()} {surname.strip()}"
    return value


def list_tournaments(raw: str) -> dict[str, dt.datetime]:
    tournaments = {}
    for article in re.findall(r'<article\b[^>]*\bclass="event"[^>]*>(.*?)</article>',raw,re.S):
        identifiers = set(re.findall(r"[?&]ttes_tournament=(\d+)",markup.unescape(article)))
        match = re.search(r'class="date"[^>]*>\s*(\d{4}-\d\d-\d\d)\s*·\s*(\d\d:\d\d)',article)
        if len(identifiers) == 1 and match:
            start = dt.datetime.fromisoformat(f"{match[1]}T{match[2]}")
            identifier = next(iter(identifiers))
            if identifier in tournaments and tournaments[identifier] != start:
                raise ValueError(f"tournament {identifier} has conflicting times in list")
            tournaments[identifier] = start
    return tournaments


def local_to_utc(when: dt.datetime) -> dt.datetime:
    # DST fallback can have two valid offsets; spring-forward can have none.
    # Do not silently choose an offset when neither or both are plausible.
    candidates = set()
    for fold in (0, 1):
        p = when.replace(tzinfo=WARSAW, fold=fold).astimezone(UTC)
        if p.astimezone(WARSAW).replace(tzinfo=None) == when:
            candidates.add(p)
    if len(candidates) != 1:
        raise ValueError("ambiguous or nonexistent Warsaw local time")
    return candidates.pop()


def verified_score(score: str, details: str | None) -> tuple[int,int] | None:
    m = re.fullmatch(r"([0-3])\s*[:–-]\s*([0-3])", score)
    if m is None or details is None:
        return None
    claimed = int(m[1]), int(m[2])
    if sorted(claimed) not in ([0,3],[1,3],[2,3]):
        return None
    games = [g.strip() for g in plain(details).split(",")]
    actual = [0,0]
    for g in games:
        pair = re.fullmatch(r"(\d+)\s*:\s*(\d+)",g)
        if not pair or 3 in actual:
            return None
        a,b = int(pair[1]),int(pair[2])
        hi, lo = max(a,b), min(a,b)
        if not (hi == 11 and lo <= 9 or hi > 11 and hi-lo == 2):
            return None
        actual[int(b>a)] += 1
    return claimed if tuple(actual) == claimed else None


@dataclass(frozen=True)
class Card:
    id: str
    time: dt.datetime
    name_a: str
    name_b: str
    player_a_id: str
    player_b_id: str
    score: tuple[int,int] | None
    source: str
    observed: dt.datetime
    points: tuple[int,...] = ()
    margins: tuple[int,...] = ()

    def result(self) -> list:
        assert self.score is not None
        return [self.id,self.time.isoformat(),self.name_a,self.name_b,*self.score,LEAGUE,"final",
                self.player_a_id,self.player_b_id,self.observed.isoformat(),self.source]

    def fixture(self) -> list:
        assert self.score is None
        return [self.id,LEAGUE,"scheduled",self.time.isoformat(),self.name_a,self.name_b,
                "","",self.observed.isoformat(),self.source,self.player_a_id,self.player_b_id]


def parse_tournament(raw: str, identifier: str, start: dt.datetime, observed: dt.datetime,
                     counts: Counter) -> list[Card]:
    tables = [t for t in re.findall(r"<table\b[^>]*>.*?</table>",raw,re.S)
              if "Zawodnik 1" in t and "Zawodnik 2" in t and "Wynik" in t]
    if len(tables) != 1:
        counts["tournaments_without_unique_match_table"] += 1
        return []
    date = start.date()
    previous = start.time()
    rolled = False
    seen: set[int] = set()
    cards = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>",tables[0],re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>",row,re.S)
        if not cells:
            continue
        if len(cells) != 5:
            counts["malformed_match_rows"] += 1
            continue
        ordinal, hour = map(plain,cells[:2])
        if not re.fullmatch(r"[1-9][0-9]*",ordinal) or not re.fullmatch(r"\d\d:\d\d",hour):
            counts["malformed_match_rows"] += 1
            continue
        number = int(ordinal)
        if number in seen:
            counts["tournaments_with_duplicate_row_id"] += 1
            return []
        seen.add(number)
        try:
            local = dt.time.fromisoformat(hour)
        except ValueError:
            counts["malformed_match_rows"] += 1
            continue
        if local < previous and previous.hour >= 20 and local.hour < 7 and not rolled:
            date += dt.timedelta(days=1)
            rolled = True
        elif local < previous:
            counts["backwards_row_time"] += 1
            # A rescheduled row may be out of order. Never let it advance date or create a forecast.
            continue
        previous = local
        try:
            kickoff = local_to_utc(dt.datetime.combine(date,local))
        except ValueError:
            counts["ambiguous_dst_rows"] += 1
            continue
        a,b = [display_name(cells[k]) for k in (2,4)]
        ids = [re.search(r"[?&]ttes_player=(\d+)",markup.unescape(cells[k])) for k in (2,4)]
        if not all(ids) or not a or not b or ids[0][1] == ids[1][1]:
            counts["missing_or_conflicting_player_ids"] += 1
            continue
        identity = f"official-elite:{identifier}:{number}"
        score = plain(re.split(r"<div\b",cells[3],maxsplit=1,flags=re.I)[0])
        detail = re.search(r'<div\b[^>]*class="ttes-muted"[^>]*>(.*?)</div>',cells[3],re.S)
        sets = verified_score(score, detail[1] if detail else None)
        if sets is None and (score not in ("–","-","—","") or detail):
            counts["unclassified_or_inconsistent_score"] += 1
            continue
        if sets is not None and observed <= kickoff:
            counts["final_at_or_before_kickoff"] += 1
            continue
        cards.append(Card(identity,kickoff,a,b,f"official-elite:{ids[0][1]}",
                          f"official-elite:{ids[1][1]}",sets,SOURCE+identifier,observed,
                          tuple(sum(map(int,g.split(":"))) for g in plain(detail[1]).split(",")) if sets else (),
                          tuple(int(g.split(":")[0])-int(g.split(":")[1])
                                for g in plain(detail[1]).split(",")) if sets else ()))
    return cards


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--html-dir",type=Path,required=True)
    cli.add_argument("--as-of",type=parse_time,required=True,help="research cutoff; UTC offset required")
    cli.add_argument("--results",type=Path,required=True)
    cli.add_argument("--fixtures",type=Path,required=True)
    cli.add_argument("--audit",type=Path,required=True)
    o = cli.parse_args()
    outputs = [o.results,o.fixtures,o.audit]
    if len({p.resolve() for p in outputs}) != 3 or any(p.exists() for p in outputs):
        cli.error("choose three distinct, new output paths")
    counts = Counter()
    evidence = []
    tournaments = {}
    conflicts = set()
    for p in sorted(o.html_dir.glob("day-*.html")):
        raw = p.read_bytes()
        observed = dt.datetime.fromtimestamp(p.stat().st_mtime, UTC)
        if observed > o.as_of:
            counts["list_pages_after_cutoff"] += 1
            continue
        evidence.append((p.name,hashlib.sha256(raw).hexdigest(),observed.isoformat()))
        for identifier,start in list_tournaments(raw.decode("utf-8-sig")).items():
            if identifier in tournaments and tournaments[identifier] != start:
                conflicts.add(identifier)
            tournaments[identifier] = start
    counts["list_tournaments"] = len(tournaments)
    counts["conflicting_list_tournaments"] = len(conflicts)
    if not tournaments:
        cli.error("no tournament metadata found before cutoff in day-*.html")
    cards = []
    for identifier,start in sorted(tournaments.items()):
        if identifier in conflicts:
            continue
        p = o.html_dir / f"event-{identifier}.html"
        if not p.is_file():
            counts["event_pages_missing"] += 1
            continue
        observed = dt.datetime.fromtimestamp(p.stat().st_mtime, UTC)
        if observed > o.as_of:
            counts["event_pages_after_cutoff"] += 1
            continue
        raw = p.read_bytes()
        evidence.append((p.name,hashlib.sha256(raw).hexdigest(),observed.isoformat()))
        cards.extend(parse_tournament(raw.decode("utf-8-sig"),identifier,start,observed,counts))
    cards.sort(key=lambda c:(c.time,c.id))
    done = [c.result() for c in cards if c.score is not None]
    fixtures = [c.fixture() for c in cards if c.score is None and o.as_of < c.time <= o.as_of+dt.timedelta(days=1)]
    for dest, headers, rows in ((o.results,RESULT_FIELDS,done),(o.fixtures,FIXTURE_FIELDS,fixtures)):
        with dest.open("x",encoding="utf-8",newline="") as stream:
            out = csv.writer(stream)
            out.writerow(headers)
            out.writerows(rows)
    write_json(o.audit,{"league": LEAGUE,"as_of":o.as_of.isoformat(), "counts":{
        **dict(counts), "results":len(done),"upcoming_24h":len(fixtures),"paired_prices":0},
        "inputs":[{"file": p,"sha256": sha,"mtime_assumed_retrieved_at_utc": observed}
                  for p,sha,observed in evidence]})
    print(f"{len(done)} verified results; {len(fixtures)} scheduled fixtures; no quotes")


if __name__ == "__main__":
    main()
