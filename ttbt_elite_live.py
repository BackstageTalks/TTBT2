"""Official TT Elite history and strict fixture-to-player joins."""
import datetime as dt
import json
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.request import urlopen

from ttbt import UTC, plain, player, parse_time, LAG
from ttbt_official_elite import SOURCE, WARSAW, list_tournaments, parse_tournament


def ingest(root, paths):
    dest = root/"official.json"
    old = json.loads(dest.read_bytes()) if dest.exists() else {}
    cards, dates = {}, {}
    scores = {}
    margin_file=root/"margins.json"
    margins=json.loads(margin_file.read_bytes()) if margin_file.exists() else {}
    point_file = root/"points.json"
    points = json.loads(point_file.read_bytes()) if point_file.exists() else {}
    stats = Counter()
    for path in paths.glob("day-*.html"):
        for key,start in list_tournaments(path.read_text(encoding="utf-8-sig")).items():
            if dates.setdefault(key,start)!=start:
                raise ValueError("conflicting tournament start")
    for key,start in dates.items():
        path = paths/f"event-{key}.html"
        if not path.exists():
            stats["missing"] += 1
            continue
        observed = dt.datetime.fromtimestamp(path.stat().st_mtime,UTC)
        for c in parse_tournament(path.read_text(encoding="utf-8-sig"),key,start,observed,stats):
            row = [c.id,c.time.isoformat(),c.name_a,c.name_b,*(c.score or [None,None]),
                   "TT Elite Series","final" if c.score else "scheduled",
                   c.player_a_id,c.player_b_id,c.observed.isoformat(),c.source]
            cards[c.id] = row
            if c.score:
                scores[c.id] = list(c.points)
                if margins.setdefault(c.id,list(c.margins))!=list(c.margins):
                    raise ValueError("conflicting official point margins")
    if not cards:
        raise ValueError("no official cards")
    for key,row in cards.items():
        if key in old and old[key][7]=="final":
            if row[7]!="final":
                continue
            # Players are identified by their IDs. The site sometimes swaps first name and surname.
            if old[key][:2]+old[key][4:10]!=row[:2]+row[4:10]:
                raise ValueError("official result changed")
            continue
        old[key] = row
    for key,value in scores.items():
        if points.setdefault(key,value)!=value:
            raise ValueError("conflicting official points")
    margin_file.write_text(json.dumps(margins,sort_keys=True),encoding="utf8")
    point_file.write_text(json.dumps(points,sort_keys=True),encoding="utf8")
    dest.write_text(json.dumps(old,sort_keys=True,ensure_ascii=False),encoding="utf8")
    print("Official cards",len(old),"finals",sum(r[7]=="final" for r in old.values()),dict(stats))
    return old


def refresh(root,temp,now):
    def fetch(url,path):
        for attempt in range(2):
            time.sleep(1+attempt*3)
            try:
                with urlopen(url,timeout=10) as response:
                    raw = response.read(2000001)
                if len(raw)>2000000:
                    raise ValueError("oversized tournament")
                path.write_bytes(raw)
                return raw.decode("utf-8-sig")
            except OSError as exc:
                if attempt or getattr(exc,"code",None) in (403,429):
                    raise
    local = now.astimezone(WARSAW)
    for offset in (-2,-1,0,1):
        day = local.date()+dt.timedelta(days=offset)
        raw = fetch(SOURCE.split("?")[0]+f"?ttes_mod_date={day}",temp/f"day-{day}-1.html")
        games = list_tournaments(raw)
        if len(games)>32:
            raise ValueError("unexpected tournament count")
        for key,start in games.items():
            if start.date()==day and start<=local.replace(tzinfo=None)+dt.timedelta(hours=24):
                fetch(SOURCE+key,temp/f"event-{key}.html")
    ingest(root,temp)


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
