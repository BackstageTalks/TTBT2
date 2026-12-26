#!/usr/bin/env bash
# No credential persistence; only this git command receives the HTTP authorization header.
set +x
set -eu
[[ "${GITHUB_REPOSITORY:-}" == BackstageTalks/TTBT2 ]]
[[ "${GITHUB_REF:-}" == refs/heads/main ]]
[[ "${GITHUB_EVENT_NAME:-}" == workflow_dispatch || "${GITHUB_EVENT_NAME:-}" == workflow_run ]]
# Discard inherited Git tracing/config overrides before handling the token.
for variable in $(compgen -v); do
  case "$variable" in GIT_TRACE*|GIT_CONFIG*) unset "$variable" ;; esac
done
unset GIT_CURL_VERBOSE CURL_VERBOSE GIT_ASKPASS SSH_ASKPASS GIT_SSH GIT_SSH_COMMAND || true
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
: "${DATA_REPO:?missing DATA_REPO}" "${SPORT_DATA_TOKEN:?missing SPORT_DATA_TOKEN}"
[[ "$DATA_REPO" =~ ^BackstageTalks/[A-Za-z0-9._-]+$ ]]
[[ "${DATA_REPO,,}" != backstagetalks/ttbt2 && "${DATA_REPO,,}" != backstagetalks/hbt2 ]]
[[ "$(git remote get-url origin)" == "https://github.com/${DATA_REPO}.git" ]]
# Call only within the console guard. Validate visibility again before each remote operation.
case "${1:-}" in fetch|push|pull) ;; *) exit 2 ;; esac
python3 "$(dirname "${BASH_SOURCE[0]}")/private_repo.py"
encoded=$(printf 'x-access-token:%s' "$SPORT_DATA_TOKEN" | base64 -w0)
# Unset inherited token and avoid credential helpers (especially cache/store).
unset SPORT_DATA_TOKEN
GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=3 GIT_CONFIG_KEY_0="http.https://github.com/${DATA_REPO}.git.extraHeader" \
  GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $encoded" GIT_CONFIG_KEY_1=credential.helper \
  GIT_CONFIG_VALUE_1= GIT_CONFIG_KEY_2=http.followRedirects GIT_CONFIG_VALUE_2=false git "$@" >/dev/null 2>&1
