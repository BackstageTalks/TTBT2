"""Run only after Actions has pushed the private slot reservation."""
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener
from pathlib import Path
from ttbt_pulse_daily import capture, NoRedirect, timestamp, TZ
from ttbt import parse_time as timestamp_from, player
from ttbt_pulsescore import LEAGUES
from ttbt_coverage import targets
import ttbt_nike
from ttbt_rich import capture_shadow
import json
from ttbt_keys import board
from ttbt_ledger import load, publish, write_once, normalize, preview


class RetryOnce:
    """Shared across endpoints, at most five physical calls in one reserved slot."""
    def __init__(self, root, client=None, pause=time.sleep):
        self.client = client or build_opener(NoRedirect())
        self.root, self.pause, self.used = root, pause, False

    def open(self, request, timeout):
        try:
            return self.client.open(request, timeout=timeout)
        except (URLError, TimeoutError, ConnectionError) as error:
            if self.used or isinstance(error, HTTPError) and error.code not in (502,503,504):
                raise
            self.used = True
            start = timestamp()
            write_once(self.root/"retry.json", {"time":start.isoformat()})
            self.pause(5)
            if start.astimezone(TZ).date() != timestamp().astimezone(TZ).date():
                raise
            return self.client.open(request, timeout=timeout)


def run(root, temp, slot, book="nike", scope=None):
    now = timestamp().astimezone(TZ)
    follow = slot in {f"{now.date()}-follow-{i}" for i in range(4)}
    normal = {f"{now.date()}-{i}" for i in range(4 if now.hour>=16 else now.hour//6+1)}
    if (not follow and slot not in normal) or not (root/"claims"/slot).is_file():
        raise ValueError("missing or expired slot")
    mixed = not follow
    client = None if follow else RetryOnce(temp)
    recent = set()
    for path in root.glob("issues/*/*.json"):
        report = load(path)
        if (now.date()-timestamp_from(report["as_of_utc"]).astimezone(TZ).date()).days < 3:
            recent.update(map(player,report.get("targets",[])))
    def select(path, now):
        return targets(load(root/"history.json"),path,now,recent)

    def count(folder):
        return sum(len(load(p)["top"]) for p in (folder/"issues"/str(now.date())).glob("*.json"))

    summary = {}
    calls = 0
    env = os.environ    # holds only the key of the selected bookmaker
    roots = {"czech":root, "elite":root/"elite"}
    failures = []
    sequence = ("elite",) if follow else (("nike",) if book=="nike" else ())    # explicit Tipsport/Fortuna read in their own script
    for code in sequence:
        if summary or failures:
            time.sleep(1.25)
        if timestamp().astimezone(TZ).date()!=now.date():
            raise ValueError("expired reservation")
        league,vendor = LEAGUES["elite" if code=="nike" else code]
        vendor_book = {"nike":"nike","elite":"fortuna"}.get(code)
        if vendor_book:
            manifest,path,used = board(temp,os.environ,vendor_book)    # has its own retry after a minute
            calls += used
        else:
            manifest = capture(temp,env,opener=client,pages=1 if mixed else 3,
                               select_players=None if mixed or follow else select,league=vendor)
            calls += len(manifest["attempts"])
        if manifest["status"]!="complete":
            print(code,manifest["attempts"])
            failures.append(code)
            if any(a.get("http_status") in (401,403) for a in manifest["attempts"]):
                break    # one key: the next bookmaker would be refused too
            continue
        if code=="nike":
            receipt=load(path)
            result=ttbt_nike.record(roots["elite"],receipt,timestamp(),
                                    other_issued=sum(count(r) for r in roots.values()),scope=scope)
            capture_shadow(roots["elite"],failures,receipt=receipt,scope=scope)
            summary["nike"]={**result["counts"],"issued":len(result["picks"])}
            if not result["counts"]["paired"]:
                failures.append("nike")
            if any(a.get("x-ratelimit-remaining")=="0" and a.get("x-ratelimit-reset") not in {"0","1"}
                   for a in manifest["attempts"]):
                print("Pulse minute limit reached for Niké")
            continue
        folder = path.parent if vendor_book else temp/(code+"-fortuna-sk-"+manifest["local_day"])
        receipts = [folder/"board.json", *sorted(folder.glob("results*.json"))]
        cutoff = timestamp()
        other = roots["czech" if code=="elite" else "elite"]
        try:
            report,today,score = publish(roots[code],receipts,cutoff,manifest.get("targets",[]),code,count(other)+ttbt_nike.count_picks(roots["elite"],now.date()),board_only=code=="elite")
        except ValueError as exc:
            print(code,str(exc))
            failures.append(code)
            continue
        _,fixtures,_ = normalize(receipts,code,cutoff)
        if code=="elite":
            try:
                from ttbt_counts import observe
                from ttbt_elite_live import link
                cards = load(roots["elite"]/"official.json")
                links = link(cards, fixtures, cutoff)
                observe("Fortuna", load(path)["body"]["events"], cutoff, cards,
                        fixtures, links, None, sum(bool(r.get("official")) for r in report["board"]),
                        sum(bool(f[6] and f[7]) for f in fixtures), root=roots["elite"])
            except Exception:
                pass
            capture_shadow(roots["elite"],failures,fixtures=fixtures)
        feed = preview(today,fixtures,cutoff,league)
        write_once(temp/("daily.json" if code=="czech" else "elite.json"),feed)
        summary[code] = {"counts":report["audit"]["counts"],"top_today":len(today),
                         "visible":len(feed["top"]),"history":report["history_count"],
                         "linked":sum(bool(r.get("official")) for r in report["board"])}
        summary[code]["totals_markets"] = sum(len(r.get("totals_markets",[])) for r in report["board"])
        counts = report["audit"]["counts"]
        # Fortuna often lists only matches that have already started. That is not a fault.
        idle = code=="elite" and counts.get("cards_seen") and counts["cards_seen"]==counts.get("already_started")
        if not counts["normalized_paired_prices"] and not idle or score["overdue"]:
            failures.append(code)
        if code=="elite" and not idle and not summary[code]["linked"]:
            failures.append("official-link")
        if any(a.get("x-ratelimit-remaining")=="0" and a.get("x-ratelimit-reset") not in {"0","1"}
               for a in manifest["attempts"]):
            failures.append("rate-limit")
            break
    (roots["elite"]/"nike-score.json").write_text(json.dumps(ttbt_nike.evaluate(roots["elite"]),indent=2),encoding="utf8")
    summary["calls"] = calls+int(client is not None and client.used)    # Tipsport follows separately
    summary["failures"] = failures
    write_once(temp/"summary.json",summary)
    print(summary)
    if failures or (not follow and slot.endswith('-3') and not ttbt_nike.count_picks(roots["elite"],now.date()) and not any(count(r) for r in roots.values())):
        (temp/"unhealthy").touch()


if __name__ == "__main__":
    root,temp = Path("state"),Path("capture")
    slot,book = os.environ["SLOT"],os.environ["BOOK"]
    scope = None
    if book == 'nike' and '-follow-' not in slot:
        from ttbt_issue_guard import daily_price_scope
        scope = daily_price_scope(root/'elite',temp,timestamp())
        if not scope:
            with (temp/'spent').open('x') as spent:
                spent.write('nike 0\n')
            raise SystemExit(0)
    run(root,temp,slot,book,scope=scope)
