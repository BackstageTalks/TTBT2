"""Official TT Elite history and strict fixture-to-player joins."""
import datetime as dt
import json
import os
import time
from http.client import IncompleteRead
from urllib.error import HTTPError
from collections import Counter, defaultdict
from pathlib import Path
from urllib.request import urlopen

from ttbt import UTC, plain, player, parse_time, LAG
from ttbt_official_elite import SOURCE, WARSAW, list_tournaments, parse_tournament


QUARANTINE_FILE = "official-quarantine.json"
QUARANTINE_REASONS = {"LISTING_CONFLICT", "MARGINS_CONFLICT", "POINTS_CONFLICT", "FINAL_CONFLICT"}


def load_quarantine(root):
    path = root/QUARANTINE_FILE
    if not path.exists():
        return {}
    value = json.loads(path.read_bytes())
    if (not isinstance(value,dict) or value.get("schema") != 1
            or not isinstance(value.get("tournaments"),dict)):
        raise ValueError("invalid official quarantine")
    blocked = value["tournaments"]
    if not all(isinstance(k,str) and k.isdigit() and isinstance(v,str) and v in QUARANTINE_REASONS
               for k,v in blocked.items()):
        raise ValueError("invalid official quarantine")
    return blocked


def ingest(root, paths, *, require_fresh_since=None, quarantine=None, fresh_if_quarantined_since=None):
    """Strict importer; only the full daily entrypoint can isolate named source conflicts.

    A quarantined tournament contributes no current observations, no scores and
    no point/margin updates. Existing rows are preserved byte-for-value. Hourly
    and settlement callers retain strict errors (quarantine defaults to None).
    """
    dest = root/"official.json"
    old = json.loads(dest.read_bytes()) if dest.exists() else {}
    cards, dates = {}, {}
    margin_file=root/"margins.json"
    margins=json.loads(margin_file.read_bytes()) if margin_file.exists() else {}
    point_file = root/"points.json"
    points = json.loads(point_file.read_bytes()) if point_file.exists() else {}
    stats = Counter()
    excluded = {}
    verified = set()
    blocked = load_quarantine(root) if quarantine is not None else None
    old_finals = defaultdict(set)
    if blocked:
        # A later page that merely omits the prior conflicting final is not
        # evidence that the conflict was repaired. Require all recorded final
        # identities of held tournaments to reappear and validate.
        for uid,row in old.items():
            parts = uid.split(":")
            if len(parts)==3 and parts[0]=="official-elite" and parts[1] in blocked and row[7]=="final":
                old_finals[parts[1]].add(uid)
        for uid in set(points)|set(margins):
            parts = uid.split(":")
            if len(parts)==3 and parts[0]=="official-elite" and parts[1] in blocked:
                old_finals[parts[1]].add(uid)

    def reject(key, reason, message):
        if quarantine is None:
            raise ValueError(message)
        if key not in excluded:
            excluded[key] = reason
            quarantine[reason] += 1

    for path in paths.glob("day-*.html"):
        for key,start in list_tournaments(path.read_text(encoding="utf-8-sig")).items():
            if dates.setdefault(key,start)!=start:
                reject(key,"LISTING_CONFLICT","conflicting tournament start")
    for key,start in dates.items():
        if key in excluded:
            continue
        path = paths/f"event-{key}.html"
        if not path.exists():
            stats["missing"] += 1
            continue
        observed = dt.datetime.fromtimestamp(path.stat().st_mtime,UTC)
        # Stage an entire tournament before committing ANY of its rows.
        local_cards, local_points, local_margins = {}, {}, {}
        for c in parse_tournament(path.read_text(encoding="utf-8-sig"),key,start,observed,stats):
            row = [c.id,c.time.isoformat(),c.name_a,c.name_b,*(c.score or [None,None]),
                   "TT Elite Series","final" if c.score else "scheduled",
                   c.player_a_id,c.player_b_id,c.observed.isoformat(),c.source]
            local_cards[c.id] = row
            if c.score:
                local_points[c.id] = list(c.points)
                local_margins[c.id] = list(c.margins)
        for uid,value in local_margins.items():
            if uid in margins and margins[uid]!=value:
                reject(key,"MARGINS_CONFLICT","conflicting official point margins")
                break
        if key in excluded:
            continue
        for uid,row in local_cards.items():
            if uid in old and old[uid][7]=="final" and row[7]=="final":
                # Names may reverse, but kickoff, ordered identities and score may not.
                if old[uid][:2]+old[uid][4:10]!=row[:2]+row[4:10]:
                    reject(key,"FINAL_CONFLICT","official result changed")
                    break
        if key in excluded:
            continue
        for uid,value in local_points.items():
            if uid in points and points[uid]!=value:
                reject(key,"POINTS_CONFLICT","conflicting official points")
                break
        if key in excluded:
            continue
        if blocked is not None and key in blocked and not old_finals[key] <= {uid for uid,row in local_cards.items() if row[7]=="final"}:
            excluded[key] = blocked[key]
            quarantine["PREVIOUS_UNRESOLVED"] += 1
            continue
        cards.update(local_cards)
        if local_cards:
            verified.add(key)
        for uid,value in local_margins.items():
            margins.setdefault(uid,value)
        for uid,value in local_points.items():
            points.setdefault(uid,value)
    if quarantine:
        # Partial validation may never convert a stale or empty board into a
        # successful full-slot claim. No fresh survivor => no writes or Pulse.
        if fresh_if_quarantined_since is None:
            raise ValueError("missing quarantine freshness boundary")
        require_fresh_since = max(require_fresh_since,fresh_if_quarantined_since) if require_fresh_since is not None else fresh_if_quarantined_since
    if not cards:
        if require_fresh_since is not None:
            raise NoFreshSchedule("no fresh schedule after partial refresh")
        raise ValueError("no official cards")
    for uid,row in cards.items():
        if uid not in old or old[uid][7]!="final":
            old[uid] = row
    if require_fresh_since is not None:
        # Only actual newly observed scheduled fixtures, never preserved finals,
        # omitted/cached rows or quarantined tournament data, unlock pricing.
        checked = dt.datetime.now(UTC)
        fresh = any(old.get(uid) == row and row[7] == "scheduled"
                    and require_fresh_since <= parse_time(row[10]) <= checked
                    and checked+dt.timedelta(minutes=5) < parse_time(row[1]) <= checked+dt.timedelta(days=1)
                    for uid,row in cards.items())
        if not fresh:
            raise NoFreshSchedule("no fresh schedule after partial refresh")
    margin_file.write_text(json.dumps(margins,sort_keys=True),encoding="utf8")
    point_file.write_text(json.dumps(points,sort_keys=True),encoding="utf8")
    dest.write_text(json.dumps(old,sort_keys=True,ensure_ascii=False),encoding="utf8")
    if blocked is not None:
        # Do not let a later hourly cache reuse a tournament we now know is
        # conflicted. Release only after a successful validated daily reread.
        previous = dict(blocked)
        for key in verified:
            blocked.pop(key,None)
        blocked.update(excluded)
        if blocked != previous:
            path = root/QUARANTINE_FILE
            pending = path.with_suffix(".tmp")
            pending.write_text(json.dumps({"schema":1,"tournaments":blocked},sort_keys=True),encoding="utf8")
            pending.replace(path)
    print("Official cards",len(old),"finals",sum(r[7]=="final" for r in old.values()),dict(stats))
    return old


