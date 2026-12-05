#!/usr/bin/env bash
# /deploy: start the owner-OK'd `command_center.py deploy-run` DETACHED, so a skill's short Bash timeout cannot kill it
# mid-restart (a full plan takes ~15 min). One run at a time (flock). Prints the log path and its first lines (the
# readiness checks and the "restart window open" Tell: lines); the log ends with "EXIT=<code>" when the run is over.
# Usage: deploy_launch.sh "<the owner's OK, verbatim>"
# CC42: deploy-run checks the quote against this session's transcript. Claude Code writes the owner's `/deploy` line
# there only after this launcher returns, so deploy-run waits for it (CC_QUOTE_WAIT_S) instead of refusing at once.
set -u
python3 "$(dirname "$0")/host_role.py" require deploy_launch.sh || exit $?   # CC110: the server only
quote="${1:-}"
if [ -z "$quote" ]; then
  echo 'deploy_launch.sh needs the owner'"'"'s OK as its one argument' >&2
  exit 2
fi
here="$(cd "$(dirname "$0")" && pwd)"
log="/var/tmp/cc-deploy-run-$(date +%Y%m%dT%H%M%S).log"
lock=/run/lock/cc-deploy-run.lock

# The lock is taken INSIDE the detached shell, so it is held for the whole run, not just by this launcher.
setsid nohup bash -c '
  exec 9>"$1"
  if ! flock -n 9; then echo "another deploy-run is still running (lock $1): nothing started"; echo "EXIT=75"; exit 75; fi
  CC_QUOTE_WAIT_S=180 python3 -u "$2/command_center.py" deploy-run --owner-ok "$3"
  echo "EXIT=$?"
' _ "$lock" "$here" "$quote" >"$log" 2>&1 < /dev/null &

echo "log: $log"
# Give it time to print the ready checks and open the restart window (or refuse).
for _ in $(seq 1 30); do
  sleep 1
  if grep -q -e '^EXIT=' -e 'restart window open' -e 'restart window NOT opened' "$log" 2>/dev/null; then break; fi
done
cat "$log"
