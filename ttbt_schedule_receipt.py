"""Strict opt-in whole-slate official schedule receipt; never a settlement authority."""
import datetime as dt
import hashlib,json,re
from collections import Counter
from pathlib import Path
from ttbt import parse_time,UTC
from ttbt_official_elite import SOURCE,WARSAW,list_tournaments,parse_tournament

NAME="official-schedule-receipt.json"
REUSE=dt.timedelta(minutes=75)
CURRENT=dt.timedelta(hours=2)
LEAD=dt.timedelta(minutes=5)
HORIZON=dt.timedelta(days=1)
SCHEMA="tt-elite-complete-source-schedule-v1"
def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()).hexdigest()
def enabled(env):return env.get("TTBT_OFFICIAL_DAILY_CACHE")=="on"
def _event(uid,row):
    if (not isinstance(uid,str) or not re.fullmatch(r"official-elite:\d+:\d+",uid)
            or not isinstance(row,list) or len(row)!=12 or row[0]!=uid
            or row[6]!="TT Elite Series" or row[7]!="scheduled" or row[4:6]!=[None,None]
            or not all(isinstance(x,str) and re.fullmatch(r"official-elite:\d+",x) for x in row[8:10])
            or row[8]==row[9] or row[11]!=SOURCE+uid.split(":")[1]):
        raise ValueError("invalid verified schedule row")
    return parse_time(row[1]),parse_time(row[10])
def _future(cards,now):
    result={}
    for uid,row in cards.items():
        if isinstance(row,list) and len(row)>=8 and row[7]=="scheduled":
            start,seen=_event(uid,row)
            if now+LEAD<start<=now+HORIZON and now-CURRENT<=seen<=now:
                result[uid]=(start,seen,digest(row))
    return result
def _days(now):
    today=now.astimezone(WARSAW).date()
    return [today,today+dt.timedelta(days=1)]
