#!/usr/bin/env bash
# Strict private CAS: no force, rebase or retry. Never stage original archive or TDB.
set -eu -o pipefail
[[ "${DATA_REPO:-}" == BackstageTalks/TTBT && "${SPORT_SPLIT_ENABLED:-}" == on && "${TTBT_ASH_IDENTITY_PILOT_ENABLED:-}" == on && "${GITHUB_EVENT_NAME:-}" == workflow_dispatch && "${GITHUB_REPOSITORY:-}" == BackstageTalks/TTBT2 && "${GITHUB_REF:-}" == refs/heads/main && "${GITHUB_RUN_ATTEMPT:-}" == 1 ]]
cd state
prefix=research/apish-identity-pilot/v1/2026Q3-3days
receipt=$prefix/reservation.json
result=$prefix/source-proof.json
base=$(git rev-parse HEAD)
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
[[ "$(git rev-parse FETCH_HEAD)" == "$base" ]]
test -f "$receipt" && ! test -L "$receipt"
case "${1:-}" in
  reserve)
    ! git cat-file -e "HEAD:$receipt" 2>/dev/null
    ! git cat-file -e "HEAD:$result" 2>/dev/null
    ! test -e "$result"
    git add -- "$receipt" ;;
  complete)
    git cat-file -e "HEAD:$receipt"
    ! git cat-file -e "HEAD:$result" 2>/dev/null
    git add -- "$receipt"
    if test -f "$result" && ! test -L "$result"; then git add -- "$result"; fi ;;
  *) exit 2 ;;
esac
test -z "$(git diff --name-only)"
while IFS= read -r name; do
  case "$name" in "$receipt"|"$result") ;; *) exit 2 ;; esac
done < <(git diff --cached --name-only)
git diff --cached --quiet && exit 1
git commit -m 'API.SH isolated identity proof receipt'
head=$(git rev-parse HEAD)
bash ../scripts/private-git.sh push origin HEAD:ttbt-state
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
[[ "$(git rev-parse FETCH_HEAD)" == "$head" ]]
