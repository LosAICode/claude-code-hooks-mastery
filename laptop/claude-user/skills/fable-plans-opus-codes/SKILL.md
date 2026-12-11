---
name: fable-plans-opus-codes
description: Use when a session runs on Fable (or is named for it) and the task needs code, tests or scripts written or changed; also when about to Edit/Write a source file, spawn a builder, or fix a failing test from a Fable session. Owner rule 2026-10-31 for NeuroGenServer and its tooling.
---

# Fable plans, Opus codes

## The rule (same words in CLAUDE.md §7 and memory `feedback_fable_plans_opus_codes`)
- **Fable** plans, scans, briefs and verifies. It writes no code.
- **Opus at effort medium** writes code, tests and scripts: `model: "opus"`, `effort: "medium"` on every Agent call;
  a conductor build is resumed on `claude-opus-5-5 --effort medium`. Reviewers run on Opus at medium too.
- **Haiku** does searches and log/file reading (`Explore`, `model: "haiku"`). `test-runner` runs on Sonnet at medium.

Owner 10-31 (the rule), 10-05 (agents on Opus, never Fable), 10-24 (mechanical roles off Opus), 11-28 (reads on
Haiku), 12-08 (builds stay at Opus medium, CC132 #1823).

## Overview
Fable output costs ~1.5x Opus ($130/M vs $89/M). Fable spends its tokens on judgment: scanning, planning,
briefing, verifying. Every line of code or test is written by Opus at effort medium.

**Violating the letter of the rule is violating its spirit.**

## What switches the model, and what does not (measured 2026-12-08/09)
Approving a plan does NOT change a session's model or effort. Claude Code has no plan-model/build-model setting for
Fable, and no hook or skill can change the main session's model. Only these three things put the code on Opus medium:

| Session | How the code reaches Opus medium |
|---|---|
| Conductor (`cc conduct`, background) | The plan turn runs on Fable. On approval the conductor resumes a copy with `--model <build_model> --effort <build_effort>` (`prompts.conduct`, defaults `claude-opus-5-5` / `medium`). After that resume the session IS Opus: it writes the code itself and the split below no longer applies. |
| Interactive, started on Fable | The session stays on Fable after the plan is approved. Fable never writes the code: every item goes to a builder with BOTH `model: "opus"` and `effort: "medium"` on the Agent call. |
| Interactive, owner wants the whole build on Opus | Only the owner can switch: `/model opus`, then `/effort medium`, typed after approving the plan. If the owner asks for "switch to Opus", say this line; do not claim it happened. |

**Woken turns (CC132).** A turn woken by a task notification or a teammate message runs at the SAVED per-model level
(`modelSettings.claude-opus-5-5.effortLevel` in `/root/.claude/settings.json`), not the resume's `--effort`. On 12-08
DB6's build went from medium to high on a teammate-idle turn while that level was `high`. The owner set it to `medium`
on 12-09 07:45; after that, 29 sessions ran ~2,170 Opus turns with ~50 woken turns, all at medium. Keep it at medium.
(The docs say `--effort` outranks saved settings; the transcripts disagree for woken turns: trust the transcripts.)

Never leave `effort` off an Agent call: without it a subagent takes the saved level. A PreToolUse warning
(`scripts/agent_effort.py`) prints one line when a Fable session calls a code-writing type with no `effort`. Check
what a session really ran on: each assistant line of its transcript has `message.model` and `effort`.

## Agent files: model and effort
| Agent | File | Model | Effort | Writes code |
|---|---|---|---|---|
| `builder` | hooks `.claude/agents/team/builder.md` | opus | medium | yes |
| `validator` | hooks `.claude/agents/team/validator.md` | opus | medium | no (read-only) |
| `code-reviewer` | hooks `.claude/agents/code-reviewer.md` + `/root/.claude/agents/code-reviewer.md` | opus | medium | no |
| `test-runner` | `/root/.claude/agents/test-runner.md` | sonnet | medium | yes (fixes tests) |
| `shield-sentinel` | `/root/.claude/agents/shield-sentinel.md` | opus | medium | yes |
| `ux-ui-reviewer` | hooks `.claude/agents/ux-ui-reviewer.md` | haiku | (default) | no |
| `general-purpose`, `claude` | built in: cannot be pinned | caller passes `model: "opus"` | caller passes `effort: "medium"` | yes |
| `Explore` | built in | caller passes `model: "haiku"` | (default) | no |

## The split

| Fable session (main) | Opus subagent (`model: "opus"`, `effort: "medium"`) |
|---|---|
| Scan: `grep -n`, ranged `Read` (offset/limit), `git log/diff --stat`, `/rlm` for docs >50 KB or logs | Write code, tests, scripts, migrations |
| Plan: design, test to write first, file:line targets, order, worktrees | Red-on-main check, green on branch, one commit per item |
| Brief each builder (recipe below) | Run its targeted pure tests via `scripts/run_tests.py` |
| Verify: commit `--stat`, verdict SUMMARY line, a ranged diff of the risky hunk | Fix what Fable sends back (same agent, via SendMessage) |
| Land, deploy, docs/handoff lines, issues, `command_center.py set` | Mutation checks, suite runs (or `test-runner` on Sonnet) |

Broad fan-out searches and log/file reading go to `Explore` on `model: "haiku"`; Fable reads only its conclusion.

## Builder brief (every Agent call)
`Agent(subagent_type: "builder", model: "opus", effort: "medium", ...)`; one bounded task per agent; independent tasks in one message.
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
- An Agent call for a builder, reviewer or fixer without `effort: "medium"`, or without `model: "opus"`
- "The plan is approved, so I am Opus now" → check: unless the conductor resumed you, you are still Fable
- "It's a one-line fix" → add it to the next builder brief (batch small edits into one agent)
- "Faster if I just do it" / "the builder would need too much context" → the brief is the context; write it
- Reading a whole file to "understand" it → grep + ranged read, or `/rlm`
- Pasting a builder's full diff into the Fable context → `--stat` + one ranged hunk

Allowed in the Fable session: docs and handoff text (register rows, Status-Board, memory, prompts, issue comments),
`git` land/rebase/cherry-pick of builder commits, running restarts and probes.

## Context
Target <150k average per call; past ~300k write the handoff (next prompt + issue) and stop. The rule is stated in
`/opt/neurogenserver/CLAUDE.md` §7; `scripts/token_usage_report.py` (claude-code-hooks-mastery) is the measure.
