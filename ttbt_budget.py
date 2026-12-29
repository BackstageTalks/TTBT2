"""Hard monthly stop of the paid Pulse plan, counted from pushed reservations.

BlinQ tennis spends from the same 30,000 with its own count, about 1,000 a month.
"""
import json
import sys
from pathlib import Path

LIMIT = 30_000
BOOKS = 1     # one selected bookmaker per dispatch (ttbt_keys.chosen)
RUN = 2*BOOKS # it may need its one retry
UNKNOWN = 6   # a claim without its count may be an older run of three bookmakers


def spent(claims, month):
    total = 0
    for path in claims.iterdir():
        name = path.name
        if not name.startswith(month+'-') or name.endswith(('.calls','.unused','.backup')):
            continue
        actual = claims/(name+'.calls')
        total += json.loads(actual.read_text())['calls'] if actual.exists() else UNKNOWN
    return total


def record(claims, slot, log):
    """Save the actual spend, only when the bookmaker reported it."""
    rows = [line.split() for line in log.read_text().splitlines()] if log.exists() else []
    if len({book for book,_ in rows})<BOOKS:
        return False
    (claims/(slot+'.calls')).write_text(json.dumps(dict(slot=slot,calls=sum(int(n) for _,n in rows))))
    return True


def allowed(claims, slot):
    return spent(claims,slot[:7])+RUN<=LIMIT


if __name__=='__main__':
    folder,slot = Path(sys.argv[1]),sys.argv[2]
    if sys.argv[3:4]==['--record']:
        print('Actual spend saved',record(folder,slot,Path(sys.argv[4])))
        sys.exit(0)
    print('Pulse month',slot[:7],spent(folder,slot[:7]),'of',LIMIT,file=sys.stderr)
    sys.exit(0 if allowed(folder,slot) else 3)
