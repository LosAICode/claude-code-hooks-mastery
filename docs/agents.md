# Agents Reference

Sub-agents are specialized Claude Code workers defined as markdown files in `.claude/agents/`.

## Core Agents

| Agent | File | Model | Purpose |
|-------|------|-------|---------|
| Code Reviewer | `code-reviewer.md` | — | Code review for NeurogenServer Flask/SQLAlchemy codebase |
| UX/UI Reviewer | `ux-ui-reviewer.md` | — | Reviews HTML/CSS for UX quality, accessibility, design compliance |
| Magnus Pipeline Reviewer | `magnus-pipeline-reviewer.md` | — | Deep architectural review of the Magnus pipeline (36K+ LoC) |
| Meta Agent | `meta-agent.md` | — | Generates new sub-agent configuration files from descriptions |
| Printing Press Builder | `printing-press-builder.md` | sonnet | Generates CLIs from OpenAPI specs using CLI Printing Press factory |
| LLM/AI Research | `llm-ai-agents-and-eng-research.md` | — | AI research specialist for latest LLM/agent news |
| Work Completion Summary | `work-completion-summary.md` | — | TTS audio summaries of completed work |

## Review rules (CC52)

The rules for any code review here: the `code-reviewer` agent (`.claude/agents/code-reviewer.md`) and the built-in
`/code-review` (ideas from ECC's `orch-review` workflow; nothing installed).

- **One finding per piece of code.** Each finding quotes the code it is about; findings that quote the same code are
  merged into one, which lists every check that found it.
- **A second read of every serious finding.** Every HIGH or CRITICAL finding (the agent's `errors`) is read again
  to try to refute it. An unsure verdict counts as refuted: it is reported as refuted, not as a finding to fix.
- **Fail closed.** If any part of the review could not run (a file unread, a check that failed, a reviewer that
  died), the verdict is "incomplete", never PASS, and the review says what did not run.

`/verify` stays a self-review in one context: it spawns no reviewers (CC52 Never).

## Team Agents

Located in `.claude/agents/team/`:

| Agent | Purpose |
|-------|---------|
| `builder.md` | Generic engineering agent for implementation tasks |
| `validator.md` | Read-only validation agent for verifying completed work |

## Parked Agents

Parked 2026-10-24 in `.claude/agents-parked/` so they are not listed in every session's context (each
listed agent costs tokens on every API call). Move a file back into `.claude/agents/` to use it.
`hello-world-agent.md` and the crypto set (`crypto/`, haiku/opus/sonnet variants):

- **Crypto Coin Analyzer** — Real-time market analysis for specific tickers
- **Crypto Investment Plays** — Actionable investment opportunities with entry/exit strategies
- **Crypto Market Agent** — Top N cryptocurrencies by market cap
- **Crypto Movers** — Biggest gainers and losers over timeframes
- **Macro Crypto Correlation Scanner** — Macro-economic event correlation with crypto

## Creating a New Agent

Create a markdown file in `.claude/agents/` with this frontmatter:

```markdown
---
name: my-agent
description: What this agent does and when to use it
tools: Bash, Read, Write, Edit, Grep, Glob
model: sonnet
---

# Agent Instructions

Your agent's system prompt goes here.
```

Use the **Meta Agent** to auto-generate new agents: invoke it with a description and it writes the full config file.
