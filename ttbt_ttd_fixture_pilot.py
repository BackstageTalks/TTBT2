"""One manual bounded TTD fixture research snapshot. No forecast or canonical writes."""
from collections import Counter
from datetime import timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

# Reuse exact reviewed auth, fixed host, no redirects/proxy, body size,
# no retry, attempt accounting and account/requests quota proof.
from ttbt_specialist_sources import (
    Client, Stopped, claim_dir, is_int, require, safe_path, utc, utc_now, write_once,
)

CAP, KEEP, SIZE = 6, 10, 500
KIND = "ttd-fixture-pilot-v1"
LOCAL = ZoneInfo("Europe/Bratislava")
LEAGUES = {"czech": "Czech Liga Pro", "ttcup": "TT Cup", "setka": "Setka Cup",
           "elite": "TT Elite Series", "setka_w": "Setka Cup Women",
           "challenger": "Challenger Series TT"}
SCOPE = frozenset({"czech", "ttcup", "setka"})
STATUSES = frozenset({"scheduled", "live", "finished", "result_pending",
                      "postponed", "cancelled", "walkover", "interrupted",
                      "abandoned", "retired", "removed", "unknown"})
MID = re.compile(r"mk_[0-9a-f]{16}")
PID = re.compile(r"pk_[0-9a-f]{12}")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
FIELDS = {"match_id", "league", "provider_day", "scheduled_utc", "updated_utc",
          "observed_utc", "status", "home_id", "away_id", "duplicate_of",
          "listed_late", "official_identity_verified"}
REJECT = {"outside_scope", "outside_horizon"}
STOPS = {
    "complete", "local_cap", "provider_reserve", "reservation_day_changed",
    "transport_error", "body_size", "credential_echo", "invalid_json",
    "invalid_envelope", "http_error", "missing_key", "sandbox_not_live",
    "unverified_live_quota", "quota_history_truncated", "insufficient_free_quota",
    "invalid_page", "invalid_page_metadata", "league_scope_unverified",
    "pagination_total_changed", "pagination_length_mismatch", "pagination_total_mismatch",
    "invalid_row", "invalid_match_id", "league_mismatch", "wrong_row_day",
    "invalid_timestamp", "row_time_mismatch", "unknown_status", "invalid_late_flag",
    "invalid_duplicate_flag", "invalid_player_id", "duplicate_page_identity",
    "page_order_mismatch", "zero_scope_rows", "invalid_schema", "internal_failure",
}


