"""Archive active Pulse totals separately. Never issue a TOP from this module."""
from ttbt_pulsescore import odd, ufo, receipts, decode_member, parse_time


def active(m):
    return isinstance(m,dict) and m.get("isActive") is True and m.get("suspended") is False


def totals(event):
    found = {}
    for m in event.get("markets") or []:
        if not active(m) or not ufo(m.get("marketId"),"mkt"):
            continue
        period,line = m.get("period"),m.get("line")
        label = (m.get("moreInfo") or {}).get("marketType")
        if m.get("rawName")=="Presný počet setov" and period=="FULL_TIME" and line is None:
            code,expected = "sets",{"3","4","5"}
        elif (m.get("canonicalMarket")=="ASIAN_HANDICAP" and type(line) in (float,int)
              and abs(line)<100 and line%1==.5 and
              (period,label) in {("FIRST_SET","Handicap bodov v 1. sete"),("FULL_TIME","Handicap bodov v zápase")}):
            code,expected = ("first_handicap" if period=="FIRST_SET" else "handicap"),{"HOME","AWAY"}
        elif (m.get("canonicalMarket")=="OVER_UNDER" and type(line) in (float,int)
              and 0<line<500 and line%1==.5 and
              (period,label) in {("FIRST_SET","Počet bodov v 1. sete"),("FULL_TIME","Počet bodov v zápase")}):
            code,expected = ("first_points" if period=="FIRST_SET" else "points"),{"OVER","UNDER"}
        else:
            continue
        prices = {}
        options = m.get("selections")
        if not isinstance(options,list) or len(options)!=len(expected):
            continue
        for opt in options:
            if not active(opt) or not ufo(opt.get("selectionId"),"opt"):
                break
            key = opt.get("rawName") if code=="sets" else opt.get("canonicalOutcome")
            required = -line if code.endswith("handicap") and key=="AWAY" else line
            if opt.get("line")!=required:
                break
            price = odd(opt.get("odds"))
            if not isinstance(key,str) or key not in expected or not price:
                break
            prices[key] = {"odds":float(price),"id":opt["selectionId"]}
        if set(prices)==expected and len({v["id"] for v in prices.values()})==len(expected):
            k=(code,line)
            found[k] = None if k in found else dict(kind=code,line=line,market=m["marketId"],prices=prices)
    return [v for v in found.values() if v]


def attach(paths,board):
    by_id={r["event_id"]:r for r in board if r["odds_a"] and r["odds_b"]}
    for filename,raw in receipts(paths):
        wrapped=decode_member(filename,raw)
        for event in wrapped["body"].get("events",[]):
            if not isinstance(event,dict) or event.get("live") is not False:
                continue
            row=by_id.get("pulse-fortuna-sk:"+str(event.get("eventId")))
            if row and parse_time(wrapped["observed_utc"])==parse_time(row["retrieved_at_utc"]):
                try:
                    row["totals_markets"]=totals(event)
                except (TypeError,AttributeError,ValueError):
                    row["totals_markets"]=[]
