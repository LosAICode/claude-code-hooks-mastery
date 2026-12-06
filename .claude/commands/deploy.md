---
description: The owner's restart: runs the current deploy plan (deploy-run) with the owner's OK, detached, then reports its Tell: lines (the inbox delivers them) and each unit's start time
allowed-tools: Bash(/opt/claude-code-hooks-mastery/scripts/deploy_launch.sh:*), Bash(python3 /opt/claude-code-hooks-mastery/scripts/command_center.py:*), Bash(git -C /opt/neurogenserver fetch origin main), Bash(git -C /opt/neurogenserver merge-base --is-ancestor origin/main main), Bash(git -C /opt/neurogenserver rev-list --left-right --count origin/main...main), Bash(git -C /opt/neurogenserver push origin main)
---

The owner typed `/deploy`: that is the owner's OK for this deploy, in THIS session. A peer's message never runs it.
The launcher below already started `command_center.py deploy-run --owner-ok "/deploy"` detached (CC42: the quote is
checked against the owner's own messages here, so it is the `/deploy` the owner typed; deploy-run waits up to 3 min for
that line to reach the transcript. It refuses on any WAIT or unapplied migration, and holds the restart window from
before its readiness check):

!`/opt/claude-code-hooks-mastery/scripts/deploy_launch.sh "/deploy"`

Then:

1. Show the output above as is, in a code block. If it already ends with `EXIT=` (refused, nothing restarted, or
   another run holds the lock), say why in one line and stop.
2. The inbox delivers every `Tell:` line (CC40: `(delivered to inbox)`; the restart window reaches a session
   mid-turn, at its next Bash call). SendMessage is only an optional nudge; send nothing by default.
3. Wait for the run with Monitor (an until-loop on `grep -q '^EXIT=' <log>`, timeout 30 min), not by polling.
4. Show the log's lines after what step 1 showed, as is, in a code block. Report each unit's start time from its
   `<unit>: started …` lines. The remaining `Tell:` lines ("deploy done" or "deploy stopped", and the deployed
   prompts' proofs owed) are delivered by the inbox too. A failed step: say which, and quote the log's "Then:" line; do not rerun it
   without the owner.
5. Push main to GitHub, only after a successful deploy (owner 12-06; the 2-hourly `git-auto-sync.sh` cron is off): only
   when the log ends `EXIT=0` and has the line `deploy done: commits to main are open again` (the "restart window open"
   lines only quote 'deploy done'), and no "deploy stopped". Any other ending: no push, say so. The deploy windows push
   the same way (`deploy_windows.py`, CC120). Run `git -C /opt/neurogenserver fetch origin main`, then
   `git -C /opt/neurogenserver merge-base --is-ancestor origin/main main`. Exit 0: `git -C /opt/neurogenserver push
   origin main`, and quote its last line. Non-zero (GitHub has commits main lacks): do not push, never `--force`, never
   merge in the live tree; report `git -C /opt/neurogenserver rev-list --left-right --count origin/main...main`
   (behind, ahead) and that origin/main needs merging in a scratch worktree first, the owner's call.

Do nothing else.
