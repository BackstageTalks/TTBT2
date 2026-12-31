# Sourced after quiet.sh in the private state directory.
# Only a constant annotation may bypass quiet mode, never the captured output.
[[ "${1:-}" == --reserve ]] || exit 2
budget_status=0
budget_signal=$(env -u SPORT_DATA_TOKEN python3 ../ttbt_budget.py claims "$slot" "$book" --reserve) || budget_status=$?
if [[ "$budget_signal" == low_reserve ]]; then
  echo "::warning::Table tennis monthly price reserve at risk" >&3
fi
if [[ "$budget_status" != 0 ]]; then exit "$budget_status"; fi
