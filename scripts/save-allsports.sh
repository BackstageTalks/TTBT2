#!/usr/bin/env bash
# Commits only the AllSportsApi research folder. No force push.
set +x
set -eu -o pipefail
cd state
git add research/allsports-history
if git diff --cached --quiet; then exit 0; fi
git commit -m "$1"
for _ in 1 2 3; do
  if bash ../scripts/private-git.sh push origin HEAD:ttbt-state; then exit 0; fi
  sleep 5
  bash ../scripts/private-git.sh pull --rebase origin ttbt-state
done
exit 1
