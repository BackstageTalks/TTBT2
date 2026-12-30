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
    if not isinstance(runs, list):
        return False,False
    failed = []
    busy = False
    try:
        for r in runs:
            created, updated = when(r['created_at']), when(r['updated_at'])
            status, conclusion = r['status'], r['conclusion']
            if not created <= updated <= now:
                return False,False
            if created < slot:
                continue
            if status == 'completed' and conclusion == 'failure':
                failed.append(updated)
            elif status in ('queued','in_progress','pending','waiting','requested') and conclusion is None:
                busy = True
            else:
                return False,False
    except (TypeError, KeyError, ValueError, AttributeError):
        return False,False
    if not failed:
        return not busy,False
    return not busy and now-max(failed)>=RETRY,True


if __name__=='__main__':
    try:
        start,read = decide(json.load(sys.stdin)['workflow_runs'],datetime.now(timezone.utc))
    except (ValueError, KeyError, TypeError):
        sys.exit(1)
    print(('start ' if start else '')+('read' if read else ''))
