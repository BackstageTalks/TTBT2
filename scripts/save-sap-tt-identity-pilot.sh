#!/usr/bin/env bash
# Strict private CAS, no force/rebase/retry. All attempts remain reserved.
set -eu -o pipefail
[[ "${DATA_REPO:-}" == BackstageTalks/TTBT && "${SPORT_SPLIT_ENABLED:-}" == on && "${GITHUB_EVENT_NAME:-}" == workflow_dispatch && "${GITHUB_REPOSITORY:-}" == BackstageTalks/TTBT2 && "${GITHUB_REF:-}" == refs/heads/main && "${GITHUB_RUN_ATTEMPT:-}" == 1 && "${SAP_FREE_NO_TOPUP_CONFIRMED:-}" == true && "${SAP_APPROVED_SHA:-}" == "${GITHUB_SHA:-}" && "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]]
cd sap-state
case "${SAP_PILOT_APPROVAL:-}" in
  'SAP TT V2 19 ATTEMPTS')
    [[ "${TTBT_SAP_IDENTITY_PILOT_ENABLED:-}" == on ]]
    prefix=research/sap-tt/v1/identity-pilot-2026q3
    result=$prefix/source-proof.json
    cap=19
    candidate="" ;;
  'SAP TT ELITE 2026-10-18 THREE ATTEMPTS')
    [[ "${TTBT_SAP_ELITE_GAP_ENABLED:-}" == on && "${SAP_NO_PRIOR_OCT18_CONFIRMED:-}" == true ]]
    prefix=research/sap-tt/v1/elite-gap-20261018
    result=$prefix/aggregate-proof.json
    cap=3
    candidate=$prefix/candidate-proof.json ;;
  *) exit 2 ;;
esac
receipt=$prefix/reservation.json
[[ -f "$receipt" && ! -L "$receipt" ]]
day=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["reserved_day"])' "$receipt")
[[ "$day" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]
quota=research/sap-tt/v1/quota/$day.json
[[ -f "$quota" && ! -L "$quota" ]]
base=$(git rev-parse HEAD)
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/sap-tt-research
[[ "$(git rev-parse FETCH_HEAD)" == "$base" ]]
git diff --cached --quiet
mode="${1:-}"
# Do not operate on a dirty private checkout except the exact intended new files.
while IFS= read -r -d '' name; do
  case "$mode:$name" in
    "reserve:$receipt"|"reserve:$quota"|"complete:$result") ;;
    "complete:$candidate") [[ -n "$candidate" ]] ;;
    *) exit 2 ;;
  esac
done < <(git ls-files --others -z)
case "$mode" in
  reserve)
    ! git cat-file -e "HEAD:$receipt" 2>/dev/null || exit 2
    ! git cat-file -e "HEAD:$quota" 2>/dev/null || exit 2
    ! git cat-file -e "HEAD:$result" 2>/dev/null || exit 2
    [[ ! -e "$result" && ! -L "$result" ]]
    if [[ -n "$candidate" ]]; then
      ! git cat-file -e "HEAD:$candidate" 2>/dev/null || exit 2
      [[ ! -e "$candidate" && ! -L "$candidate" ]]
    fi
    git add -- "$receipt" "$quota" ;;
  verify)
    git diff --quiet
    git cat-file -e "HEAD:$receipt"
    git cat-file -e "HEAD:$quota"
    ! git cat-file -e "HEAD:$result" 2>/dev/null || exit 2
    [[ ! -e "$result" && ! -L "$result" ]]
    if [[ -n "$candidate" ]]; then
      ! git cat-file -e "HEAD:$candidate" 2>/dev/null || exit 2
      [[ ! -e "$candidate" && ! -L "$candidate" ]]
    fi
    cmp <(git show "HEAD:$receipt") "$receipt"
    cmp <(git show "HEAD:$quota") "$quota"
    exit 0 ;;
  complete)
    git cat-file -e "HEAD:$receipt"
    git cat-file -e "HEAD:$quota"
    ! git cat-file -e "HEAD:$result" 2>/dev/null || exit 2
    git diff --quiet -- "$quota"
    [[ -f "$result" && ! -L "$result" ]]
    python3 -c 'import json,sys; p=json.load(open(sys.argv[1])); r=json.load(open(sys.argv[2])); assert p["status"] in ("stopped","completed_research") and type(p["attempts"]) is int and 0 <= p["attempts"] <= int(sys.argv[4]) and p["run_id"] == sys.argv[3] and r["canonical_ready"] is False' "$receipt" "$result" "$GITHUB_RUN_ID" "$cap"
    if [[ -n "$candidate" ]]; then
      ! git cat-file -e "HEAD:$candidate" 2>/dev/null || exit 2
      [[ -f "$candidate" && ! -L "$candidate" ]]
      python3 -c 'import json,sys,hashlib; from pathlib import Path; a=Path(sys.argv[1]).read_bytes(); r=json.load(open(sys.argv[2])); p=json.load(open(sys.argv[3])); c=json.loads(a); assert hashlib.sha256(a).hexdigest()==r["candidate_sha256"] and c["canonical_ready"] is False and c["scope"]==r["scope"]=="2026-10-18" and c["baseline_commit"]==r["baseline_commit"]==p["original_commit"] and c["recipe_commit"]==r["recipe_commit"]==sys.argv[4] and c["schema"]=="sap-elite-candidate-v1" and r["schema"]=="sap-elite-aggregate-v2" and c["archive_blob"]==r["archive_blob"]=="ad92c3950e361c8e0dde8ad8c6278672259f0d88" and c["inventory_blob"]==r["inventory_blob"]=="cbf33f1b34bd8138e9fa0c1c91decbbe5336106e" and len(c["rows"])==r["candidate_rows"]==p["candidate_rows"]<=247 and r["candidate_sha256"]==p["candidate_sha256"] and r["status"]==p["status"] and (p["status"]=="completed_research" or not c["rows"])' "$candidate" "$result" "$receipt" "$GITHUB_SHA"
      git add -- "$candidate"
    fi
    git add -- "$receipt" "$result" ;;
  *) exit 2 ;;
esac
test -z "$(git diff --name-only)"
test -z "$(git ls-files --others)"
while IFS= read -r name; do
  case "$name" in "$receipt"|"$quota"|"$result") ;; "$candidate") [[ -n "$candidate" ]] ;; *) exit 2 ;; esac
done < <(git diff --cached --name-only)
git diff --cached --quiet && exit 1
git commit -m 'SAP TT isolated proof reservation/evidence'
head=$(git rev-parse HEAD)
bash ../scripts/private-git.sh push origin HEAD:refs/heads/sap-tt-research
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/sap-tt-research
[[ "$(git rev-parse FETCH_HEAD)" == "$head" ]]
if [[ "$mode" == complete && -n "$candidate" ]]; then
  for path in "$receipt" "$quota" "$result" "$candidate"; do
    cmp <(git show "FETCH_HEAD:$path") "$path"
  done
fi
