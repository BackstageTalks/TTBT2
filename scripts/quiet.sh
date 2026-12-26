#!/usr/bin/env bash
# Source at the start of every workflow run step; private output never enters Actions.
set +x
exec 3>&1
exec >/dev/null 2>&1
trap 'rc=$?; trap - EXIT; printf "status=%s time=%s\n" "$rc" "$(date -u +%FT%TZ)" >&3; exit "$rc"' EXIT
set -e -o pipefail
