"""Resumable, polite backfill of official TT Elite results (16 June 2026 onwards).

Writes only to a separate --out folder. It never edits official.json, the state
branch, models or issued picks, and it uses no Pulse calls.

Two page types exist on the official site:
  ttes_tournament=ID  current format, with points per set  -> out/official.json etc.
  ttes_archive=ID     older posts, usually with set points  -> out/archive*.json
"""
import argparse
import datetime as dt
import gzip
import hashlib
import html as markup
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.request import urlopen

from ttbt import UTC
from ttbt_elite_live import ingest
from ttbt_official_elite import LEAGUE, SOURCE, display_name, list_tournaments, local_to_utc, plain, verified_score

LIST = SOURCE.split("?")[0]+"?ttes_mod_date="
ARCHIVE = SOURCE.split("?")[0]+"?ttes_archive="
FIRST = dt.date(2026,6,16)
LIMIT = 2_000_000


class Blocked(RuntimeError):
    """The site refused or asked for verification. Stop, never work around it."""


def list_archives(raw):
    found = {}
    for article in re.findall(r"<article\b[^>]*>((?:(?!<article\b).)*?)</article>",raw,re.S):
        ids = set(re.findall(r"[?&]ttes_archive=(\d+)",markup.unescape(article)))
        dates = re.findall(r">\s*(\d{4}-\d\d-\d\d)\s*<",article)
        if len(ids)==1 and len(set(dates))==1:
            key = ids.pop()
            day = dt.date.fromisoformat(dates[0])
            if found.setdefault(key,day)!=day:
                raise ValueError(f"archive {key} has conflicting dates")
    return found


def parse_archive(raw, key, day, observed, counts, games=None):
    """Match rows are accepted only when they reproduce the printed standings."""
    matches, standings = [], {}
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>",raw,re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>",row,re.S)
        ids = [re.search(r"[?&]ttes_player=(\d+)",markup.unescape(c)) for c in cells]
        text = [plain(re.split(r"<div\b",c,maxsplit=1,flags=re.I)[0]) for c in cells]
        if len(cells)==4 and re.fullmatch(r"\d\d?:\d\d",text[0]):
            matches.append((text,cells,ids[1],ids[3]))
        elif len(cells)==8 and ids[1] and all(x.isdigit() for x in text[2:6]):
            standings[ids[1][1]] = tuple(map(int,text[2:6]))
    if not matches:
        counts["archive_without_matches"] += 1
        return []
    date, previous = day, None
    rows, totals = [], defaultdict(lambda:[0,0,0,0])
    clean = True
    sets = {}
    for number,(text,cells,ida,idb) in enumerate(matches,1):
        clock = dt.time(*map(int,text[0].split(":")))
        if previous is None:
            # "Night" posts carry the evening's date; play starts after midnight.
            if clock.hour<5:
                date += dt.timedelta(days=1)
        elif clock<previous:
            if previous.hour>=20 and clock.hour<7 and date==day:
                date += dt.timedelta(days=1)
            else:
                counts["archive_backwards_time"] += 1
                clean = False
                continue
        previous = clock
        score = re.fullmatch(r"([0-3])\s*[:–-]\s*([0-3])",text[2])
        if not score or not ida or not idb or ida[1]==idb[1]:
            counts["archive_unusable_row"] += 1
            clean = False
            continue
        x,y = int(score[1]),int(score[2])
        if max(x,y)!=3 or x==y:
            counts["archive_unfinished_score"] += 1
            clean = False
            continue
        for p,s,o in ((ida[1],x,y),(idb[1],y,x)):
            t = totals[p]
            t[0] += s>o
            t[1] += s<o
            t[2] += s
            t[3] += o
        try:
            kickoff = local_to_utc(dt.datetime.combine(date,clock))
        except ValueError:
            counts["ambiguous_dst_rows"] += 1
            continue
        if kickoff>=observed:
            counts["archive_final_before_kickoff"] += 1
            clean = False
            continue
        identity = f"official-elite-archive:{key}:{number}"
        detail = re.search(r'<div\b[^>]*class="ttes-set-points"[^>]*>(.*?)</div>',cells[2],re.S)
        points = plain(detail[1]).replace("·",",") if detail else None
        if verified_score(f"{x}:{y}",points)==(x,y):
            sets[identity] = [tuple(map(int,g.split(":"))) for g in points.split(",")]
        else:
            counts["archive_points_inconsistent" if points else "archive_points_missing"] += 1
        rows.append([identity,kickoff.isoformat(),
                     display_name(cells[1]),display_name(cells[3]),x,y,LEAGUE,"final",
                     f"official-elite:{ida[1]}",f"official-elite:{idb[1]}",
                     observed.isoformat(),ARCHIVE+key])
    if clean and {p:tuple(t) for p,t in totals.items()}==standings:
        counts["archive_verified"] += 1
        if games is not None:
            games.update(sets)
        return rows
    counts["archive_quarantined"] += 1
    return []