class NoFreshSchedule(ValueError):
    """No current, actually observed fixture remains after a partial refresh."""


def refresh(root,temp,now):
    # Imported lazily: settle_display uses ingest above. Use exactly the same
    # proven-transient classification as the approved hourly schedule path.
    from ttbt_settle_display import temporary_refusal
    from ttbt_settle_checked import failure_code
    counts = Counter()
    quarantined = Counter()
    stage = "PLAN"
    attempted = None

    def diagnostic(status, reason):
        # quiet.sh exposes fd 3; only aggregate counts/fixed classes, no URLs,
        # player or tournament IDs, exceptions, HTML or credentials.
        try:
            os.write(3, (f"tt_daily_official status={status} stage={stage} reason={reason} "
                         f"requests={counts['requests']} listings={counts['listings']} "
                         f"pages={counts['pages']} quarantined={sum(quarantined.values())} "
                         f"listing_conflict={quarantined['LISTING_CONFLICT']} "
                         f"margins_conflict={quarantined['MARGINS_CONFLICT']} "
                         f"points_conflict={quarantined['POINTS_CONFLICT']} "
                         f"final_conflict={quarantined['FINAL_CONFLICT']} "
                         f"previous_unresolved={quarantined['PREVIOUS_UNRESOLVED']}\n").encode("ascii"))
        except OSError:
            pass

    def fetch(url,path):
        nonlocal attempted
        for attempt in range(2):
            time.sleep(1+attempt*3)
            counts['requests'] += 1
            try:
                with urlopen(url,timeout=10) as response:
                    raw = response.read(2000001)
            except (OSError,IncompleteRead) as exc:
                # Refusal provenance is from the network call only. Never
                # treat a local write/decode/validation failure as partial.
                transient = temporary_refusal(exc)
                if attempt or not transient or isinstance(exc,HTTPError) and exc.code == 429:
                    if transient:
                        attempted = exc
                    raise
                continue
            if len(raw)>2000000:
                raise ValueError("oversized tournament")
            decoded = raw.decode("utf-8-sig")
            path.write_bytes(raw)
            return decoded

    try:
        # Previously four days were read oldest-first. A refusal on historical
        # pages discarded every successfully fetched page before today's board.
        # The existing archived rows are used only to order real fetches, not
        # to attest current schedule or change forecast/selection rules.
        old = json.loads((root/"official.json").read_bytes()) if (root/"official.json").exists() else {}
        recent = {}
        for row in old.values():
            if not isinstance(row,list) or len(row)<12 or row[7] != "scheduled":
                continue
            try:
                start = parse_time(row[1])
            except (TypeError,ValueError):
                continue   # ordering hint only; never grant issuance authority
            if now < start <= now+dt.timedelta(days=1):
                url = row[11]
                if isinstance(url,str) and url.startswith(SOURCE) and url[len(SOURCE):].isdigit():
                    key = url[len(SOURCE):]
                    recent[key] = min(recent.get(key,start),start)
        local = now.astimezone(WARSAW)
        local_clock = local.replace(tzinfo=None)
        visited = set()
        for offset in (0,1,-1,-2):
            day = local.date()+dt.timedelta(days=offset)
            stage = "LISTING"
            raw = fetch(SOURCE.split("?")[0]+f"?ttes_mod_date={day}",temp/f"day-{day}-1.html")
            counts['listings'] += 1
            games = list_tournaments(raw)
            if len(games)>32:
                raise ValueError("unexpected tournament count")
            def priority(item):
                key,start=item
                if key in recent:
                    return (0,recent[key].astimezone(WARSAW).replace(tzinfo=None),key)
                if start >= local_clock-dt.timedelta(hours=6):
                    return (1,max(start,local_clock),key)
                return (2,start,key)
            for key,start in sorted(games.items(),key=priority):
                if key in visited:
                    continue
                if start.date()==day and start<=local_clock+dt.timedelta(hours=24):
                    stage = "TOURNAMENT"
                    fetch(SOURCE+key,temp/f"event-{key}.html")
                    visited.add(key)
                    counts['pages'] += 1
    except (OSError,IncompleteRead) as exc:
        # Stop on refusal (particularly 429); don't hammer other pages. Only
        # already read official pages can be ingested; a partial result is safe
        # iff at least one actually fresh future card survives validation.
        if exc is not attempted or not counts['pages']:
            diagnostic("FAILED",failure_code(exc))
            raise
        try:
            ingest(root,temp,require_fresh_since=now,quarantine=quarantined,fresh_if_quarantined_since=now)
        except NoFreshSchedule:
            diagnostic("FAILED",failure_code(exc))
            raise exc
        except Exception as validation:
            diagnostic("FAILED",failure_code(validation))
            raise
        diagnostic("PARTIAL",failure_code(exc))
        return "PARTIAL_SOURCE"
    except Exception as exc:
        diagnostic("FAILED",failure_code(exc))
        raise
    stage = "INGEST"
    try:
        result_cards=ingest(root,temp,quarantine=quarantined,fresh_if_quarantined_since=now)
    except NoFreshSchedule:
        diagnostic("FAILED","NO_FRESH_SCHEDULE")
        raise
    except Exception as exc:
        diagnostic("FAILED",failure_code(exc))
        raise
    if quarantined:
        diagnostic("PARTIAL","QUARANTINED_CONFLICT")
        return "PARTIAL_CONFLICT"
    else:
        diagnostic("COMPLETE","OK")
        from ttbt_schedule_receipt import enabled,make
        if enabled(os.environ):
            make(root,temp,result_cards,now,dt.datetime.now(UTC),visited)
        return "COMPLETE"


