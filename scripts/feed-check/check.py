"""One-off read-only check of TT Elite feeds against the official cards. Prints counts only, stores nothing.

One key per provider, fixed request caps, no retry; a refusal or a low balance ends that provider.
"""
import collections, datetime as dt, json, os, re, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request
from pathlib import Path
UTC = dt.timezone.utc
CAP = dict(TTD=8, DSA=8, TTA=6, SM=8, MS=2)
KEEP = dict(TTD=50, DSA=20, TTA=20, SM=50, MS=5)
SECRET = dict(TTD="TTD", DSA="DSA", TTA="TTA", SM="RAPIDAPI_KEY", MS="RAPIDAPI_KEY")
SM, MS = "table-tennis-micro.p.rapidapi.com", "table-tennis-api-live-scores-stats-odds-predictions.p.rapidapi.com"


class Stop(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Api:
    def __init__(self, name):
        self.name, self.key, self.calls, self.left = name, os.environ.get(SECRET[name], "").strip(), 0, None
        if not self.key:
            raise Stop("key missing in this repository")
        self.op = urllib.request.build_opener(NoRedirect())

    def get(self, url, **query):
        if self.calls >= CAP[self.name]:
            raise Stop("own request cap")
        if self.left is not None and self.left < KEEP[self.name]:
            raise Stop(f"balance {self.left}")
        if self.calls:
            time.sleep(11 if self.name == "SM" else 6.5)
        self.calls += 1
        head = {"Accept": "application/json", "User-Agent": "BlinQ-TTBT/1.0"}
        if self.name in ("SM", "MS"):
            head.update({"X-RapidAPI-Key": self.key, "X-RapidAPI-Host": SM if self.name == "SM" else MS})
        elif self.name == "TTA":
            head["Authorization"] = "Bearer "+self.key
        else:
            head["X-API-Key"] = self.key
        full = url+("?"+urllib.parse.urlencode(query, safe=".*,()") if query else "")
        try:
            with self.op.open(urllib.request.Request(full, headers=head), timeout=40) as r:
                raw, h = r.read(9_000_000), r.headers
        except urllib.error.HTTPError as e:
            code = re.findall(rb'"(?:code|error)"\s*:\s*"([a-z_]{3,30})"', e.read(600))
            raise Stop(f"HTTP {e.code} {code[0].decode() if code else ''}".strip()) from None
        except (OSError, ValueError) as e:
            raise Stop(type(e).__name__) from None
        for k in ("x-ratelimit-requests-remaining", "X-Quota-Remaining"):
            if (h.get(k) or "").isdigit():
                self.left = int(h[k])
        if (h.get("X-Quota-Day") or "").isdigit() and (h.get("X-Quota-Used") or "").isdigit():
            self.left = int(h["X-Quota-Day"])-int(h["X-Quota-Used"])
        try:
            return json.loads(raw)
        except ValueError:
            raise Stop("not JSON") from None


def words(name):
    name = unicodedata.normalize("NFKD", str(name).replace("ł", "l").replace("Ł", "L")).encode("ascii", "ignore").decode().lower()
    return re.findall("[a-z]+", name)


def same(a, b):
    a, b = words(a), words(b)

    def short(x, y):
        full = [t for t in x if len(t) > 1]
        return bool(full) and all(t in y for t in full) and all(
            any(u.startswith(i) and u not in full for u in y) for i in x if len(i) == 1)
    return sorted(a) == sorted(b) or short(a, b) or short(b, a)


def when(v):
    if isinstance(v, (int, float)):
        return dt.datetime.fromtimestamp(v, UTC)
    t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def compare(label, rows, cards, lo, hi, calls):
    """rows: (start, home, away, finished, sets_home, sets_away, has_set_points)"""
    inside = [r for r in rows if lo <= r[0] < hi]
    official = {k: c for k, c in cards.items() if lo <= dt.datetime.fromisoformat(c[1]) < hi}
    c, used = collections.Counter(), set()
    for t, h, a, fin, x, y, pts in inside:
        best = None
        for k, o in cards.items():
            gap = abs((dt.datetime.fromisoformat(o[1])-t).total_seconds())
            if gap > 3600 or k in used:
                continue
            flip = same(h, o[3]) and same(a, o[2])
            if (flip or same(h, o[2]) and same(a, o[3])) and (best is None or gap < best[0]):
                best = gap, k, flip
        if not best:
            c["not_in_official"] += 1
            continue
        used.add(best[1])
        o = cards[best[1]]
        c["matched"] += 1
        c["same_minute"] += best[0] == 0
        if fin and o[7] == "final":
            c["same_score" if ([y, x] if best[2] else [x, y]) == o[4:6] else "different_score"] += 1
            c["with_set_points"] += bool(pts)
    print(json.dumps(dict(feed=label, window=[lo.isoformat()[:16], hi.isoformat()[:16]], feed_rows=len(inside),
                          feed_finished=sum(r[3] for r in inside), official=len(official),
                          official_found=len(used & official.keys()), requests_so_far=calls, **c)), flush=True)


def ttd(cards, now):
    api = Api("TTD")
    base = "https://api.tt-lossbeater.com/v1/matches"
    today = (now-dt.timedelta(hours=6)).date()
    first = None
    for shift in (-1, 0, 1):
        day = today+dt.timedelta(days=shift)
        d = api.get(base, day=day.isoformat(), league="elite", per_page=500)["data"]["matches"]
        lo = dt.datetime(day.year, day.month, day.day, 6, tzinfo=UTC)
        rows = [(when(m["kickoff"]), m["home_name"], m["away_name"], m["status"] == "finished", m["sets_home"], m["sets_away"],
                 bool(m.get("sets"))) for m in d if not m.get("duplicate_of")]
        print("TTD states", day, dict(collections.Counter(m["status"] for m in d)), "full names",
              sum(min(map(len, words(m["home_name"])+words(m["away_name"])), default=0) > 1 for m in d))
        compare("tabletennisdata", rows, cards, lo, lo+dt.timedelta(days=1), api.calls)
        ahead = sorted((when(m["kickoff"]), m["id"]) for m in d if m["status"] == "scheduled" and when(m["kickoff"]) > now)
        first = first or (ahead[0][1] if ahead else None)
    if first:
        o = api.get(base+"/"+urllib.parse.quote(str(first), safe=":")+"/odds")["data"]
        print("TTD bookmakers for the next match", sorted({str(b.get("book"))[:30] for b in o.get("books", [])}))


def dsa(cards, now):
    api = Api("DSA")
    day, rows, leagues = now.date()-dt.timedelta(days=1), [], collections.Counter()
    page = 1
    while page:
        p = api.get("https://api.datasportapi.com/v1/table-tennis/results", date=day.isoformat(), discipline="MS", page=page, per_page=50)
        for m in p["data"]:
            leagues[str(m.get("league"))[:40]] += 1
            if m.get("league") == "TT Elite Series" and m.get("start_time"):
                s = {x["side"]: x["name"] for x in m["sides"]}
                rows.append((when(m["start_time"]), s["a"], s["b"], m["status"] == "finished", (m.get("score") or {}).get("a"),
                             (m.get("score") or {}).get("b"), bool(m.get("games"))))
        if page == 1:
            print("DSA all leagues, total rows", p["meta"].get("total"), "balance", api.left)
        page = p["meta"].get("next_page")
        if api.calls >= CAP["DSA"]:
            break
    print("DSA leagues seen", dict(leagues))
    lo = dt.datetime(day.year, day.month, day.day, tzinfo=UTC)
    compare("datasportapi", rows, cards, lo, lo+dt.timedelta(days=1), api.calls)


def tta(cards, now):
    api = Api("TTA")
    day = now.date()-dt.timedelta(days=1)
    p = api.get("https://api.tabletennisapi.com/v1/matches", date=day.isoformat(), league="tt-elite-series", page=1, per_page=50)
    print("TTA TT Elite yesterday total", p["meta"].get("total"), "with set points on page 1",
          sum(bool(m.get("games")) for m in p["data"]), "balance", api.left)


def sm(cards, now):
    api = Api("SM")
    found = api.get(f"https://{SM}/leagues", name="like.*Elite*", limit=50)
    elite = [x for x in found if "tt elite" in str(x.get("name")).lower()]
    print("Sportmicro leagues with Elite", [str(x.get("name"))[:40] for x in found][:10], "balance", api.left)
    if len(elite) != 1:
        raise Stop(f"TT Elite leagues found: {len(elite)}")
    for shift, pages in ((0, 5), (-1, 2)):
        day, rows, offset = now.date()+dt.timedelta(days=shift), [], 0
        lo = dt.datetime(day.year, day.month, day.day, tzinfo=UTC)
        hi = lo+dt.timedelta(days=1)
        full = False
        for _ in range(pages):
            p = api.get(f"https://{SM}/matches", **{"league_id": f"eq.{elite[0]['id']}", "and": f"(start_time.gte.{lo.date()},start_time.lt.{hi.date()})",
                                                   "order": "start_time.asc", "offset": offset, "limit": 50})
            for m in p:
                h, a = m.get("home_team_score") or {}, m.get("away_team_score") or {}
                rows.append((when(m["start_time"]), m.get("home_team_name"), m.get("away_team_name"), m.get("status_type") == "finished",
                             h.get("current"), a.get("current"), h.get("period1") is not None))
            offset += 50
            if len(p) < 50:
                full = True
                break
        if not full and rows:
            hi = max(r[0] for r in rows)
        print("Sportmicro complete" if full else "Sportmicro first pages only", "balance", api.left)
        compare("sportmicro", rows, cards, lo, hi, api.calls)


def ms(cards, now):
    api = Api("MS")
    for day in (now.date(), now.date()+dt.timedelta(days=1)):
        p = api.get(f"https://{MS}/msdata/v1/table_tennis/unique-tournament/57948020/scheduled-events/{day}")
        ev = p.get("events") or p.get("items") or []
        rows = [(when(m["startTimestamp"]), m["homeTeam"]["name"], m["awayTeam"]["name"],
                 (m["status"].get("type") if isinstance(m["status"], dict) else m["status"]) == "finished",
                 (m.get("homeScore") or {}).get("current"), (m.get("awayScore") or {}).get("current"),
                 (m.get("homeScore") or {}).get("period1") is not None) for m in ev]
        lo = dt.datetime(day.year, day.month, day.day, tzinfo=UTC)
        print("Matchstat schedule route, more pages:", p.get("hasMore", p.get("hasNextPage")), "balance", api.left)
        compare("matchstat schedule", rows, cards, lo, lo+dt.timedelta(days=1), api.calls)


if __name__ == "__main__":
    cards = json.loads(Path(sys.argv[2]).read_bytes()) if len(sys.argv) > 2 else {}
    name = sys.argv[1]
    if name == "SELFTEST":
        now = dt.datetime(2026, 12, 29, tzinfo=UTC)
        cards = {"x:1": ["x:1", "2026-12-29T10:00:00+00:00", "Jan Nowák", "Petr Žák", 3, 1, "TT Elite Series", "final"]}
        assert same("Nowak J.", "Jan Nowák") and not same("Nowak P.", "Jan Nowák")
        compare("self", [(now+dt.timedelta(hours=10), "Zak P.", "Nowak J.", True, 1, 3, True)], cards, now, now+dt.timedelta(days=1), 0)
        sys.exit()
    try:
        dict(TTD=ttd, DSA=dsa, TTA=tta, SM=sm, MS=ms)[name](cards, dt.datetime.now(UTC))
    except Stop as e:
        print(name, "stopped:", e)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
        print(name, "unexpected answer shape:", type(e).__name__, str(e)[:40] if isinstance(e, KeyError) else "")
