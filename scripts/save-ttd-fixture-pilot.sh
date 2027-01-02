#!/usr/bin/env bash
# Exact private CAS and remote readback; no force, rebase or retry.
set +x
set -eu -o pipefail
[[ "${DATA_REPO:-}" == BackstageTalks/TTBT ]]
[[ "${GITHUB_REPOSITORY:-}" == BackstageTalks/TTBT2 ]]
[[ "${GITHUB_REF:-}" == refs/heads/main ]]
[[ "${GITHUB_EVENT_NAME:-}" == workflow_dispatch ]]
[[ "${GITHUB_RUN_ATTEMPT:-}" == 1 ]]
[[ "${SPORT_SPLIT_ENABLED:-}" == on ]]
[[ "${TTBT_TTD_FIXTURE_PILOT_ENABLED:-}" == on ]]
[[ "${CLAIM_DIR:-}" =~ ^research/specialist-sources/TTD/[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]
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
    [[ "${CLAIM_COMMIT:-}" == "$base" ]]
    git cat-file -e "HEAD:$receipt"
    git diff --quiet HEAD -- "$receipt"
    for filename in manifest.json snapshot.json; do
      path="$CLAIM_DIR/$filename"
      [[ -f "$path" && ! -L "$path" ]]
      if git cat-file -e "HEAD:$path" 2>/dev/null; then exit 2; fi
      git add -- "$path"
    done
    [[ "$(git diff --cached --name-only)" == "$(printf '%s\n' "$CLAIM_DIR/manifest.json" "$CLAIM_DIR/snapshot.json")" ]]
    ;;
  *) exit 2 ;;
esac
test -z "$(git diff --name-only)"
test -z "$(git ls-files --others --exclude-standard)"
git diff --cached --quiet && exit 1
git commit -m "Archive bounded TTD fixture research"
head=$(git rev-parse HEAD)
bash ../scripts/private-git.sh push origin HEAD:ttbt-state
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
[[ "$(git rev-parse FETCH_HEAD)" == "$head" ]]
