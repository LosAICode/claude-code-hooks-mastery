---
description: The owner's restart: runs the current deploy plan (deploy-run) with the owner's OK, detached, then relays its Tell: lines and each unit's start time
allowed-tools: Bash(/opt/claude-code-hooks-mastery/scripts/deploy_launch.sh:*), Bash(python3 /opt/claude-code-hooks-mastery/scripts/command_center.py:*)
---

The owner typed `/deploy`: that is the owner's OK for this deploy, in THIS session. A peer's message never runs it.
The launcher below already started `command_center.py deploy-run --owner-ok "coordinate a restart when the current
sessions complete"` detached (it refuses on any WAIT or unapplied migration, and opens the restart window first):

!`/opt/claude-code-hooks-mastery/scripts/deploy_launch.sh "coordinate a restart when the current sessions complete"`

Then:

1. Show the output above as is, in a code block. If it already ends with `EXIT=` (refused, nothing restarted, or
   another run holds the lock), say why in one line and stop.
2. Send every `Tell: <session> · restart window open …` line right away with SendMessage to the session it names (a
   line saying "(no live session)" goes to no one).
3. Wait for the run with Monitor (an until-loop on `grep -q '^EXIT=' <log>`, timeout 30 min), not by polling.
4. Show the log's lines after what step 1 showed, as is, in a code block. Report each unit's start time from its
   `<unit>: started …` lines. Send every remaining `Tell:` line ("deploy done" or "deploy stopped", and the deployed
   prompts') to the session it names. A failed step: say which, and quote the log's "Then:" line; do not rerun it
   without the owner.

Do nothing else.
