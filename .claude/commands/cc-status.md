---
description: Each project's progress (CC48): running now, the prompt to run next, what else can start in parallel, what is held back and why (deps, CRM first, overlaps), what waits on land/deploy/proof/owner (optional module name)
allowed-tools: Bash(python3 /opt/claude-code-hooks-mastery/scripts/command_center.py:*)
---

Run `python3 /opt/claude-code-hooks-mastery/scripts/command_center.py status $ARGUMENTS`: a module name passes as
typed (`status crm`, `status engine`); with none, one line per project, the project-order ones first:

$ARGUMENTS

Show the output as is, in a code block. Keep every `→ run <full path>` line whole; never shorten a path.

Do nothing else.
