"""Fixtures between groups of players that rarely meet. V3 ratings are not comparable across them."""
from collections import defaultdict
from datetime import timedelta
from ttbt import parse_time
from ttbt_ledger import load
from ttbt_rich_import import NAME
from ttbt_v2 import finals

WINDOW = timedelta(days=45)
SHARED = .30


def unlinked(root,forecasts,cards,now):
    """Upcoming fixtures whose players have not met in 45 days and share few opponents.

    Only results received by now from UTC days before the fixture count.
    """
    ahead = {i:p for i,p in forecasts.items() if parse_time(p['start'])>now}
    if not ahead:
        return set()
    # The same match may be in both sources, which does not change a set of opponents.
    played = defaultdict(list)
    for source in (load(root/NAME/'history.json')['cards'],cards):
        for m in finals(source,now):
            played[m.a].append((m.day,m.b))
            played[m.b].append((m.day,m.a))
    found = set()
    for i,p in ahead.items():
        day = parse_time(p['start']).date()
        a,b = [{o for d,o in played[x] if day-WINDOW<=d<day} for x in p['ids']]
        if p['ids'][1] not in a and len(a&b)<SHARED*max(1,min(len(a),len(b))):
            found.add(i)
    return found
