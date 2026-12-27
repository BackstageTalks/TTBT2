#!/usr/bin/env bash
# Fresh state on every run: no fallbacks to empty history, no write to the source repository.
set +x
set -eu -o pipefail
[[ "${GITHUB_REPOSITORY:-}" == BackstageTalks/TTBT2 ]]
[[ "${GITHUB_REF:-}" == refs/heads/main ]]
[[ "${GITHUB_EVENT_NAME:-}" == workflow_dispatch || "${GITHUB_EVENT_NAME:-}" == workflow_run ]]
test ! -e state
if [[ "${1:-}" == models || "${1:-}" == template ]]; then
  [[ "${DATA_MODEL_REF:-}" == 1127d10926bdda5d112a6508a2e29ceec5f63b15 ]]
fi
if [[ "${1:-}" == display ]]; then
  # The display reads only TTBT.json. No history, model or other state data.
  python3 scripts/private_repo.py display
  test -s state/TTBT.json
  exit
fi
python3 scripts/private_repo.py
git init -q state
git -C state remote add origin "https://github.com/${DATA_REPO}.git"
(
  cd state
  bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state
  git checkout --detach FETCH_HEAD
  git config user.name github-actions
  git config user.email "$(printf '%s@%s' 'github-actions[bot]' users.noreply.github.com)"
  test -s history.json
)
if [[ "${1:-}" == models || "${1:-}" == template ]]; then
  # Only the approved immutable private main snapshot can supply runtime assets.
  (
    cd state
    bash ../scripts/private-git.sh fetch --depth=1 origin "$DATA_MODEL_REF"
    [[ "$(git rev-parse FETCH_HEAD)" == "$DATA_MODEL_REF" ]]
  )
  mkdir table
  git -C state show "FETCH_HEAD:table/preview.html" > table/preview.html
  [[ "$(git hash-object table/preview.html)" == a1c7558fd7eaf15ea57ef4474898c9d52b876bc7 ]]
fi
if [[ "${1:-}" == models ]]; then
  mkdir reports
  for f in czech-top.json v2.json elite-v3-01.json elite-v4-01.json elite-v5-01.json elite-v6-01.json elite-v7-01.json elite-v8-01.json; do
    git -C state show "FETCH_HEAD:reports/$f" > "reports/$f"
    test -s "reports/$f"
  done
fi
