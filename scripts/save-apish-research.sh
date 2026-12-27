#!/usr/bin/env bash
# Called only from the console guard. No retries, no force push, no rebase.
set -eu -o pipefail
[[ "${DATA_REPO:-}" == BackstageTalks/TTBT ]]
[[ "${TTBT_ASH_RESEARCH_ENABLED:-}" == on ]]
[[ "${GITHUB_EVENT_NAME:-}" == workflow_dispatch ]]
cd state
receipt=elite/apish/research/2026-12-24--26.json
base=$(git rev-parse HEAD)
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
[[ "$(git rev-parse FETCH_HEAD)" == "$base" ]]
test -f "$receipt" && ! test -L "$receipt"
case "${1:-}" in
  reserve)
    ! git cat-file -e "HEAD:$receipt" 2>/dev/null
    git add -- "$receipt"
    ;;
  complete)
    git cat-file -e "HEAD:$receipt"
    git add -- "$receipt"
    for day in 2026-12-24 2026-12-25 2026-12-26; do
      path=elite/apish/days/$day.json.gz
      if git cat-file -e "HEAD:$path" 2>/dev/null; then
        git diff --quiet HEAD -- "$path"
      elif test -f "$path" && ! test -L "$path"; then
        git add -- "$path"
      fi
    done
    ;;
  *) exit 2 ;;
esac
test -z "$(git diff --name-only)"
while IFS= read -r name; do
  case "$name" in
    "$receipt"|elite/apish/days/2026-12-24.json.gz|elite/apish/days/2026-12-25.json.gz|elite/apish/days/2026-12-26.json.gz) ;;
    *) exit 2 ;;
  esac
done < <(git diff --cached --name-only)
git diff --cached --quiet && exit 1
git commit -m "API.SH historical archive receipt"
head=$(git rev-parse HEAD)
bash ../scripts/private-git.sh push origin HEAD:ttbt-state
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
[[ "$(git rev-parse FETCH_HEAD)" == "$head" ]]
