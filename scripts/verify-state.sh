#!/usr/bin/env bash
# Called within quiet.sh, in state/. Only retry a read, never the paid collection.
# Other workflows also write to this branch, so our commit has to be in its recent history, not at its tip.
set -euo pipefail
expected=$(git rev-parse HEAD)
for depth in 1 8 32; do
  if bash ../scripts/private-git.sh fetch --depth="$depth" origin refs/heads/ttbt-state &&
     git merge-base --is-ancestor "$expected" FETCH_HEAD; then
    exit 0
  fi
  sleep $((depth > 8 ? 0 : 3))
done
echo "::error::Private state commit not confirmed" >&3
exit 1