def valid(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def trading_day(dt):
    return (dt.astimezone(timezone.utc) - timedelta(hours=6)).date().isoformat()


def plan(captured):
    end = captured + timedelta(hours=24)
    return list(dict.fromkeys([trading_day(captured), trading_day(end-timedelta(microseconds=1))]))


def context():
    require(os.environ.get("GITHUB_REPOSITORY")=="BackstageTalks/TTBT2"
            and os.environ.get("GITHUB_REF")=="refs/heads/main"
            and os.environ.get("GITHUB_EVENT_NAME")=="workflow_dispatch"
            and os.environ.get("GITHUB_RUN_ATTEMPT")=="1"
            and os.environ.get("SPORT_SPLIT_ENABLED")=="on"
            and os.environ.get("TTBT_TTD_FIXTURE_PILOT_ENABLED")=="on"
            and os.environ.get("DATA_REPO")=="BackstageTalks/TTBT",
            "workflow_gate")
    run=os.environ.get("GITHUB_RUN_ID","")
    require(re.fullmatch(r"[0-9]{1,20}",run), "invalid_run")
    return run


def reserve(root=Path("state"), now=utc_now):
    # Same immutable TTD daily claim as existing specialist collector: either
    # workflow wins once per UTC day. No separate credit pool or fallback.
    run=context()
    require(os.environ.get("CONFIRM_FREE")=="true", "free_quota_not_confirmed")
    require(os.environ.get("CONFIRMED_REMAINING","").isdigit(), "invalid_budget")
    remaining=int(os.environ["CONFIRMED_REMAINING"])
    require(CAP+KEEP<=remaining<=100, "invalid_budget")
    t=now().astimezone(timezone.utc)
    day=t.date().isoformat()
    rel=claim_dir("TTD",day)
    absolute=safe_path(root,rel)
    absolute.mkdir(parents=True,exist_ok=False)
    write_once(absolute/"reservation.json",{
        "source":"TTD","kind":KIND,"run_id":run,"utc_day":day,
        "max_calls":CAP,"confirmed_remaining":remaining,
        "reserved_utc":t.isoformat(),"window_end_utc":(t+timedelta(hours=24)).isoformat(),
        "provider_days":plan(t),
    })
    return rel.as_posix()


def load_claim(root, now=None):
    run=context()
    raw_rel=os.environ.get("CLAIM_DIR","")
    match=re.fullmatch(r"research/specialist-sources/TTD/(\d{4}-\d{2}-\d{2})",raw_rel)
    require(match is not None,"claim_path_mismatch")
    rel=claim_dir("TTD",match[1])
    path=safe_path(root,rel/"reservation.json")
    with path.open(encoding="utf-8") as file:
        c=json.load(file)
    require(isinstance(c,dict) and set(c)=={"source","kind","run_id","utc_day","max_calls",
            "confirmed_remaining","reserved_utc","window_end_utc","provider_days"},
            "reservation_mismatch")
    capture=utc(c["reserved_utc"])
    require(c["source"]=="TTD" and c["kind"]==KIND and c["run_id"]==run
            and c["utc_day"]==match[1]==capture.date().isoformat()
            and type(c["max_calls"]) is int and c["max_calls"]==CAP
            and is_int(c["confirmed_remaining"]) and CAP+KEEP<=c["confirmed_remaining"]<=100
            and utc(c["window_end_utc"])==capture+timedelta(hours=24)
            and c["provider_days"]==plan(capture), "reservation_mismatch")
    if now is not None:
        t=now().astimezone(timezone.utc)
        require(capture<=t and t.date().isoformat()==c["utc_day"],"reservation_day_changed")
    return rel,c


def gitout(root,*args):
    # Pure local read: pass no provider/private state token or inherited Git
    # config/tracing/credential overrides.
    env={k:v for k,v in os.environ.items() if not k.startswith(("GIT_","TTD","SPORT_DATA_TOKEN"))}
    env.update(GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null")
    try:
        return subprocess.run(["git","-C",str(root),*args],check=True,
                              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              env=env,timeout=10).stdout
    except (OSError,subprocess.SubprocessError):
        raise Stopped("unverified_durable_reservation") from None


def prove_receipt(root,rel,clean):
    """The reserve step has pushed non-force and fetched back exactly this commit."""
    commit=os.environ.get("CLAIM_COMMIT","")
    require(valid(SHA,commit),"unverified_durable_reservation")
    require(gitout(root,"rev-parse","HEAD").decode().strip()==commit
            and gitout(root,"rev-parse","FETCH_HEAD").decode().strip()==commit,
            "unverified_durable_reservation")
    receipt=(rel/"reservation.json").as_posix()
    tracked=gitout(root,"show",f"{commit}:{receipt}")
    require(tracked==safe_path(root,rel/"reservation.json").read_bytes(),
            "unverified_durable_reservation")
    if clean:
        require(not gitout(root,"status","--porcelain","--untracked-files=all"),
                "unverified_durable_reservation")
        require({p.name for p in safe_path(root,rel).iterdir()}=={"reservation.json"},
                "already_collected")
    return commit


def row_scope(raw,day,capture,end,observed):
    require(isinstance(raw,dict),"invalid_row")
    mid,league=raw.get("id"),raw.get("league")
    require(valid(MID,mid),"invalid_match_id")
    require(league in LEAGUES and raw.get("league_name")==LEAGUES[league],"league_mismatch")
    require(raw.get("trading_day")==day,"wrong_row_day")
    start,updated=utc(raw.get("kickoff")),utc(raw.get("updated_at"))
    require(trading_day(start)==day and updated<=observed,"row_time_mismatch")
    status=raw.get("status")
    require(status in STATUSES,"unknown_status")
    late=raw.get("listed_late"); duplicate=raw.get("duplicate_of")
    require(type(late) is bool,"invalid_late_flag")
    require(duplicate is None or valid(MID,duplicate) and duplicate!=mid,"invalid_duplicate_flag")
    a,b=raw.get("home_id"),raw.get("away_id")
    require(valid(PID,a) and valid(PID,b) and a!=b,"invalid_player_id")
    if league not in SCOPE: return mid,start,None,"outside_scope"
    if not capture<=start<end: return mid,start,None,"outside_horizon"
    return mid,start,{
        "match_id":mid,"league":league,"provider_day":day,"scheduled_utc":start.isoformat(),
        "updated_utc":updated.isoformat(),"observed_utc":observed.isoformat(),
        "status":status,"home_id":a,"away_id":b,"duplicate_of":duplicate,
        "listed_late":late,"official_identity_verified":False,
    },None


def active(row):
    return (row["status"]=="scheduled" and not row["duplicate_of"] and not row["listed_late"]
            and utc(row["scheduled_utc"])>utc(row["observed_utc"]))


def aggregate(rows):
    return {league:{"rows":sum(r["league"]==league for r in rows),
                    "active_future":sum(r["league"]==league and active(r) for r in rows),
                    "status":dict(Counter(r["status"] for r in rows if r["league"]==league))}
            for league in sorted(SCOPE)}


def safe_stop(exc):
    s=str(exc)
    return s if s in STOPS or re.fullmatch(r"http_[3-5][0-9]{2}",s) else "internal_failure"


def collect(root=Path("state"),now=utc_now,make_client=Client):
    rel,c=load_claim(root,now)
    commit=prove_receipt(root,rel,clean=True)
    capture,end=utc(c["reserved_utc"]),utc(c["window_end_utc"])
    days={d:{"complete":False,"expected_total":None,"provider_rows":0,"pages":[]}
          for d in c["provider_days"]}
    rows,seen=[],set()
    status="complete"; client=None
    try:
        # Secrets only in the provider step. No fallback aliases.
        require(not os.environ.get("SPORT_DATA_TOKEN"),"internal_failure")
        key=os.environ.get("TTD","")
        require(valid(re.compile(r"lbd_[A-Za-z0-9_-]{43}"),key),"missing_key")
        client=make_client("TTD",key,CAP,c["utc_day"],now=now)
        client.preflight()
        require(client.remaining is not None and
                client.remaining>=CAP-client.count+KEEP,"insufficient_free_quota")
        for day in c["provider_days"]:
            st=days[day]; page=1; last_start=None
            while True:
                result,digest=client.get("matches",{"day":day,"page":page,"per_page":SIZE})
                observed=now().astimezone(timezone.utc)
                require(observed.date().isoformat()==c["utc_day"],"reservation_day_changed")
                data,meta=result.get("data"),result.get("meta")
                require(isinstance(data,dict) and data.get("days")==[day]
                        and isinstance(data.get("matches"),list) and isinstance(meta,dict),
                        "invalid_page")
                require(result.get("sandbox") is not True and meta.get("sandbox") is not True,
                        "sandbox_not_live")
                total=meta.get("total")
                require(is_int(total) and type(meta.get("page")) is int and meta["page"]==page
                        and type(meta.get("perPage")) is int and meta["perPage"]==SIZE,
                        "invalid_page_metadata")
                league_list=meta.get("leagues")
                require(isinstance(league_list,list) and len(league_list)==len(LEAGUES)
                        and set(league_list)==set(LEAGUES),"league_scope_unverified")
                if st["expected_total"] is None: st["expected_total"]=total
                require(st["expected_total"]==total,"pagination_total_changed")
                expected=max(0,min(SIZE,total-(page-1)*SIZE))
                require(len(data["matches"])==expected,"pagination_length_mismatch")
                page_rows,page_ids,rejected=[],set(),Counter()
                for raw in data["matches"]:
                    mid,start,row,reason=row_scope(raw,day,capture,end,observed)
                    require(last_start is None or last_start<=start,"page_order_mismatch")
                    last_start=start
                    require(mid not in seen and mid not in page_ids,"duplicate_page_identity")
                    page_ids.add(mid)
                    if reason is None: page_rows.append(row)
                    else: rejected[reason]+=1
                seen.update(page_ids); rows.extend(page_rows)
                st["provider_rows"]+=len(data["matches"])
                require(st["provider_rows"]<=total,"pagination_total_mismatch")
                st["pages"].append({"page":page,"provider_rows":len(data["matches"]),
                                    "scope_rows":len(page_rows),"excluded":dict(rejected),
                                    "body_sha256":digest,"received_utc":observed.isoformat()})
                if st["provider_rows"]==total:
                    st["complete"]=True; break
                page+=1
        require(bool(rows),"zero_scope_rows")
    except Stopped as exc:
        status=safe_stop(exc)
    except (TypeError,KeyError,ValueError,AttributeError,OverflowError):
        status="invalid_schema"
    except Exception:
        status="internal_failure"

    # Private research only; no names, prices, statistics, raw response or
    # canonical data. Snapshot is needed for separate official-ID/time replay.
    path=safe_path(root,rel/"snapshot.json")
    write_once(path,{"source":"TTD","kind":KIND,"rows":rows})
    write_once(safe_path(root,rel/"manifest.json"),{
        "source":"TTD","kind":KIND,"utc_day":c["utc_day"],"run_id":c["run_id"],
        "reserved_utc":c["reserved_utc"],"window_end_utc":c["window_end_utc"],
        "claim_commit":commit,"snapshot_sha256":sha256(path.read_bytes()).hexdigest(),
        "reserved_calls":CAP,"calls_attempted":client.count if client else 0,
        "status":status,"provider_days":days,"league_counts":aggregate(rows),
        "coverage":"NOT_MEASURED","actual_24h_lead_proven":False,
    })
    verify(root)
    require(status=="complete",status)


def verify(root=Path("state")):
    rel,c=load_claim(root)
    commit=prove_receipt(root,rel,clean=False)
    absolute=safe_path(root,rel)
    require({p.name for p in absolute.iterdir()}=={"reservation.json","snapshot.json","manifest.json"},
            "archive_manifest")
    raw=safe_path(root,rel/"snapshot.json").read_bytes()
    snapshot=json.loads(raw)
    manifest=json.loads(safe_path(root,rel/"manifest.json").read_bytes())
    require(set(snapshot)=={"source","kind","rows"} and snapshot["source"]=="TTD"
            and snapshot["kind"]==KIND and isinstance(snapshot["rows"],list),"archive_identity")
    required={"source","kind","utc_day","run_id","reserved_utc","window_end_utc","claim_commit",
              "snapshot_sha256","reserved_calls","calls_attempted","status","provider_days",
              "league_counts","coverage","actual_24h_lead_proven"}
    require(set(manifest)==required and all(manifest[k]==c[k] for k in
            ("source","kind","utc_day","run_id","reserved_utc","window_end_utc"))
            and manifest["claim_commit"]==commit and manifest["snapshot_sha256"]==sha256(raw).hexdigest()
            and manifest["reserved_calls"]==CAP and is_int(manifest["calls_attempted"])
            and manifest["calls_attempted"]<=CAP and safe_stop(Stopped(manifest["status"]))==manifest["status"]
            and manifest["coverage"]=="NOT_MEASURED" and manifest["actual_24h_lead_proven"] is False,
            "archive_identity")
    cap,end=utc(c["reserved_utc"]),utc(c["window_end_utc"])
    seen=set()
    for r in snapshot["rows"]:
        require(isinstance(r,dict) and set(r)==FIELDS and r["league"] in SCOPE
                and r["provider_day"] in c["provider_days"] and valid(MID,r["match_id"])
                and r["match_id"] not in seen and valid(PID,r["home_id"]) and valid(PID,r["away_id"])
                and r["home_id"]!=r["away_id"] and r["status"] in STATUSES
                and type(r["listed_late"]) is bool and r["official_identity_verified"] is False
                and (r["duplicate_of"] is None or valid(MID,r["duplicate_of"])
                     and r["duplicate_of"]!=r["match_id"])
                and cap<=utc(r["scheduled_utc"])<end
                and trading_day(utc(r["scheduled_utc"]))==r["provider_day"]
                and cap<=utc(r["observed_utc"]) and utc(r["observed_utc"]).date().isoformat()==c["utc_day"]
                and utc(r["updated_utc"])<=utc(r["observed_utc"]), "archive_identity")
        seen.add(r["match_id"])
    days=manifest["provider_days"]
    require(isinstance(days,dict) and set(days)==set(c["provider_days"]),"archive_manifest")
    total_pages=0
    for day,st in days.items():
        require(set(st)=={"complete","expected_total","provider_rows","pages"}
                and type(st["complete"]) is bool and is_int(st["provider_rows"])
                and isinstance(st["pages"],list)
                and (st["expected_total"] is None or is_int(st["expected_total"]))
                and (st["expected_total"] is None and not st["pages"] and not st["complete"]
                     or st["expected_total"] is not None and st["provider_rows"]<=st["expected_total"]),
                "archive_counts")
        count=retained=0; observed=[]
        for i,p in enumerate(st["pages"],1):
            require(set(p)=={"page","provider_rows","scope_rows","excluded","body_sha256","received_utc"}
                    and p["page"]==i and is_int(p["scope_rows"]) and is_int(p["provider_rows"])
                    and p["provider_rows"]==max(0,min(SIZE,st["expected_total"]-(i-1)*SIZE))
                    and isinstance(p["excluded"],dict) and set(p["excluded"])<=REJECT
                    and all(is_int(x) for x in p["excluded"].values())
                    and p["scope_rows"]+sum(p["excluded"].values())==p["provider_rows"]
                    and valid(DIGEST,p["body_sha256"]),"archive_counts")
            t=utc(p["received_utc"])
            require(cap<=t and t.date().isoformat()==c["utc_day"],"archive_counts")
            observed.append(p["received_utc"])
            count+=p["provider_rows"]; retained+=p["scope_rows"]
        day_rows=[r for r in snapshot["rows"] if r["provider_day"]==day]
        require(count==st["provider_rows"] and retained==len(day_rows)
                and all(r["observed_utc"] in observed for r in day_rows)
                and st["complete"]==(st["expected_total"] is not None and bool(st["pages"])
                                      and st["provider_rows"]==st["expected_total"]),"archive_counts")
        total_pages+=len(st["pages"])
    require(total_pages+int(total_pages>0)<=manifest["calls_attempted"]
            and manifest["league_counts"]==aggregate(snapshot["rows"])
            and (manifest["status"]!="complete" or
                 all(x["complete"] for x in days.values()) and bool(snapshot["rows"])),
            "archive_counts")
    return True


def main(args=None,root=Path("state"),now=utc_now,make_client=Client):
    try:
        args=sys.argv[1:] if args is None else args
        require(len(args)==1 and args[0] in {"plan","reserve","collect","verify"},"invalid_command")
        if args[0]=="plan":
            # Safe default planning option; never touches state or creds.
            t=now().astimezone(timezone.utc)
            print(json.dumps({"provider_days":plan(t),"max_calls_including_account":CAP,
                "window_start_utc":t.isoformat(),"window_end_utc":(t+timedelta(hours=24)).isoformat(),
                "window_start_local":t.astimezone(LOCAL).isoformat(),"actual_coverage":"NOT_MEASURED"}))
        elif args[0]=="reserve":
            print(reserve(root,now))
        elif args[0]=="collect":
            collect(root,now,make_client)
        else:
            verify(root)
        return 0
    except Exception:
        # Only exit status is visible in Actions (quiet.sh); never tracebacks,
        # provider requests/response data or error bodies, even on failure.
        return 1


if __name__=="__main__":
    sys.exit(main(sys.argv[1:] or ["plan"]))