def alias(name):
    parts = name.split()
    if len(parts)!=2:
        return None
    return player(f"{parts[1]} {parts[0][0]}.")


def build_index(cards,now):
    index = defaultdict(list)
    counts = Counter()
    for row in cards.values():
        if parse_time(row[10])>now:
            continue
        if row[7]=="final" and parse_time(row[1]).date()<=now.date()-LAG:
            counts.update(row[8:10])
        names = plain(row[2]),plain(row[3])
        a,b = map(alias,names)
        if not a or not b:
            continue
        # Both exact Fortuna forms have been observed. Never guess missing letters.
        for left in {a,player(" ".join(names[0].split()[::-1]))}:
            for right in {b,player(" ".join(names[1].split()[::-1]))}:
                if left==right:
                    continue
                index[row[1],left,right].append((row,row[8:10]))
                index[row[1],right,left].append((row,row[8:10][::-1]))
    return index,counts


def audit_finals(cards,results,now):
    index,_ = build_index(cards,now)
    audit = Counter()
    for f in results:
        candidates = index[f[1],player(plain(f[2])),player(plain(f[3]))]
        if len(candidates)!=1:
            audit["unmatched"] += 1
            continue
        row,ids = candidates[0]
        if row[7]!="final":
            audit["pending"] += 1
            continue
        scores = row[4:6] if row[8:10]==ids else row[4:6][::-1]
        audit["confirmed" if scores==f[4:6] else "conflict"] += 1
    return dict(audit)


def link(cards,fixtures,now):
    index,counts = build_index(cards,now)
    links = {}
    for f in fixtures:
        entries = index[f[3],player(plain(f[4])),player(plain(f[5]))]
        if len(entries)!=1:
            continue
        row,ids = entries[0]
        if row[7]!="scheduled" or now-parse_time(row[10])>dt.timedelta(hours=2):
            continue
        links[f[0]] = dict(ids=ids,official_event=row[0],source=row[11],
                           observed=row[10],counts=[counts[x] for x in ids])
    return links


def settle(history,official,trials):
    """Use a verified official final only for a frozen official fixture identity."""
    merged = dict(history)
    for key,p in trials.items():
        ref = p["official"]
        r = official.get(ref["official_event"])
        if not r or r[7]!="final" or r[1]!=p["start_utc"]:
            continue
        if r[8:10]==ref["ids"]:
            scores = r[4:6]
        elif r[8:10][::-1]==ref["ids"]:
            scores = r[4:6][::-1]
        else:
            continue
        if key in merged and merged[key][4:6]!=scores:
            raise ValueError("conflicting Elite settlement")
        merged.setdefault(key,[key,r[1],p["player_a"],p["player_b"],*scores,*r[6:12],p["betradar_id"]])
    return merged
