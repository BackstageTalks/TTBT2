#!/usr/bin/env bash
# Called within quiet.sh. Only retry a read, never the paid collection.
set -euo pipefail
expected=$(git rev-parse HEAD)
for delay in 0 2 5; do
  sleep "$delay"
  if bash ../scripts/private-git.sh fetch --depth=1 origin refs/heads/ttbt-state &&
     [[ "$(git rev-parse FETCH_HEAD)" == "$expected" ]]; then
    exit 0
  fi
done
echo "::error::Private state commit not confirmed" >&3
exit 1
