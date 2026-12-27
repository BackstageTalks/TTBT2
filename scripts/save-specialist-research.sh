#!/usr/bin/env bash
# Called only from the console guard. No force push, rebase or retry.
set +x
set -eu -o pipefail
[[ "${DATA_REPO:-}" == BackstageTalks/TTBT ]]
[[ "${GITHUB_REPOSITORY:-}" == BackstageTalks/TTBT2 ]]
[[ "${GITHUB_REF:-}" == refs/heads/main ]]
[[ "${GITHUB_EVENT_NAME:-}" == workflow_dispatch ]]
[[ "${GITHUB_RUN_ATTEMPT:-}" == 1 ]]
[[ "${SPORT_SPLIT_ENABLED:-}" == on ]]
[[ "${TTBT_SPECIALIST_RESEARCH_ENABLED:-}" == on ]]
[[ "${SOURCE:-}" =~ ^(TTD|DSA|TTA)$ ]]
[[ "${CLAIM_DIR:-}" =~ ^research/specialist-sources/$SOURCE/[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]
cd state
base=$(git rev-parse HEAD)
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
[[ "$(git rev-parse FETCH_HEAD)" == "$base" ]]
test -z "$(git diff --cached --name-only)"
test -z "$(git diff --name-only)"
receipt="$CLAIM_DIR/reservation.json"
[[ -f "$receipt" && ! -L "$receipt" ]]
case "${1:-}" in
  reserve)
    if git cat-file -e "HEAD:$receipt" 2>/dev/null; then exit 2; fi
    git add -- "$receipt"
    [[ "$(git diff --cached --name-only)" == "$receipt" ]]
    ;;
  complete)
    git cat-file -e "HEAD:$receipt"
    git diff --quiet HEAD -- "$receipt"
    [[ -f "$CLAIM_DIR/manifest.json" && ! -L "$CLAIM_DIR/manifest.json" ]]
    if git cat-file -e "HEAD:$CLAIM_DIR/manifest.json" 2>/dev/null; then exit 2; fi
    git add -- "$CLAIM_DIR"
    while IFS= read -r name; do
      [[ "$name" =~ ^$CLAIM_DIR/(manifest\.json|page-(all|czech|setka|ttcup|elite)-[0-9]{3}\.json)$ ]]
      if git cat-file -e "HEAD:$name" 2>/dev/null; then exit 2; fi
    done < <(git diff --cached --name-only)
    ;;
  *) exit 2 ;;
esac
test -z "$(git diff --name-only)"
git diff --cached --quiet && exit 1
git commit -m "Archive bounded specialist TT source"
head=$(git rev-parse HEAD)
bash ../scripts/private-git.sh push origin HEAD:ttbt-state
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
[[ "$(git rev-parse FETCH_HEAD)" == "$head" ]]
