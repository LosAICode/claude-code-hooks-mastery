---
name: fable-plans-opus-codes
description: Use when a session runs on Fable (or is named for it) and the task needs code, tests or scripts written or changed; also when about to Edit/Write a source file, spawn a builder, or fix a failing test from a Fable session. Owner rule 2026-10-31 for NeuroGenServer and its tooling.
---

# Fable plans, Opus codes

## Overview
Fable output costs ~1.5x Opus ($130/M vs $89/M). Fable spends its tokens on judgment: scanning, planning,
briefing, verifying. Every line of code or test is written by an Opus subagent. Owner rule 2026-10-31.

**Violating the letter of the rule is violating its spirit.**

## The split

| Fable session (main) | Opus subagent (`model: "opus"`) |
|---|---|
| Scan: `grep -n`, ranged `Read` (offset/limit), `git log/diff --stat`, `/rlm` for docs >50 KB or logs | Write code, tests, scripts, migrations |
| Plan: design, test to write first, file:line targets, order, worktrees | Red-on-main check, green on branch, one commit per item |
| Brief each builder (recipe below) | Run its targeted pure tests via `scripts/run_tests.py` |
| Verify: commit `--stat`, verdict SUMMARY line, a ranged diff of the risky hunk | Fix what Fable sends back (same agent, via SendMessage) |
| Land, deploy, docs/handoff lines, issues, `command_center.py set` | Mutation checks, suite runs (or Sonnet `test-runner`) |

Broad fan-out searches and log/file reading go to `Explore` on `model: "haiku"` (Haiku 5.5; owner 11-28: "ensure the reads are done by Haiku, we don't need Sonnet for that"; was Sonnet since 10-24); Fable reads only its conclusion.

## Builder brief (every Agent call)
`Agent(subagent_type: "builder", model: "opus", ...)`; one bounded task per agent; independent tasks in one message.
The prompt contains, in this order:
1. **Goal** in one sentence, and the issue/prompt id.
2. **Where:** worktree path (its own, `git worktree add --detach` + `venv` link), files with line numbers from the scan.
3. **Design** agreed in the plan, word for word; what is out of scope.
4. **Test first:** the check that must fail on main and pass after; the exact `run_tests.py` command.
5. **Gates:** the CLAUDE.md §1 NEVER rules that apply, commit trailer, "one test file per process, never a suite".
6. **Report back (≤15 lines):** commit hashes, verdict summary lines, red-on-main proof, anything left open. No file dumps.

## Fix loop
Failure, review finding or rebase conflict → `SendMessage` to the same builder with the finding. Never patch it
in the Fable session. Keep the builder's worktree until its final report.

## Red flags: stop, brief a builder instead
- About to call `Edit`/`Write`/`NotebookEdit` (or `sed -i`, heredoc, script) on a `.py/.js/.html/.sh/.sql` or test file
- "It's a one-line fix" → add it to the next builder brief (batch small edits into one agent)
- "Faster if I just do it" / "the builder would need too much context" → the brief is the context; write it
- Reading a whole file to "understand" it → grep + ranged read, or `/rlm`
- Pasting a builder's full diff into the Fable context → `--stat` + one ranged hunk

Allowed in the Fable session: docs and handoff text (register rows, Status-Board, memory, prompts, issue comments),
`git` land/rebase/cherry-pick of builder commits, running restarts and probes.

## Context
Target <150k average per call; past ~300k write the handoff (next prompt + issue) and stop. Skill is the
"how"; `CLAUDE.md` §7 and `scripts/token_usage_report.py` (claude-code-hooks-mastery) are the measure.
