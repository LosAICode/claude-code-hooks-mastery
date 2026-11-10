---
description: The owner is going to bed — start tonight's full test run on main now (report-only, detached); the 21:00 cron is the other trigger
allowed-tools: Bash(/opt/claude-code-hooks-mastery/scripts/night_launch.sh:*)
---

The owner typed `/night-time`: start tonight's test run now. It runs every test file on main's tip (full-app files
in the sandbox, then pure and guarded files in the jail), report-only: it merges nothing, restarts nothing, changes
no prompt and spends no credits. The launcher below already ran (it refuses a second run while one is going, and
says so if tonight's run already finished):

!`/opt/claude-code-hooks-mastery/scripts/night_launch.sh`

Then:

1. Show the output above as is, in a code block.
2. One line: `EXIT=started` → "Tests are running; the report will be at <report path> by morning." `EXIT=running` →
   "Tonight's run is already going" plus its progress lines. `EXIT=done-today` → the verdict and report path; offer
   `night_launch.sh --again` only if the owner asks for another run. `EXIT=failed` → quote the log lines and stop.
3. Do not wait for it, poll it or start anything else: the night takes hours and needs nothing from this session.
