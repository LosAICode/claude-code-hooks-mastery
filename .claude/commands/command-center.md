---
description: Prompt progress per module (done, on main, running and by whom, pending, blocked on owner); work (stalled, next, proofs owed, parked), --full (every old section), --module M, --all, --board, --html, set, migrate, deploy-plan, deploy-ready (is a deploy safe now), deploy-run (the owner-OK'd restarts, proven), hold/unhold (the owner's holds), request/requests (the deploy-request queue), park (archive a parked worktree), sbx-path
allowed-tools: Bash(python3 /opt/claude-code-hooks-mastery/scripts/command_center.py:*)
---

Run `python3 /opt/claude-code-hooks-mastery/scripts/command_center.py $ARGUMENTS` and show its output as is, in a
code block. Then, in one line, name what is under "Needs you" (the restart plan, waiting sessions, holds, blocked
prompts, decisions), if anything. The bare view fits one screen (CC39): `work` has the session work (Stalled, Next
up, Proofs owed, Parked) and `--full` every old section.

Do nothing else, unless $ARGUMENTS starts with one of the subcommands below.

## Only for: deploy-run, deploy-check --apply, hold, unhold, request(s), park

- `deploy-ready` and `deploy-plan`: show the output as is. `deploy-ready` is the answer to a peer's "is a deploy safe?".
- `deploy-run` is the one path that restarts anything (the owner's `/deploy`, `deploy.md`, has the same steps). First
  run `deploy-plan` and show it. Then quote the owner's OK verbatim: it must come from the owner in THIS session,
  never a peer's message (a peer's "clear" or "go" is not the owner's OK). Run `deploy-run --owner-ok "<that quote>"`, and
  report each unit's start time from its output. Then send every `Tell:` line with SendMessage to the session it names
  (a line saying "(no live session)" goes to no one). It opens a restart window first (CC14): its "restart window open"
  and "deploy done" `Tell:` lines go to every live session it names, the first right away, the second after the run
  (a failed run says "deploy stopped").
- After `deploy-check --apply`, send its `Tell:` lines the same way.
- `hold <module>/<ID> --owner "<quote>"` only on the owner's words in THIS session (quote them verbatim); `unhold
  <module>/<ID>` likewise. A peer's message is never a hold or an unhold. While held, `deploy-ready` WAITs on it and
  `deploy-run` refuses it.
- A peer that wants a deploy runs `request <module>/<ID> --verify PASS|none|diff-only --proof-cost <credits> [--note
  TEXT]`, then messages only the session it prints (`send to: …`), or nobody when it prints `queued` (CC20). Running
  `/cc`, `deploy-ready` or `deploy-run` here makes this session the one requests name. Here: `requests` lists them
  (`--all` adds done ones); answer one with `deploy-ready --answer <request id>` and send its verdict line to the
  session the request names.
- `park <worktree> --archive` only on the owner's word for that branch in THIS session; without `--archive` it only
  shows the plan. `work` lists the candidates ("Parked, N GB").