class Site:
    def __init__(self, cache, pause=1.5, opener=urlopen, sleep=time.sleep):
        self.cache, self.pause, self.opener, self.sleep = cache, pause, opener, sleep
        self.requests = 0

    def get(self, url, name, final=True):
        path = self.cache/(name+".html.gz")
        if final and path.exists():
            return gzip.decompress(path.read_bytes()).decode("utf-8-sig"), \
                dt.datetime.fromtimestamp(path.stat().st_mtime,UTC)
        for attempt in range(3):
            self.sleep(self.pause*(1+4*attempt))
            self.requests += 1
            try:
                with self.opener(url,timeout=20) as response:
                    raw = response.read(LIMIT+1)
                break
            except OSError as exc:
                if getattr(exc,"code",None) in (401,403,429):
                    raise Blocked(f"HTTP {exc.code}: {url}") from exc
                if attempt==2:
                    raise
        if len(raw)>LIMIT:
            raise ValueError("oversized page")
        text = raw.decode("utf-8-sig")
        if "One moment, please" in text or "request is being verified" in text:
            raise Blocked("site asked for verification: "+url)
        if "ttes_" not in text:
            raise ValueError("unexpected page: "+url)
        temp = path.with_suffix(".part")
        temp.write_bytes(gzip.compress(raw))
        os.replace(temp,path)
        return text, dt.datetime.fromtimestamp(path.stat().st_mtime,UTC)


def fixture_key(r):
    return r[1],tuple(sorted(r[8:10]))


def run(out, first, last, site, now):
    pages = out/"pages"
    pages.mkdir(parents=True,exist_ok=True)
    archive, counts, days, games = {}, Counter(), {}, {}
    seen_archive, seen_new = {}, {}
    day = first
    while day<=last:
        raw,_ = site.get(LIST+str(day),f"list-{day}",final=day<now.date()-dt.timedelta(days=2))
        old,new = list_archives(raw),list_tournaments(raw)
        days[str(day)] = [len(old),len(new)]
        if not old and not new:
            counts["empty_days"] += 1
        for key,date in old.items():
            if key in seen_archive:
                continue
            seen_archive[key] = date
            page,observed = site.get(ARCHIVE+key,f"archive-{key}")
            for row in parse_archive(page,key,date,observed,counts,games):
                archive[row[0]] = row
        seen_new.update(new)
        for key in new:
            site.get(SOURCE+key,f"event-{key}")
        print(day,"archive",len(old),"current",len(new),"matches",len(archive),flush=True)
        day += dt.timedelta(days=1)
    owned = {}
    if seen_new:
        # Reuse the audited production parser on an unpacked copy.
        temp = out/"unpacked"
        temp.mkdir(exist_ok=True)
        for path in [*pages.glob("list-*.gz"),*pages.glob("event-*.gz")]:
            name = path.name[:-3].replace("list-","day-")
            target = temp/name
            target.write_bytes(gzip.decompress(path.read_bytes()))
            os.utime(target,(path.stat().st_mtime,)*2)
        for name in ("official.json","points.json","margins.json"):
            (out/name).unlink(missing_ok=True)
        owned = ingest(out,temp)
        for path in temp.glob("*.html"):
            path.unlink()
        temp.rmdir()
    index = {fixture_key(r):r for r in owned.values()}
    unique = {}
    for key,row in sorted(archive.items(),key=lambda kv:(kv[1][1],kv[0])):
        other = index.get(fixture_key(row))
        if other:
            counts["duplicate_fixture"] += 1
            if other[7]=="final":
                same = other[4:6] if other[8]==row[8] else other[4:6][::-1]
                counts["duplicate_conflict"] += same!=row[4:6]
            continue
        index[fixture_key(row)] = row
        unique[key] = row
    finals = [r for r in owned.values() if r[7]=="final"]
    everything = [*unique.values(),*finals]
    report = dict(first=str(first),last=str(last),requests=site.requests,counts=dict(counts),
                  archive_matches=len(unique),current_matches=len(finals),
                  players=len({p for r in everything for p in r[8:10]}),
                  earliest=min((r[1] for r in everything),default=None),
                  latest=max((r[1] for r in everything),default=None),days=days)
    body = json.dumps(unique,sort_keys=True,ensure_ascii=False)
    report["archive_sha256"] = hashlib.sha256(body.encode()).hexdigest()
    (out/"archive.json").write_text(body,encoding="utf8")
    for name,combine in (("points",lambda a,b:a+b),("margins",lambda a,b:a-b)):
        (out/f"archive_{name}.json").write_text(json.dumps(
            {k:[combine(*g) for g in v] for k,v in games.items() if k in unique},sort_keys=True),encoding="utf8")
    report["archive_with_points"] = sum(k in unique for k in games)
    (out/"report.json").write_text(json.dumps(report,indent=2),encoding="utf8")
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,default=Path("data/backfill"))
    cli.add_argument("--first",type=dt.date.fromisoformat,default=FIRST)
    cli.add_argument("--last",type=dt.date.fromisoformat,default=dt.date(2026,12,5))
    cli.add_argument("--pause",type=float,default=1.5)
    o = cli.parse_args()
    if o.pause<1 or o.first>o.last:
        cli.error("pause must be at least 1 second and dates in order")
    o.out.mkdir(parents=True,exist_ok=True)
    (o.out/"pages").mkdir(exist_ok=True)
    try:
        r = run(o.out,o.first,o.last,Site(o.out/"pages",o.pause),dt.datetime.now(UTC))
    except Blocked as exc:
        sys.exit(f"STOPPED: {exc}. Saved pages are kept; do not bypass. Rerun later to resume.")
    r.pop("days")
    print(json.dumps(r,indent=2))


if __name__=="__main__":
    main()
