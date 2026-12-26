"""Convert privately saved SportsAPI365 batch pages; make no network calls."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ttbt import UTC, parse_time, write_json

HOST = "https://table-tennis-api-live-scores-stats-odds-predictions.p.rapidapi.com"
EVENT_BASE = HOST + "/msdata/v1/table_tennis/event/"
LEAGUES = {"elite": ("TT Elite Series", 57948020), "setka": ("Setka Cup", 58976651)}
PROVIDER = "sportsapi365-rapid"
QUOTEMAX = dt.timedelta(hours=6)
RESULT_FIELDS = ["event_id","start_utc","player_a","player_b","sets_a","sets_b",
                 "competition","status","player_a_id","player_b_id","retrieved_at_utc","source"]
FIXTURE_FIELDS = ["event_id","competition","status","start_utc","player_a","player_b",
                 "odds_a","odds_b","observed_at_utc","source","player_a_id","player_b_id",
                 "bookmaker","quote_a_observed_at_utc","quote_b_observed_at_utc","retrieved_at_utc"]


def positive_id(x):
    return type(x) is int and x > 0


def valid_player(value) -> bool:
    return (isinstance(value,dict) and positive_id(value.get("id")) and
            isinstance(value.get("name"),str) and bool(value["name"].strip()))


def decimal_odd(x):
    if type(x) not in (str,int,float):
        return None
    try:
        p = Decimal(str(x))
        return str(p) if p.is_finite() and p > 1 and p < 10_000 else None
    except InvalidOperation:
        return None


def paired_quote(odds, home_id, away_id, observed, as_of, start):
    """Snapshot exchange uses the bulk same-book, same-observation moneyline."""
    if (not isinstance(odds,dict) or odds.get("marketName") != "Full time"
            or odds.get("marketPeriod") != "Match"):
        return None
    bookmaker = odds.get("bookmakerName")
    choices = odds.get("choices")
    if (not isinstance(bookmaker,str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,80}",bookmaker)
            or not isinstance(choices,list) or len(choices) != 2):
        return None
    sides = {}
    for c in choices:
        if not isinstance(c,dict):
            return None
        name = c.get("name")
        who = c.get("participantId")
        if (name not in ("1","2") or name in sides or not positive_id(who)
                or who != (home_id if name == "1" else away_id) or c.get("quoteState") != "current"):
            return None
        p = decimal_odd(c.get("decimalValue"))
        try:
            t = parse_time(c["observedAt"])
        except (KeyError,ValueError,TypeError):
            return None
        if p is None or not t <= observed <= as_of < start or as_of-t > QUOTEMAX:
            return None
        sides[name] = (p,t)
    a,at = sides["1"]
    b,bt = sides["2"]
    if at != bt:
        return None
    return a,b,at,bt,bookmaker


def final_score(card):
    a,b = card.get("homeScore"),card.get("awayScore")
    if not isinstance(a,dict) or not isinstance(b,dict):
        return None
    sa,sb = a.get("current"),b.get("current")
    if (type(sa) is not int or type(sb) is not int or sorted((sa,sb)) not in ([0,3],[1,3],[2,3])):
        return None
    # Current is the explicit provider set tally. If point-level set detail is present,
    # verify it; do not silently treat an incomplete/conflicting breakdown as confirmed.
    periods = [f"period{i}" for i in range(1,8)]
    if not any(k in a or k in b for k in periods):
        return sa,sb
    actual = [0,0]
    for i,k in enumerate(periods):
        if i >= sa+sb:
            if k in a or k in b:
                return None
            continue
        x,y = a.get(k),b.get(k)
        if type(x) is not int or type(y) is not int or min(x,y) < 0 or 3 in actual:
            return None
        hi,lo = max(x,y),min(x,y)
        if not (hi == 11 and lo <= 9 or hi > 11 and hi-lo == 2):
            return None
        actual[int(y>x)] += 1
    return (sa,sb) if tuple(actual) == (sa,sb) else None


def normalize(paths, league, as_of, player_map=None):
    name,tid = LEAGUES[league]
    player_map = player_map or {}
    counts = Counter()
    pages = []
    matches = {}
    fixtures = {}
    quarantined = set()
    for path in paths:
        raw = path.read_bytes()
        wrapper = json.loads(raw)
        if not isinstance(wrapper,dict):
            raise ValueError(f"{path.name}: expected saved object")
        observed = parse_time(wrapper.get("observed_utc") or "")
        body = wrapper.get("body")
        if observed > as_of:
            counts["snapshots_after_cutoff"] += 1
            continue
        if not isinstance(body,dict):
            raise ValueError(f"{path.name}: unexpected response envelope")
        team_history = "events" in body
        entries = body.get("events") if team_history else body.get("items")
        if (body.get("error") or not isinstance(entries,list) or type(body.get("hasMore")) is not bool
                or not positive_id(body.get("page")) or not positive_id(body.get("limit"))
                or body["limit"] > 100 or len(entries) > body["limit"]
                or (team_history and "items" in body)):
            raise ValueError(f"{path.name}: unexpected response envelope")
        pages.append({"file":path.name,"sha256":hashlib.sha256(raw).hexdigest(),
                      "retrieved_at_utc":observed.isoformat(),"page":body["page"],
                      "limit":body["limit"],"has_more":body["hasMore"],
                      "endpoint_shape":"team-history" if team_history else "batch"})
        for row in entries:
            counts["cards_seen"] += 1
            if not isinstance(row,dict):
                counts["wrong_league_or_invalid_event_id"] += 1
                continue
            if team_history:
                tournament, detail = row.get("tournament"), row.get("status")
                unique = tournament.get("uniqueTournament") if isinstance(tournament,dict) else None
                if (not isinstance(unique,dict) or not isinstance(detail,dict)
                        or detail.get("type") != "finished" or row.get("statusType") != "finished"):
                    counts["team_event_not_verified_final"] += 1
                    continue
                row = {**row, "competitionName":unique.get("name"),"tournamentId":unique.get("id"),
                       "status":"finished"}
            if (row.get("competitionName") != name
                    or row.get("tournamentId") != tid or not positive_id(row.get("id"))):
                counts["wrong_league_or_invalid_event_id"] += 1
                continue
            eid = row["id"]
            start_ts,ha,aw = row.get("startTimestamp"),row.get("homeTeam"),row.get("awayTeam")
            if not positive_id(start_ts) or not valid_player(ha) or not valid_player(aw) or ha["id"] == aw["id"]:
                counts["incomplete_event"] += 1
                continue
            try:
                start = dt.datetime.fromtimestamp(start_ts,UTC)
            except (ValueError, OverflowError, OSError):
                counts["incomplete_event"] += 1
                continue
            ids = [f"{PROVIDER}:{p['id']}" for p in (ha,aw)]
            mapped = [player_map.get(p,p) for p in ids]
            if mapped[0] == mapped[1]:
                counts["conflicting_player_map"] += 1
                continue
            ident = f"{PROVIDER}:{eid}"
            when = start.isoformat()
            url = EVENT_BASE + str(eid)
            labels = [ha["name"].strip(),aw["name"].strip()]
            status = row.get("status")
            if status == "finished":
                score = final_score(row)
                if start >= observed or score is None:
                    counts["invalid_final_or_finish_time"] += 1
                    continue
                new = [ident,when,*labels,*score,name,"final",*mapped,observed.isoformat(),url]
                old = matches.get(eid)
                if old and (new[1],new[4:6],new[8:10]) != (old[1],old[4:6],old[8:10]):
                    quarantined.add(eid)
                elif not old or new[10] > old[10]:
                    matches[eid] = new
            elif status == "notstarted":
                if not as_of < start <= as_of+dt.timedelta(days=1):
                    counts["fixture_started_or_outside_24h"] += 1
                    continue
                if row.get("homeScore") or row.get("awayScore"):
                    counts["scheduled_with_score_rejected"] += 1
                    continue
                q = paired_quote(row.get("odds"),ha["id"],aw["id"],observed,as_of,start)
                if q is None:
                    counts["no_valid_paired_prices"] += 1
                    priced = ["","",observed.isoformat()]
                    source = [url,*mapped,"","","",observed.isoformat()]
                else:
                    oa,ob,qa,qb,book = q
                    priced = [oa,ob,qa.isoformat()]
                    source = [url,*mapped,book,qa.isoformat(),qb.isoformat(),observed.isoformat()]
                new = [ident,name,"scheduled",when,*labels,*priced,*source]
                old = fixtures.get(eid)
                if old and (new[3],new[10:12]) != (old[3],old[10:12]):
                    quarantined.add(eid)
                elif old and new[15] == old[15] and new[6:9] != old[6:9]:
                    quarantined.add(eid)
                elif not old or new[15] >= old[15]:
                    fixtures[eid] = new
            else:
                counts["non_final_or_non_pregame_status"] += 1
    quarantined.update(matches.keys() & fixtures.keys())
    done = sorted((m for eid,m in matches.items() if eid not in quarantined),key=lambda m:(m[1],m[0]))
    future = sorted((m for eid,m in fixtures.items() if eid not in quarantined),key=lambda m:(m[3],m[0]))
    counts["quarantined_conflicting_ids"] = len(quarantined)
    counts["normalized_results"] = len(done)
    counts["normalized_fixtures"] = len(future)
    counts["normalized_with_paired_prices"] = sum(bool(m[6]) for m in future)
    return done,future,{"league":name,"tournament_id":tid,"as_of":as_of.isoformat(),
                       "counts":dict(counts),"inputs":pages}


def mapped_players(path):
    if path is None:
        return {}
    with path.open(newline="",encoding="utf-8-sig") as src:
        reader = csv.DictReader(src)
        if set(reader.fieldnames or []) != {"provider_player_id","canonical_player_id"}:
            raise ValueError("bad player-map header")
        out = {}
        used = set()
        for row in reader:
            p,c = row["provider_player_id"],row["canonical_player_id"]
            if (not re.fullmatch(r"sportsapi365-rapid:[1-9][0-9]*",p)
                    or not re.fullmatch(r"[a-z0-9._-]+:[A-Za-z0-9._:-]+",c)
                    or c.startswith(PROVIDER+":") or p in out or c in used):
                raise ValueError("invalid or ambiguous cross-source player map")
            out[p] = c
            used.add(c)
    return out


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--league",choices=LEAGUES,required=True)
    cli.add_argument("--artifact",type=Path,action="append",required=True)
    cli.add_argument("--as-of",type=parse_time,required=True)
    cli.add_argument("--player-map",type=Path)
    for k in ("results","fixtures","audit"):
        cli.add_argument("--"+k,type=Path,required=True)
    o = cli.parse_args()
    outputs = [o.results,o.fixtures,o.audit]
    if len({p.resolve() for p in outputs}) != 3 or any(p.exists() for p in outputs):
        cli.error("choose three distinct, new output paths")
    try:
        done,future,audit = normalize(o.artifact,o.league,o.as_of,mapped_players(o.player_map))
        if o.player_map:
            audit["player_map_sha256"] = hashlib.sha256(o.player_map.read_bytes()).hexdigest()
        for dest, headers, rows in ((o.results,RESULT_FIELDS,done),(o.fixtures,FIXTURE_FIELDS,future)):
            with dest.open("x",encoding="utf-8",newline="") as stream:
                out = csv.writer(stream)
                out.writerow(headers)
                out.writerows(rows)
        write_json(o.audit,audit)
        print(json.dumps(audit["counts"],sort_keys=True))
    except (OSError,ValueError,TypeError) as e:
        cli.exit(2, f"sportsapi365 offline adapter: {e}\n")


if __name__ == "__main__":
    main()
