#!/bin/bash
# Start tonight's test run detached (CC27): the owner's `/night-time` ("when I go to bed") and the 21:00 cron.
# Both go through here, and nightly.py takes /run/lock/neurogen-nightly.lock itself, so they are one run.
#
#   night_launch.sh            start now, unless a night is running or tonight's already finished
#   night_launch.sh --again    start even though tonight's run finished (it replaces tonight's JSON and report)
#   night_launch.sh --cron     as the crontab calls it (same rules, quieter)
set -uo pipefail
HOOKS=/opt/claude-code-hooks-mastery
python3 "$HOOKS/scripts/host_role.py" require night_launch.sh || exit $?   # CC110: the server only
LOCK=/run/lock/neurogen-nightly.lock
OUT=/var/lib/neurogen-test/nightly
DATE=$(date -d '-12 hours' +%F)   # a night started after midnight belongs to the evening before
LOG=/var/log/neurogenserver/nightly-$DATE.log
AGAIN=0; CRON=0
for a in "$@"; do
    case $a in --again) AGAIN=1 ;; --cron) CRON=1 ;; *) echo "night_launch.sh: unknown $a"; exit 2 ;; esac
done

if ! flock -n "$LOCK" true 2>/dev/null; then
    echo "A night is already running (lock $LOCK held)."
    python3 - "$OUT/$DATE.json" <<'EOF' 2>/dev/null
import json, sys
n = json.load(open(sys.argv[1]))
s = n.get('suites') or {}
print(f"  started {n.get('started')} · main {str(n.get('main_sha'))[:9]} · deadline {n.get('deadline')}")
for k in ('sandbox', 'pure'):
    if k in s:
        print(f"  {k}: {s[k]['summary']}")
EOF
    echo "  log: $LOG"
    echo "EXIT=running"
    exit 0
fi

if [[ $AGAIN -eq 0 && -s $OUT/$DATE.json ]] && grep -q '"status": "finished"' "$OUT/$DATE.json"; then
    V=$(python3 -c "import json;print(json.load(open('$OUT/$DATE.json')).get('verdict'))" 2>/dev/null)
    echo "Tonight's run already finished: $V. Report: $HOOKS/reports/nightly/$DATE.md (--again runs it once more)."
    echo "EXIT=done-today"
    exit 0
fi

mkdir -p "$(dirname "$LOG")"
# CC29b: the morning (fix prompts, tidy, proof sweep, report, one line to the owner) runs as soon as the night ends;
# cron at 07:20 is the fallback (`morning_run.py` runs once a day and waits out a night that still runs).
# CC50: between them, MEMORY.md's "Current work" is trimmed to its cap (memory_trim.py --apply; never from /cc).
# CC56: last, next.json is rewritten so a red night is pushed to the owner once (command_center.py next-cache).
setsid nohup bash -c 'python3 "$1/scripts/nightly.py" test --date "$2"; python3 "$1/scripts/memory_trim.py" --apply; python3 "$1/scripts/morning_run.py"; python3 "$1/scripts/command_center.py" next-cache' \
    night "$HOOKS" "$DATE" >> "$LOG" 2>&1 < /dev/null &
PID=$!
sleep 3
if ! kill -0 "$PID" 2>/dev/null; then
    echo "nightly.py exited at once; the log says:"; tail -5 "$LOG"
    echo "EXIT=failed"
    exit 1
fi
END=$(date -d '+8 hours' +%H:%M)
[[ $CRON -eq 1 ]] || {
    echo "Tonight's tests started (pid $PID): every test file on main, sandbox first, then pure; report-only."
    echo "  should end around $END (deadline 07:00; whatever is unfinished then is reported as unfinished)"
    echo "  log:    $LOG"
    echo "  report: $HOOKS/reports/nightly/$DATE.md   (JSON: $OUT/$DATE.json)"
}
echo "EXIT=started pid=$PID"
