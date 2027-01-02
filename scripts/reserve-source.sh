#!/usr/bin/env bash
# Run only in existing serialized live job, before data step; no provider network here.
set +x
set -eu -o pipefail
source="${1:?missing source}"
case "$source" in mov|apish|ttd) ;; *) exit 2 ;; esac
test "${TTBT_SOURCE_RESERVATIONS_ENABLED:-}" = on
cd state
test -z "$(git status --porcelain)"
base="$(git rev-parse HEAD)"
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
test "$(git rev-parse FETCH_HEAD)" = "$base"
cd ..
python3 ttbt_source_consumers.py "$source"
cd state
claim="research/tt-result-orchestration/v1/consumer-claims/$source-$GITHUB_RUN_ID.json"
ledger="research/tt-result-orchestration/v1/consumer-ledger.json"
test -f "$claim" || exit 0
git add "$claim" "$ledger"
test "$(git diff --cached --name-only | LC_ALL=C sort)" = "$(printf '%s\n' "$claim" "$ledger" | LC_ALL=C sort)"
git commit -m "Reserve bounded TT source calls"
head="$(git rev-parse HEAD)"
bash ../scripts/private-git.sh push origin HEAD:ttbt-state
bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
test "$(git rev-parse FETCH_HEAD)" = "$head"
git show "FETCH_HEAD:$claim" | cmp - "$claim"
git show "FETCH_HEAD:$ledger" | cmp - "$ledger"
printf 'TT_SOURCE_VERIFIED_%s=%s\n' "${source^^}" "$GITHUB_RUN_ID" >> "$GITHUB_ENV"
