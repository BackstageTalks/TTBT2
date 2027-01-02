"""Pure statistics validation and private candidate selection; no network."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re

CAP = 30
PERIODS = ("1ST", "2ND", "3RD", "4TH", "5TH")
SERVE, RETURN = "servicePointsAccuracy", "receiverPointsAccuracy"

class Stop(Exception):
    """Fixed aggregate-only error reasons, never raw responses or secret data."""

def require(ok, reason):
    if not ok:
        raise Stop(reason)

def integer(v):
    return type(v) is int and v >= 0

def canonical(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()

def sha(x):
    return hashlib.sha256(canonical(x)).hexdigest()

def no_duplicate_keys(pairs):
    out = {}
    for k,v in pairs:
        require(k not in out, "duplicate_json_key")
        out[k] = v
    return out

def load_json(path):
    with open(path, "rb") as f:
        return json.load(f, object_pairs_hook=no_duplicate_keys)

def validate_points(points):
    require(isinstance(points,list) and 3<=len(points)<=5, "invalid_expected_points")
    wins = [0,0]
    for p in points:
        require(isinstance(p,list) and len(p)==2 and all(integer(v) for v in p), "invalid_expected_points")
        lo,hi = sorted(p)
        require((hi==11 and lo<=9 or hi>=12 and hi-lo==2) and max(wins)<3, "invalid_expected_points")
        wins[int(p[1]>p[0])] +=1
    require(max(wins)==3, "invalid_expected_points")

def validate_id(mid):
    require(type(mid) is int and 0<mid<10**12, "invalid_native_id")
    return str(mid)

def parse_accuracy(item):
    require(isinstance(item,dict), "invalid_stat_item")
    wins, totals = [], []
    for side in ("home", "away"):
        won,total = item.get(side+"Value"), item.get(side+"Total")
        require(integer(won) and integer(total) and 0<total and won<=total, "invalid_stat_denominator")
        percentage=item.get(side+"Percentage")
        if percentage is not None:
            require(type(percentage) in (int,float) and 0<=percentage<=100
                    and abs(percentage-100*won/total)<=0.51, "inconsistent_stat_percentage")
        wins.append(won); totals.append(total)
    return wins,totals

def parse_period(groups, expected):
    require(isinstance(groups,list), "invalid_period_groups")
    items={}
    for group in groups:
        require(isinstance(group,dict) and isinstance(group.get("statisticsItems"),list), "invalid_period_groups")
        for item in group["statisticsItems"]:
            require(isinstance(item,dict), "invalid_stat_item")
            key=item.get("key")
            if key in (SERVE, RETURN):
                require(key not in items, "duplicate_stat_key")
                items[key] = parse_accuracy(item)
    require(set(items)=={SERVE,RETURN}, "missing_serve_return")
    sw,st = items[SERVE]; rw,rt = items[RETURN]
    h,a=expected
    require(st==rt[::-1] and sum(st)==h+a, "inconsistent_service_denominators")
    require(sw[0]+rw[1]==st[0] and sw[1]+rw[0]==st[1], "inconsistent_opposite_outcomes")
    require([sw[i]+rw[i] for i in range(2)]==expected, "inconsistent_final_points")
    # These are the new independent factual dimensions; complementary values and
    # ALL are verified, but are redundant given existing canonical point totals.
    return tuple(sw+st+rw+rt)

def audit_statistics(body, points):
    validate_points(points)
    require(isinstance(body,dict) and not body.get("error")
            and isinstance(body.get("statistics"),list)
            and all(isinstance(body.get(k),list) for k in ("inconsistencies","unusableFields","recalculated")), "unexpected_statistics_envelope")
    require(not body["inconsistencies"] and not body["unusableFields"], "provider_flagged_inconsistency")
    by_period={}
    expected = dict(zip(PERIODS,points))
    expected["ALL"] = [sum(x[i] for x in points) for i in range(2)]
    if not body["statistics"]:
        raise Stop("empty_statistics")
    for p in body["statistics"]:
        require(isinstance(p,dict) and isinstance(p.get("period"),str) and p.get("period") in expected, "unknown_or_extra_period")
        period=p["period"]
        require(period not in by_period, "duplicate_period")
        by_period[period]=parse_period(p.get("groups"),expected[period])
    require(set(by_period)==set(expected), "missing_full_or_set_period")
    sets=[by_period[k] for k in PERIODS[:len(points)]]
    require(tuple(map(sum,zip(*sets)))==by_period["ALL"],"inconsistent_full_vs_sets")
    return {"eligible_matches":1, "validated_sets":len(points),
            "validated_numeric_cells":8*(len(points)+1),
            # Per-field counts exclude ALL, which repeats the set sums.
            "service_won_sides":2*len(points), "service_total_sides":2*len(points),
            "return_won_sides":2*len(points), "return_total_sides":2*len(points),
            "new_nonduplicate_set_cells":8*len(points),
            "new_independent_set_counts":2*len(points)}

def validate_pool(pool):
    require(isinstance(pool,list),"invalid_candidate_pool")
    mids,uids=set(),set()
    for c in pool:
        require(isinstance(c,dict), "invalid_candidate")
        mid=c.get("provider_id"); validate_id(mid)
        uid=c.get("canonical_id")
        require(isinstance(uid,str) and uid.startswith("official-elite-archive:") and
                isinstance(c.get("day"),str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",c["day"]) and c.get("exact_match") is True
                and c.get("provider_tournament_id")==57948020, "invalid_candidate")
        require(mid not in mids and uid not in uids, "duplicate_candidate")
        try:
            dt.date.fromisoformat(c["day"])
        except ValueError:
            raise Stop("invalid_candidate_day") from None
        validate_points(c.get("points"))
        mids.add(mid);uids.add(uid)

def select(pool,n):
    validate_pool(pool)
    require(type(n) is int and 0<=n<=CAP,"invalid_selection_cap")
    groups={}
    for c in pool:
        groups.setdefault(c["day"],[]).append(c)
    for k in groups:
        groups[k].sort(key=lambda c:(sha([c["provider_id"],"matchstat-service-pilot-v1"]),c["provider_id"]))
    out=[]
    while len(out)<n and groups:
        for day in sorted(list(groups)):
            if len(out)==n:break
            out.append(groups[day].pop(0))
            if not groups[day]:del groups[day]
    return out
