"""Publish the current TT board and up to a year of display rows. No player history, internal IDs or model data."""
import gzip
import json
import os
import time
from datetime import datetime,timedelta
from math import isfinite
from pathlib import Path
from urllib.request import Request, urlopen
from ttbt_pulse_daily import TZ
from ttbt_top5 import betting_day

URL = "https://agreeable-sky-011a7fe10.7.azurestaticapps.net/api/v1/tt-board"


def project(data, day):
    groups = {}
    daily = data["daily150"]
    for p in (daily.get("all") or daily["5"])["items"]:
        local = betting_day(datetime.fromisoformat(p["start"]))
        if not 0 <= (day-local).days < 366:
            continue
        row = {k:p[k] for k in ("players","side","probability","price","rank","start")}
        row.update(observed=p["quote"]["observed"],book=p["quote"]["bookmaker"],
                   score=p["score"] if p["status"] in ("won","lost") else None)
        if p.get("books"):
            row["books"] = [dict(book=b["book"],price=b["price"]) for b in p["books"]]
        if p.get("added"):
            row["added"] = True
        if p["status"]=="excluded":
            row["excluded"] = True
        groups.setdefault(str(local),[]).append(row)
    for group in groups.values():
        group.sort(key=lambda r:r["rank"])
    # Czech Liga Pro and TT Cup follow the TT Elite picks of the day, in the order of their issue.
    for p in sorted(data.get("leagues",[]),key=lambda p:(p["issued"],p["start"],p["players"])):
        local = betting_day(datetime.fromisoformat(p["start"]))
        if 0 <= (day-local).days < 366:
            group = groups.setdefault(str(local),[])
            if len(group) >= 100:    # BlinQ refuses a longer day
                continue
            group.append(dict({k:v for k,v in p.items() if k!="issued"},rank=len(group)+1,added=True))
    items = groups.pop(str(day),[])
    return dict(day=str(day),generated=data["generated"],items=items,history=groups,winners=winners(data,day))


def yield_quote(p,stamp):
    """Project optional receipt only when it conforms to the reader; leave the stored row untouched."""
    try:
        q = {k:p["receipt"][k] for k in ("book","price","observed")}
        frozen, seen, start, stamp = (datetime.fromisoformat(v) for v in (p["frozen"],q["observed"],p["start"],stamp))
        if (all(x.utcoffset() is not None for x in (frozen,seen,start,stamp))
                and frozen-seen<=timedelta(minutes=10) and seen<start and seen<=stamp
                and q["book"] in ("Niké SK","Fortuna SK")
                and type(q["price"]) in (int,float) and isfinite(q["price"]) and q["price"]>1
                and any(b["book"]==q["book"] and b["price"]==q["price"] for b in p["books"])):
            return q
    except (TypeError,ValueError,KeyError,OverflowError):
        pass
    return None


def winners(data, day):
    """LOCKS by betting day, today included. The prices are information only.

    Every issued row stays with its first rank, also when TOP takes the match later. BlinQ hides it in the offer only.
    """
    groups = {}
    for p in (data.get("winners") or {}).get("items",[]):
        local = betting_day(datetime.fromisoformat(p["start"]))
        if not 0 <= (day-local).days < 366:
            continue
        row = {k:p[k] for k in ("players","side","probability","rank","start","books")}
        row.update(observed=p["frozen"],score=p["score"] if p["status"] in ("won","lost") else None)
        quote = yield_quote(p,data["generated"])
        if quote is not None:
            row["yield_quote"] = quote
        if p["status"]=="excluded":
            row["excluded"] = True
        groups.setdefault(str(local),[]).append(row)
    for group in groups.values():
        group.sort(key=lambda r:r["rank"])
    return groups


def publish(board):
    # Compressed, because a year of full days is larger than the 30 MB that Azure accepts in one request.
    request = Request(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]+"&audience=blinq-tt-board-v1",
                      headers={"Authorization":"Bearer "+os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    with urlopen(request,timeout=10) as stream:
        token = json.load(stream)["value"]
    request = Request(URL,data=gzip.compress(json.dumps(board).encode()),headers={"Content-Type":"application/json","X-TTBT-Identity":token})
    with urlopen(request,timeout=30) as stream:
        if json.load(stream)!=board:
            raise ValueError("TT readback mismatch")
    print("Verified",board["day"],board["generated"],len(board["items"]),"rows",len(board["history"]),"past days",len(board["winners"].get(board["day"],[])),"winner predictions")


if __name__=="__main__":
    board = project(json.loads(Path("state/TTBT.json").read_bytes()),betting_day(datetime.now(TZ)))
    for attempt in range(3):
        try:
            publish(board)
            break
        except Exception:
            if attempt==2:
                raise
            time.sleep(8)
    # BlinQ sends notices for added picks within a bounded time per publish.
    # Repeating the same board only continues unsent ones, it never repeats a notice.
    if any(r.get('added') for r in board['items']):
        for _ in range(2):
            publish(board)
