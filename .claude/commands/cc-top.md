---
description: The most important open prompts across all modules, each with why it ranked there (optional count, optional module name)
allowed-tools: Bash(python3 /opt/claude-code-hooks-mastery/scripts/command_center.py:*)
---

Run `python3 /opt/claude-code-hooks-mastery/scripts/command_center.py top`, adding the count when $ARGUMENTS holds a bare
number and `--module <name>` when it holds a bare module name (e.g. `/cc-top 20 security`):

$ARGUMENTS

Show the output as is, in a code block.

Do nothing else.
