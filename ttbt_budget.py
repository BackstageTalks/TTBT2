"""Hard monthly stop of each free Pulse key, counted from pushed reservations.

Every bookmaker has its own key (ttbt_keys.KEYS) and its own 500 requests a month.
"""
import json
import sys
from pathlib import Path

LIMIT = 500   # requests a month of one key
RUN = 2       # one request, it may need its one retry
UNKNOWN = 6   # an old claim without its count may be a run of three bookmakers


def spent(claims, month, book):
    """Claims from before the split name no bookmaker, so they count against every key."""
    total = 0
    for path in claims.iterdir():
        name = path.name
        if not name.startswith(month+'-') or name.endswith(('.calls','.unused','.backup')):
            continue
        actual = claims/(name+'.calls')
        row = json.loads(actual.read_text()) if actual.exists() else dict(calls=UNKNOWN)
        if row.get('book',book)==book:
            total += row['calls']
    return total


def save(claims, slot, book, calls):
    (claims/(slot+'.calls')).write_text(json.dumps(dict(slot=slot,book=book,calls=calls)))


def record(claims, slot, book, log):
    """Replace the reservation with the actual spend, only when the bookmaker reported it."""
    rows = [line.split() for line in log.read_text().splitlines()] if log.exists() else []
    if not rows or {name for name,_ in rows}!={book}:
        return False
    save(claims,slot,book,sum(int(n) for _,n in rows))
    return True


def ahead_of_pace(used, slot):
    from datetime import date
    from calendar import monthrange
    day = date.fromisoformat(slot[:10])
    return used * monthrange(day.year, day.month)[1] > LIMIT * day.day


def allowed(claims, slot, book):
    return spent(claims,slot[:7],book)+RUN<=LIMIT


if __name__=='__main__':
    from ttbt_keys import KEYS
    folder,slot,book = Path(sys.argv[1]),sys.argv[2],sys.argv[3]
    if book not in KEYS:
        raise SystemExit('unknown bookmaker')
    if sys.argv[4:5]==['--record']:
        print('Actual spend saved',record(folder,slot,book,Path(sys.argv[5])))
        sys.exit(0)
    print('Pulse month',slot[:7],book,spent(folder,slot[:7],book),'of',LIMIT,file=sys.stderr)
    if ahead_of_pace(spent(folder,slot[:7],book) + RUN, slot):
        print("::warning::Pulse reservation ahead of monthly pace for this account", file=sys.stderr)
    if not allowed(folder,slot,book):
        sys.exit(3)
    if sys.argv[4:5]==['--reserve']:
        save(folder,slot,book,RUN)    # stays if the run dies before it reports its spend
