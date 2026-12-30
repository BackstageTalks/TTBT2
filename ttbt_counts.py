"""Aggregate diagnostics only. Never return data to selection."""
import json
from datetime import timezone, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile


def persist(root, book, now, counts):
    key = {'Niké SK':'nike', 'Fortuna':'fortuna', 'Tipsport':'tipsport'}[book]
    hour = now.astimezone(timezone.utc).strftime('%Y-%m-%dT%H')
    path = root / 'coverage.json'
    data = json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
    bucket = data.setdefault(hour, {}).setdefault(key, {})
    for field, value in dict(counts, reads=1).items():
        bucket[field] = bucket.get(field, 0) + value
    recent = {k:data[k] for k in sorted(data)[-168:] if k > (
        now.astimezone(timezone.utc) - timedelta(hours=168)).strftime('%Y-%m-%dT%H')}
    with NamedTemporaryFile('w', dir=root, delete=False, encoding='utf8') as f:
        temp = Path(f.name)
        try:
            json.dump(recent, f, sort_keys=True, allow_nan=False)
            f.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def observe(book, events, now, cards, fixtures, links, scope, paired, priced, duplicates=0, root=None):
    try:
        from collections import Counter
        from ttbt_elite_live import build_index, player, plain, parse_time
        starts = [parse_time(r['startTime']) for r in events]
        index, _ = build_index(cards, now)
        uses = Counter(v['official_event'] for v in links.values())
        ambiguous = duplicates
        outside = 0
        for f in fixtures:
            uid = links.get(f[0], {}).get('official_event')
            if len(index[f[3], player(plain(f[4])), player(plain(f[5]))]) > 1 or uses[uid] > 1:
                ambiguous += 1
            elif uid is not None and scope is not None and uid not in scope:
                outside += 1
        counts = dict(cards=len(starts), started=sum(t <= now for t in starts),
                         future=sum(t > now for t in starts), priced=priced,
                         paired=paired, outside_scope=outside, ambiguous=ambiguous)
        if root is not None:
            persist(root, book, now, counts)
        return counts
    except Exception:
        return
