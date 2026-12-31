"""Offline morning calibration of issued rows, separated by league, month and rule."""
import json
import math
from collections import defaultdict, Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import re
import sys

LOCAL = ZoneInfo("Europe/Bratislava")


def summarize(data):
    groups = defaultdict(list)
    skipped = Counter()
    daily = data["daily150"]
    for section, rows in (("top", (daily.get("all") or daily["5"])["items"]),
                          ("locks", data["winners"]["items"]), ("league", data.get("leagues", []))):
        for row in rows:
            at = datetime.fromisoformat(row["issued" if section == "league" else "frozen"])
            start = datetime.fromisoformat(row["start"])
            if not at.tzinfo or not start.tzinfo or at >= start:
                skipped["invalid_time"] += 1
                continue
            local = at.astimezone(LOCAL)
            if not 330 <= 60*local.hour + local.minute < 720:
                skipped["outside_morning"] += 1
                continue
            status = row.get("status")
            if section == "league":
                score = row.get("score")
                if not row.get("excluded") and score and len(score) == 2 and max(score) == 3 and min(score) in range(3):
                    status = "won" if score[row["side"]] == 3 else "lost"
            if status not in ("won", "lost"):
                skipped["not_graded"] += 1
                continue
            league = row.get("league") if section == "league" else "Elite"
            if league not in ("TT Cup", "Czech Liga Pro", "Elite"):
                skipped["unknown_league"] += 1
                continue
            tag = row.get("rule" if section == "top" else "model") or "unlabelled"
            if not re.fullmatch(r"(?:p[0-9]+-m[0-9]+-o[0-9]+(?:-[a-z0-9]+)*|elite-v[0-9]+-[0-9]+)", tag):
                tag = "unlabelled"
            p = row["probability"]
            if type(p) not in (int,float) or not 0 < p < 1:
                skipped["invalid_probability"] += 1
                continue
            groups[f"{local:%Y-%m}/{league}/{section}/{tag}"].append((p, int(status == "won")))
    result = {}
    for key, values in groups.items():
        n = len(values)
        result[key] = dict(n=n, prediction=sum(p for p,y in values)/n, hit=sum(y for p,y in values)/n,
                           brier=sum((p-y)**2 for p,y in values)/n,
                           log_loss=-sum(math.log(p if y else 1-p) for p,y in values)/n)
    return dict(groups=result, skipped=skipped)


if __name__ == "__main__":
    print(json.dumps(summarize(json.loads(Path(sys.argv[1]).read_bytes())), sort_keys=True))
