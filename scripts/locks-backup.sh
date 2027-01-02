# Called after the primary save, with quiet.sh active. Never send a key to git.
set -eu
case "$1" in
  reserve)
    slot=$(env -u SPORT_DATA_TOKEN python3 ttbt_locks_backup.py plan)
    if [[ -z "$slot" ]]; then exit 0; fi
    if [[ "$slot" == limited ]]; then
      echo "::warning::LOCKS fallback skipped to protect monthly Fortuna budget" >&3
      exit 0
    fi
    cd state
    book=fortuna
    source ../scripts/reserve.sh --reserve
    echo "$GITHUB_RUN_ID" > "claims/$slot"
    git add "claims/$slot" "claims/$slot.calls"
    git commit -m "Reserve $slot"
    bash ../scripts/private-git.sh push origin HEAD:ttbt-state
    echo "BACKUP_SLOT=$slot" >> "$GITHUB_ENV"
    echo "ready=true" >> "$GITHUB_OUTPUT"
    ;;
  read)
    python3 ttbt_locks_backup.py read || touch capture/backup-failed
    python3 ttbt_budget.py state/claims "$BACKUP_SLOT" fortuna --record capture/backup/spent
    if test -f capture/backup/missing; then
      echo "::warning::LOCKS still missing a verified Slovak price after fallback" >&3
    fi
    if test -f capture/backup/fortuna-partial-board; then
      echo "::warning::Fortuna fallback page incomplete" >&3
    fi
    python3 ttbt_table.py
    ;;
  save)
    cd state
    git add claims elite TTBT.html TTBT.json
    git diff --cached --quiet || git commit -m "Record $BACKUP_SLOT"
    bash ../scripts/private-git.sh push origin HEAD:ttbt-state || (sleep 5 && bash ../scripts/private-git.sh pull --rebase origin ttbt-state && bash ../scripts/private-git.sh push origin HEAD:ttbt-state)
    bash ../scripts/verify-state.sh
    ;;
  *) exit 2 ;;
esac
