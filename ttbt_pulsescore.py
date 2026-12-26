"""Offline TTBT importer for PulseScore Fortuna SK receipts. No provider requests."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath

from ttbt import parse_time, player, write_json

BOOK = "Fortuna SK"
SOURCE = "https://www.ifortuna.sk"
LEAGUES = {
    "czech": ("Czech Liga Pro", "Czech Liga Pro - muži"),
    "elite": ("TT Elite Series","TT Elite Series"),
    "setka": ("Setka Cup","Setka Cup - muži"),
}
MAX_BYTES = 16_000_000
HOURS_6 = dt.timedelta(hours=6)
RESULT_FIELDS = [
    "event_id","start_utc","player_a","player_b","sets_a","sets_b","competition","status",
    "retrieved_at_utc","source","final_at_utc","provider_updated_at_utc","betradar_id",
    "set_points_a","set_points_b",
]
FIXTURE_FIELDS = [
    "event_id","competition","status","start_utc","player_a","player_b","odds_a","odds_b",
    "observed_at_utc","source","bookmaker","retrieved_at_utc","provider_updated_at_utc",
    "betradar_id","market_id","home_selection_id","away_selection_id",
]


def bounded(stream):
    data = stream.read(MAX_BYTES+1)
    if len(data) > MAX_BYTES:
        raise ValueError("receipt exceeds maximum decoded byte length")
    return data


def decode_member(name, raw):
    if name.endswith(".gz"):
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = bounded(stream)
    return json.loads(raw)


def receipts(paths):
    for path in paths:
        if path.suffix.casefold() == ".zip":
            with zipfile.ZipFile(path) as source:
                names = [entry for entry in source.infolist()
                         if not entry.is_dir() and entry.filename.endswith((".json",".json.gz"))]
                if len(names) > 400:
                    raise ValueError("archive exceeds maximum receipt count")
                for entry in names:
                    if PurePosixPath(entry.filename).name in ("summary.json","summary.json.gz"):
                        continue
                    with source.open(entry) as stream:
                        raw = bounded(stream)
                    yield f"{path.name}/{entry.filename}",raw
        else:
            if not path.name.endswith((".json",".json.gz")):
                raise ValueError("inputs must be .zip, .json or .json.gz")
            with path.open("rb") as stream:
                raw = bounded(stream)
            yield path.name,raw


def time_or_none(value):
    try:
        return parse_time(value)
    except (ValueError,TypeError):
        return None


def ufo(value, kind):
    return isinstance(value,str) and bool(re.fullmatch(rf"ufo:{kind}:[a-z0-9-]+",value))


def number(value):
    if isinstance(value,str) and re.fullmatch(r"[0-9]+",value):
        return int(value)
    if type(value) is int and value >= 0:
        return value
    return None


def match_score(row, start, updated, retrieved):
    settle, totals, details = (row.get(k) for k in ("settlement","score","periodScores"))
    if not all(isinstance(d,dict) for d in (settle,totals,details)):
        return None
    final = time_or_none(settle.get("finalAt"))
    if (settle.get("source") not in {"fortuna_sk","fortuna_sk_results"} or settle.get("state") != "final"
            or settle.get("final") is not True or settle.get("inPlay") is not False
            or final is None or not start < final <= updated <= retrieved):
        return None
    a,b = [number(totals.get(key)) for key in ("home","away")]
    if a is None or b is None or sorted((a,b)) not in ([0,3],[1,3],[2,3]):
        return None
    ap,bp = details.get("home"),details.get("away")
    if not isinstance(ap,list) or not isinstance(bp,list) or len(ap) != len(bp) or len(ap) != a+b:
        return None
    actual = [0,0]
    for x,y in zip(ap,bp):
        if type(x) is not int or type(y) is not int or min(x,y) < 0 or 3 in actual:
            return None
        hi,lo = max(x,y),min(x,y)
        if not (hi == 11 and lo <= 9 or hi > 11 and hi-lo == 2):
            return None
        actual[int(y>x)] += 1
    if tuple(actual) != (a,b):
        return None
    return a,b,ap,bp,final


def odd(value):
    if type(value) not in (str,int,float):
        return None
    try:
        p = Decimal(str(value))
        return str(p) if p.is_finite() and 1 < p < 10_000 else None
    except InvalidOperation:
        return None


def moneyline(row, names):
    markets = row.get("markets")
    if not isinstance(markets,list):
        return None
    live = [m for m in markets if isinstance(m,dict) and
            m.get("canonicalMarket")=="MATCH_RESULT" and m.get("period")=="FULL_TIME"
            and m.get("isActive") is True and m.get("suspended") is False
            and m.get("line") is None]
    if len(live) != 1:
        return None
    m = live[0]
    if not ufo(m.get("marketId"),"mkt") or not isinstance(m.get("selections"),list) or len(m["selections"])!=2:
        return None
    mapped = {}
    for q in m["selections"]:
        if not isinstance(q,dict):
            return None
        side = q.get("canonicalOutcome")
        if (side not in ("HOME","AWAY") or side in mapped or q.get("isActive") is not True
                or q.get("suspended") is not False or not ufo(q.get("selectionId"),"opt")
                or not isinstance(q.get("rawName"),str)
                or player(q["rawName"]) != player(names[int(side=="AWAY")])):
            return None
        p = odd(q.get("odds"))
        if p is None:
            return None
        mapped[side]=(p,q["selectionId"])
    hp,hid = mapped["HOME"]
    ap,aid = mapped["AWAY"]
    if hid==aid:
        return None
    return hp,ap,m["marketId"],hid,aid


def normalize(paths, league, as_of):
    name,vendor = LEAGUES[league]
    counts = Counter()
    evidence = []
    matches,fixtures = {},{}
    events_by_betradar = {}
    poisoned = set()
    for filename,raw in receipts(paths):
        wrapped = decode_member(filename,raw)
        if not isinstance(wrapped,dict):
            raise ValueError(f"{filename}: receipt must be an object")
        received = time_or_none(wrapped.get("observed_utc"))
        body = wrapped.get("body")
        if received is None or not isinstance(body,dict) or body.get("error"):
            raise ValueError(f"{filename}: invalid receipt metadata")
        if received > as_of:
            counts["receipt_after_cutoff"] += 1
            continue
        envelope = [key for key in ("events","results") if key in body]
        # An authorized event-details artifact can travel in the same ZIP; it is not a
        # paginated snapshot, so do not import it, or a status/catalog envelope, here.
        if not envelope and set(body)=={"data"}:
            counts["event_detail_receipt_ignored"] += 1
            continue
        if len(envelope) != 1:
            raise ValueError(f"{filename}: expected results or events envelope")
        field = envelope[0]
        rows = body[field]
        page,limit = number(body.get("page")),number(body.get("limit"))
        has_more = body.get("hasNextPage")
        league_board = field=="events" and set(body)=={"total","events"}
        if league_board:
            valid = (isinstance(rows,list) and len(rows)<=500 and number(body["total"])==len(rows))
        else:
            valid = (isinstance(rows,list) and page and limit and len(rows)<=limit
                     and limit<=(30 if field=="events" else 100)
                     and type(has_more) is bool)
        if not valid:
            raise ValueError(f"{filename}: invalid pagination shape")
        evidence.append({"file":filename,"sha256":hashlib.sha256(raw).hexdigest(),
                         "retrieved_at_utc":received.isoformat(),"kind":field,"rows":len(rows),
                         "page":page,"limit":limit,"has_more":has_more,"shape":"league-board" if league_board else "paged"})
        for row in rows:
            counts["cards_seen"] += 1
            if (not isinstance(row,dict) or row.get("sport")!="table_tennis" or row.get("league")!=vendor):
                counts["other_league_or_sport"] += 1
                continue
            event,br,ha,aw = [row.get(k) for k in ("eventId","betradarId","home","away")]
            if (not ufo(event,"mtch") or not number(br) or not all(isinstance(v,str) and player(v) for v in (ha,aw))
                    or player(ha)==player(aw)):
                counts["missing_or_invalid_match_identity"] += 1
                continue
            slug = row.get("slug")
            if not isinstance(slug,str) or not re.fullmatch(r"/stavkovanie/stolny-tenis/[a-zA-Z0-9/_-]+",slug):
                counts["invalid_fortuna_source"] += 1
                continue
            start,updated = [time_or_none(row.get(k)) for k in ("startTime","updatedAt")]
            if start is None or updated is None or updated>received:
                counts["invalid_source_times"] += 1
                continue
            eid = "pulse-fortuna-sk:"+event
            br = str(number(br))
            sig = (br,start,player(ha),player(aw))
            old_id = events_by_betradar.get(br)
            if old_id is not None and old_id!=eid:
                poisoned.update((old_id,eid))
            events_by_betradar[br] = eid
            source = SOURCE+slug
            if field=="results":
                score = match_score(row,start,updated,received)
                if score is None:
                    counts["invalid_final_score_or_settlement"] += 1
                    continue
                a,b,ap,bp,final = score
                values = [eid,start.isoformat(),ha,aw,a,b,name,"final",received.isoformat(),source,
                          final.isoformat(),updated.isoformat(),br,";".join(map(str,ap)),";".join(map(str,bp))]
                former = matches.get(eid)
                if former and (sig,a,b,ap,bp)!=former[0]:
                    poisoned.add(eid)
                elif not former or received>former[1]:
                    matches[eid] = ((sig,a,b,ap,bp),received,values)
            else:
                if row.get("live") is not False or not received<=as_of<start or start-as_of>dt.timedelta(days=1):
                    counts["live_started_or_outside_24h"] += 1
                    counts["live_or_unconfirmed_status" if row.get("live") is not False else
                           "already_started" if start<=as_of else "outside_horizon"] += 1
                    continue
                q = moneyline(row,(ha,aw)) if as_of-updated<=HOURS_6 else None
                if q is None:
                    counts["inactive_stale_or_unpaired_moneyline"] += 1
                    vals = ["","",received.isoformat()]
                    source_tail = ["","",""]
                else:
                    hp,ap,market,hid,aid = q
                    vals = [hp,ap,updated.isoformat()]
                    source_tail = [market,hid,aid]
                values = [eid,name,"scheduled",start.isoformat(),ha,aw,*vals,source,BOOK,
                          received.isoformat(),updated.isoformat(),br,*source_tail]
                former = fixtures.get(eid)
                if former and (sig!=former[0] or received==former[1] and values!=former[2]):
                    poisoned.add(eid)
                elif not former or received>former[1]:
                    fixtures[eid] = (sig,received,values)
    poisoned.update(matches.keys()&fixtures.keys())
    done = sorted((r[2] for k,r in matches.items() if k not in poisoned),key=lambda r:(r[1],r[0]))
    future = sorted((r[2] for k,r in fixtures.items() if k not in poisoned),key=lambda r:(r[3],r[0]))
    counts.update({"quarantined_conflicting_ids":len(poisoned),"normalized_results":len(done),
                   "normalized_fixtures":len(future),"normalized_paired_prices":sum(bool(r[6]) for r in future)})
    return done,future,{"league":name,"bookmaker":BOOK,"as_of":as_of.isoformat(),
                       "counts":dict(counts),"inputs":evidence}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--league",choices=LEAGUES,required=True)
    cli.add_argument("--input",type=Path,action="append",required=True)
    cli.add_argument("--as-of",type=parse_time,required=True)
    for k in ("results","fixtures","audit"):
        cli.add_argument("--"+k,type=Path,required=True)
    args = cli.parse_args()
    outputs = [args.results,args.fixtures,args.audit]
    if len({p.resolve() for p in outputs}) != 3 or any(p.exists() for p in outputs):
        cli.error("choose three distinct, new output paths")
    try:
        done,future,audit = normalize(args.input,args.league,args.as_of)
        for dest, headers, rows in ((args.results,RESULT_FIELDS,done),(args.fixtures,FIXTURE_FIELDS,future)):
            with dest.open("x",encoding="utf-8",newline="") as stream:
                out = csv.writer(stream)
                out.writerow(headers)
                out.writerows(rows)
        write_json(args.audit,audit)
        print(json.dumps(audit["counts"],sort_keys=True))
    except (OSError,ValueError,zipfile.BadZipFile) as e:
        cli.exit(2, f"PulseScore Fortuna SK offline adapter: {e}\n")


if __name__ == "__main__":
    main()
