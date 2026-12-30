"""Does an hourly read start the missing full run, read prices itself, or both?

A full run that keeps failing must not hold back every price read of the slot. After its first failure the
hourly read goes on by itself, and the full run gets a new try once its last failure is two hours old.
"""
import json
import sys
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo

LOCAL = ZoneInfo('Europe/Bratislava')
RETRY = timedelta(hours=2)


def decide(runs,now):
    """`runs`: full runs as GitHub lists them. Returns (start the full run, read prices here)."""
    local = now.astimezone(LOCAL)
    slot = local.replace(hour=local.hour//6*6,minute=0,second=0,microsecond=0)
    when = lambda text:datetime.fromisoformat(text.replace('Z','+00:00'))
    here = [r for r in runs if when(r['created_at'])>=slot]
    if not here:
        return True,False
    if any(r['status']!='completed' for r in here):
        return False,True
    return now-max(when(r['updated_at']) for r in here)>=RETRY,True


if __name__=='__main__':
    start,read = decide(json.load(sys.stdin)['workflow_runs'],datetime.now(timezone.utc))
    print(('start ' if start else '')+('read' if read else ''))