def make(root,temp,cards,started,checked,visited):
    """Only call after COMPLETE actual listing/pages + validated ingest. No writes on incomplete proof."""
    try:
        if not started<=checked<=started+REUSE:return False
        today,tomorrow=_days(started)
        if _days(checked)!=[today,tomorrow]:return False
        local=started.astimezone(WARSAW).replace(tzinfo=None)
        days={};reconstructed={};parsed_ids=set()
        for day in (today,tomorrow):
            p=temp/f"day-{day}-1.html"
            if not p.is_file() or p.is_symlink():return False
            raw=p.read_bytes();observed=dt.datetime.fromtimestamp(p.stat().st_mtime,UTC)
            if not started<=observed<=checked:return False
            html=raw.decode("utf-8-sig")
            # The normal parser ignores malformed event articles; receipt proof
            # requires every actual source article to map once, no omissions.
            articles=re.findall(r'<article\b[^>]*\bclass="event"[^>]*>(.*?)</article>',html,re.S)
            all_listed=list_tournaments(html)
            if not articles or len(articles)!=len(all_listed) or len(re.findall(r'<article\b[^>]*\bclass="event"[^>]*>',html,re.S))!=len(articles):return False
            listed={k:v for k,v in all_listed.items() if v.date()==day}
            if not listed:return False
            expected={k for k,v in listed.items() if v<=local+HORIZON}
            if not expected<=visited or any(not (temp/f"event-{k}.html").is_file() or (temp/f"event-{k}.html").is_symlink() for k in expected):return False
            pages={}
            for k in sorted(expected):
                f=temp/f"event-{k}.html";page=f.read_bytes();seen=dt.datetime.fromtimestamp(f.stat().st_mtime,UTC)
                if not started<=seen<=checked:return False
                html_page=page.decode("utf-8-sig")
                tables=[z for z in re.findall(r"<table\b[^>]*>.*?</table>",html_page,re.S) if "Zawodnik 1" in z and "Zawodnik 2" in z and "Wynik" in z]
                if len(tables)!=1:return False
                table=tables[0];source_rows=re.findall(r"<tr\b[^>]*>(.*?)</tr>",table,re.S)
                if len(source_rows)!=len(re.findall(r"<tr\b[^>]*>",table,re.S)):return False
                data_rows=0
                for row in source_rows:
                    cells=re.findall(r"<td\b[^>]*>(.*?)</td>",row,re.S)
                    if cells:
                        if len(cells)!=5:return False
                        data_rows+=1
                    elif not re.search(r"<th\b[^>]*>.*?</th>",row,re.S):return False
                counts=Counter();parsed=parse_tournament(html_page,k,listed[k],seen,counts)
                if not parsed or len(parsed)!=data_rows or any(counts.values()):return False
                pages[k]=hashlib.sha256(page).hexdigest()
                for c in parsed:
                    if c.id in parsed_ids:return False
                    parsed_ids.add(c.id)
                    if c.score is None:
                        row=[c.id,c.time.isoformat(),c.name_a,c.name_b,None,None,"TT Elite Series","scheduled",c.player_a_id,c.player_b_id,c.observed.isoformat(),c.source]
                        reconstructed[c.id]=row
            days[str(day)]={"listing_sha256":hashlib.sha256(raw).hexdigest(),"tournaments":sorted(expected),"pages":pages}
        future=_future(cards,checked)
        if future!=_future(reconstructed,checked):return False
        offered={}
        for uid,(start,seen,proof) in future.items():
            tid=uid.split(":")[1]
            # A retained stale/foreign row cannot support a complete receipt.
            day=str(start.astimezone(WARSAW).date())
            # Tournament may straddle midnight. Its actual listed tournament day,
            # not the match's local day, is the evidence; both days were read.
            if day not in days or not started<=seen<=checked or not any(tid in item["tournaments"] for item in days.values()):return False
            offered[uid]={"start":start.isoformat(),"seen":seen.isoformat(),"sha256":proof}
        if not offered or not any(parse_time(r["start"]).astimezone(WARSAW).date()==today for r in offered.values()):return False
        record={"schema":SCHEMA,"started":started.isoformat(),"checked":checked.isoformat(),"days":days,"rows":offered}
        path=root/NAME;tmp=path.with_suffix(".tmp")
        with tmp.open("x",encoding="utf-8") as f:json.dump(record,f,sort_keys=True,separators=(",",":"))
        tmp.replace(path)
        return True
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return False
def usable(root,now,ttl):
    """Exact still-current receipt. Never touch source, refresh observation timestamps or settle."""
    try:
        p=root/NAME
        if not p.is_file() or p.is_symlink() or p.stat().st_size>1000000:return False
        rec=json.loads(p.read_bytes())
        if set(rec)!={"schema","started","checked","days","rows"} or rec["schema"]!=SCHEMA:return False
        started,checked=map(parse_time,(rec["started"],rec["checked"]))
        if not started<=checked<=now or not dt.timedelta(0)<=now-checked<=ttl or now-started>ttl:return False
        expected={str(d) for d in _days(now)}
        if set(rec["days"])!=expected or {str(d) for d in _days(started)}!=expected:return False
        for day,item in rec["days"].items():
            if set(item)!={"listing_sha256","tournaments","pages"} or not re.fullmatch(r"[a-f0-9]{64}",item["listing_sha256"]):return False
            ids=item["tournaments"]
            if not isinstance(ids,list) or len(set(ids))!=len(ids) or not all(isinstance(x,str) and x.isdigit() for x in ids):return False
            if not isinstance(item["pages"],dict) or set(item["pages"])!=set(ids) or not all(re.fullmatch(r"[a-f0-9]{64}",v) for v in item["pages"].values()):return False
        from ttbt_elite_live import load_quarantine
        if load_quarantine(root):return False
        cards=json.loads((root/"official.json").read_bytes())
        actual=_future(cards,now); wanted={}
        if not isinstance(rec["rows"],dict):return False
        for uid,r in rec["rows"].items():
            if set(r)!={"start","seen","sha256"}:return False
            start,seen=map(parse_time,(r["start"],r["seen"]))
            if not started<=seen<=checked or not re.fullmatch(r"[a-f0-9]{64}",r["sha256"]):return False
            if now+LEAD<start<=now+HORIZON:
                if not re.fullmatch(r"official-elite:\d+:\d+",uid) or not any(uid.split(":")[1] in v["tournaments"] for v in rec["days"].values()):return False
                if not now-ttl<=seen<=now:return False
                wanted[uid]=(start,seen,r["sha256"])
        # Exact set, no new/changed/withdrawn row allowed; no partial cache as day's full slate.
        today=_days(now)[0]
        return started if wanted and any(row[0].astimezone(WARSAW).date()==today for row in wanted.values()) and actual==wanted else False
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return False
