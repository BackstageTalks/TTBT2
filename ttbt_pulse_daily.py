"""Quota-bounded, opt-in PulseScore Fortuna SK capture; no scheduler or publishing."""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import io
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

from ttbt import UTC

BASE = "https://api.pulsescore.net/api/fortuna-sk/"
LEAGUE = "Czech Liga Pro - muži"
TZ = ZoneInfo("Europe/Bratislava")
MAX_BYTES = 16_000_000
REQUESTS = (
    ("board", "table-tennis/leagues/" + quote(LEAGUE,safe="") + "/events",
     {"page":1,"limit":30}, "events"),
    ("results", "results",
     {"sport":"table-tennis","league":LEAGUE,"final":"true","page":1,"limit":20}, "results"),
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def choose_key(env):
    """The single key handed to this read. Two keys at once would hide which account pays."""
    found = [name for name in ("PULSE_PRO","PULSE_M","PULSE_B","PULSE_BT") if env.get(name)]
    if len(found) != 1:
        raise ValueError("exactly one Pulse key is required; no request sent")
    key = env[found[0]]
    if key != key.strip() or "\r" in key or "\n" in key:
        raise ValueError(found[0]+" is misconfigured; no request sent")
    return found[0].removeprefix("PULSE_"), key


def timestamp():
    return dt.datetime.now(UTC)


def plan(league=LEAGUE):
    return [{"name":name,"url":BASE+path.replace(quote(LEAGUE,safe=""),quote(league,safe=""))+"?"+urlencode({k:league if k=="league" else v for k,v in params.items()}),"result_type":kind}
            for name,path,params,kind in REQUESTS]


def read_body(response):
    payload = response.read(MAX_BYTES+1)
    if len(payload) > MAX_BYTES:
        raise ValueError("oversized response")
    if response.headers.get("Content-Encoding","").casefold() == "gzip":
        with gzip.GzipFile(fileobj=io.BytesIO(payload)) as z:
            payload = z.read(MAX_BYTES+1)
        if len(payload)>MAX_BYTES:
            raise ValueError("oversized response")
    return json.loads(payload)


def validated_shape(body, kind, page=1, league=LEAGUE):
    if not isinstance(body,dict) or body.get("error") or not isinstance(body.get(kind),list):
        raise ValueError("unexpected provider response")
    rows = body[kind]
    if kind=="events" and set(body)=={"total","events"}:
        if type(body["total"]) is not int or len(rows) != body["total"] or len(rows)>500:
            raise ValueError("unexpected league board size")
    elif (type(body.get("page")) is not int or body["page"]!=page
          or type(body.get("limit")) is not int or not len(rows)<=body["limit"]<=(30 if kind=="events" else 20)
          or body["limit"]<1 or type(body.get("hasNextPage")) is not bool):
        raise ValueError("unexpected provider page")
    if any(not isinstance(row,dict) or row.get("league")!=league or row.get("sport")!="table_tennis" for row in rows):
        raise ValueError("response contains unmatched league or sport")
    return len(rows)


def sync_dir(path):
    if os.name == "nt":  # Windows cannot open directories with os.open.
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_once(path, payload):
    """Exclusive and fsync'd. Incomplete files after a kill are never overwritten."""
    with path.open("x", encoding="utf-8") as f:
        json.dump(payload,f,ensure_ascii=False,indent=2,allow_nan=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    sync_dir(path.parent)


def capture(directory, env, opener=None, now=timestamp, pause=time.sleep, pages=1, select_players=None, league=LEAGUE, nike=False, tipsport=False):
    if pages not in (0,1,2,3) or (pages==0 and league!="TT Elite Series"):
        raise ValueError("invalid results budget")
    steps = plan(league)[:pages+1]
    if nike:
        if pages!=0 or league!="TT Elite Series":
            raise ValueError("Niké board only")
        steps[0]["url"]=steps[0]["url"].replace("/fortuna-sk/","/nike-sk/").replace("TT%20Elite%20Series","Elite")
    if tipsport:
        if nike or pages!=0 or league!="TT Elite Series":
            raise ValueError("Tipsport board only")
        steps[0]["url"]=steps[0]["url"].replace("/fortuna-sk/","/tipsport/")
    if select_players and pages!=3:
        raise ValueError("player lookup requires full budget")
    for page in range(2,pages+1):
        steps.append(dict(steps[1], name=f"results-{page}",url=steps[1]["url"].replace("page=1",f"page={page}")))
    slot,key=choose_key(env)
    begin=now()
    today=begin.astimezone(TZ).date().isoformat()
    # Stateful caller must use the same persistent path across machines and runs.
    root=Path(directory)
    if not root.is_dir():
        raise ValueError("provide a pre-existing, durable private output directory")
    folder=root / (("elite-nike-sk-" if nike else "elite-tipsport-" if tipsport else ("czech" if league==LEAGUE else "elite")+"-fortuna-sk-")+today)
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError(f"{today} already claimed; no requests sent") from None
    sync_dir(root)
    write_once(folder/"claim.json",{"local_day":today,"timezone":"Europe/Bratislava",
                                   "started_at_utc":begin.isoformat(),"slot":slot,
                                   "request_cap":len(steps)+int(pages>1)})
    client=opener or build_opener(NoRedirect())
    manifest={"local_day":today,"slot":slot,"status":"complete","attempts":[],
              "results_page_scope":f"up to {pages}"}
    for i,step in enumerate(steps,1):
        if i>1:
            pause(1.25)
        if now().astimezone(TZ).date().isoformat()!=today:
            manifest["status"]="stopped_day_boundary"
            break
        item={"name":step["name"],"started_at_utc":now().isoformat(),"physical_attempt":i}
        # Persist an attempt before dispatch: a crash/network timeout is still a spent attempt.
        write_once(folder / f"attempt-{i}.json", item)
        manifest["attempts"].append(item)
        try:
            request=Request(step["url"],headers={"X-Secret":key,"Accept":"application/json",
                                                 "Accept-Encoding":"gzip"})
            with client.open(request,timeout=15) as result:
                if result.status!=200:
                    item["http_status"]=result.status
                    manifest["status"]="stopped_http"
                    break
                body=read_body(result)
                observed=now()
                item["http_status"]=result.status
                for header in ("x-ratelimit-remaining","x-ratelimit-limit","x-ratelimit-reset","retry-after"):
                    value=result.headers.get(header)
                    # Preserve numeric telemetry only, not arbitrary response headers.
                    if value and value.isascii() and value.isdecimal() and len(value)<=16:
                        item[header]=value
            if isinstance(body, dict):
                kind = step["result_type"]
                item["shape"] = {"rows":len(body[kind]) if isinstance(body.get(kind),list) else None,
                                 "total":body.get("total") if type(body.get("total")) is int else None,
                                 "fields":len(body)}
            item["rows"]=validated_shape(body,step["result_type"],1 if "team" in step else max(1,i-1),league)
            if "team" in step:
                if any(step["team"] not in (r.get("home"),r.get("away")) for r in body["results"]):
                    raise ValueError("unmatched player")
                manifest.setdefault("targets",[]).append(step["team"])
            write_once(folder/f"{step['name']}.json",{"observed_utc":observed.isoformat(),"body":body})
            if i==1 and select_players:
                teams = select_players(folder/"board.json",observed)[:2]
                for index,team in enumerate(teams):
                    steps[3-index] = dict(steps[1],name=f"results-team-{index}",team=team,
                                          url=steps[1]["url"]+"&"+urlencode({"team":team}))
                if len(teams)==2:
                    steps[2],steps[3] = steps[3],steps[2]
            if i>=2 and "team" not in step and not body["hasNextPage"]:
                steps[i:] = [s for s in steps[i:] if "team" in s]
            if i==len(steps):
                break
            if (i < len(steps) and item.get("x-ratelimit-remaining") == "0"
                    and item.get("x-ratelimit-reset") not in {"0","1"}):
                # Live receipts showed 0/1 for the per-second tier; only that known reset
                # can safely advance to the second distinct endpoint.
                manifest["status"]="stopped_rate_budget"
                break
        except HTTPError as exc:
            item["http_status"]=exc.code
            manifest["status"]="stopped_http"
            break
        except (URLError,TimeoutError,ConnectionError,OSError):
            manifest["status"]="stopped_transport_or_storage"
            break
        except (TypeError,ValueError):
            manifest["status"]="stopped_invalid_response"
            break
    manifest["finished_at_utc"]=now().isoformat()
    write_once(folder/"manifest.json",manifest)
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-output-dir",type=Path,help="pre-existing persistent private directory")
    parser.add_argument("--run",action="store_true",help="spend at most two physical requests on the local calendar day")
    options=parser.parse_args()
    if not options.run:
        print(json.dumps({"state":"dry_run","spend":0,"max_live_requests":2,"requests":plan()},indent=2))
        return
    if options.private_output_dir is None:
        parser.error("--run requires --private-output-dir")
    try:
        result=capture(options.private_output_dir,os.environ)
        print(json.dumps(result,indent=2))
        if result["status"]!="complete":
            parser.exit(1)
    except (ValueError,OSError) as exc:
        parser.exit(2, f"PulseScore daily capture: {exc}\n")


if __name__=="__main__":
    main()
