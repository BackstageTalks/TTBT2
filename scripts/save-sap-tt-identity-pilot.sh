#!/usr/bin/env bash
# Strict private CAS, no force/rebase/retry. All attempts remain reserved.
set -eu -o pipefail
[[ "${DATA_REPO:-}" == BackstageTalks/TTBT && "${SPORT_SPLIT_ENABLED:-}" == on && "${TTBT_SAP_IDENTITY_PILOT_ENABLED:-}" == on && "${GITHUB_EVENT_NAME:-}" == workflow_dispatch && "${GITHUB_REPOSITORY:-}" == BackstageTalks/TTBT2 && "${GITHUB_REF:-}" == refs/heads/main && "${GITHUB_RUN_ATTEMPT:-}" == 1 && "${SAP_PILOT_APPROVAL:-}" == 'SAP TT V2 19 ATTEMPTS' && "${SAP_FREE_NO_TOPUP_CONFIRMED:-}" == true && "${SAP_APPROVED_SHA:-}" == "${GITHUB_SHA:-}" && "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]]
cd state
prefix=research/sap-tt/v1/identity-pilot-2026q3
receipt=$prefix/reservation.json
result=$prefix/source-proof.json
test -f "$receipt" && ! test -L "$receipt"
day=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["reserved_day"])' "$receipt")
[[ "$day" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]
quota=research/sap-tt/v1/quota/$day.json
test -f "$quota" && ! test -L "$quota"
base=$(git rev-parse HEAD)
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
[[ "$(git rev-parse FETCH_HEAD)" == "$base" ]]
git diff --cached --quiet
case "${1:-}" in
  reserve)
    ! git cat-file -e "HEAD:$receipt" 2>/dev/null
    ! git cat-file -e "HEAD:$quota" 2>/dev/null
    ! git cat-file -e "HEAD:$result" 2>/dev/null
    ! test -e "$result"
    git add -- "$receipt" "$quota" ;;
  complete)
    git cat-file -e "HEAD:$receipt"
    git cat-file -e "HEAD:$quota"
    ! git cat-file -e "HEAD:$result" 2>/dev/null
    git diff --quiet -- "$quota"
    test -f "$result" && ! test -L "$result"
    python3 -c 'import json,sys; p=json.load(open(sys.argv[1])); r=json.load(open(sys.argv[2])); assert p["status"] in ("stopped","completed_research") and type(p["attempts"]) is int and 0 <= p["attempts"] <= 19 and p["run_id"] == sys.argv[3] and r["canonical_ready"] is False' "$receipt" "$result" "$GITHUB_RUN_ID"
    git add -- "$receipt" "$result" ;;
  *) exit 2 ;;
esac
test -z "$(git diff --name-only)"
while IFS= read -r name; do
  case "$name" in "$receipt"|"$quota"|"$result") ;; *) exit 2 ;; esac
done < <(git diff --cached --name-only)
git diff --cached --quiet && exit 1
git commit -m 'SAP TT isolated proof reservation/evidence'
head=$(git rev-parse HEAD)
bash ../scripts/private-git.sh push origin HEAD:ttbt-state
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
[[ "$(git rev-parse FETCH_HEAD)" == "$head" ]]
