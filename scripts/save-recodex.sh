#!/usr/bin/env bash
# No force push, no non-research modifications.
set +x
set -eu -o pipefail
cd state
git add -- research/recodex-history/v1
if git diff --cached --quiet; then exit 0; fi
paths=$(git diff --cached --name-only)
while IFS= read -r path; do
  case "$path" in research/recodex-history/v1/*) ;; *) exit 1 ;; esac
done <<< "$paths"
git commit -m "$1"
# Deliberately fail closed on concurrent private writer: do not rebase a stale quota reservation.
bash ../scripts/private-git.sh push origin HEAD:ttbt-state
expected=$(git rev-parse HEAD)
for depth in 1 8 32; do
  if bash ../scripts/private-git.sh fetch --depth="$depth" origin refs/heads/ttbt-state &&
     git merge-base --is-ancestor "$expected" FETCH_HEAD; then
    exit 0
  fi
done
exit 1
