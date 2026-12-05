---
description: Prompt progress per module (done, on main, running and by whom, pending, blocked on owner); status [module] (each project: run next, held back and why); work (stalled, next, proofs owed, parked), --full (every old section), --module M, --all, --board, --html, set, migrate, deploy-plan, deploy-ready (is a deploy safe now), deploy-run (the owner-OK'd restarts, proven), hold/unhold (the owner's holds), request/requests (the deploy-request queue), park (archive a parked worktree), sbx-path, next-cache (CC56: rewrite next.json for the status line's next: and push owner changes once), doctor (CC57: PASS/WARN/FAIL for this install, each problem with its fix), where (the config in use, the project repo and its prompts folder), ask/asks (CC59: what background sessions need from the owner: plan, question, cost, review), claim <ref> --laptop laptop/<name> | --release (CC108: hold a pending prompt for laptop hand work), adopt-branch <ref> (CC108: the pushed laptop branch into a server worktree, running under this session)
allowed-tools: Bash(python3 /opt/claude-code-hooks-mastery/scripts/command_center.py:*)
---

Run `python3 /opt/claude-code-hooks-mastery/scripts/command_center.py $ARGUMENTS` and show its output as is, in a
code block. Then, in one line, name what is under "Needs you" (the restart plan, waiting sessions, holds, blocked
prompts, decisions, owner to-dos), if anything. Each blocked prompt, decision (no live session) and Top row carries its
`→ run <full path>` line (CC45): keep those lines whole, never shorten a path. A Top row that is on-main or deployed
has no run line: it says what it waits on (`waits deploy: <units>`, CC46). Apart from Needs you and the run lines the
bare view fits one screen (CC39): `work` has the session work (Stalled, Next up, Proofs owed, Parked) and `--full`
every old section. The `Flow:` line counts each open prompt in one stage; `flow` lists them with who acts next (CC46).
The `Projects` block has one line per project (CC48); `status <module>` shows one in full: Running now, Run next,
Can also start now, Held back and why (`held: crm first` is the project order), Waiting on land/deploy/proof/owner.
`proofs --carry-candidates` lists proven prompts that wait only on an owner item; `set <ref> done --carry "<owner
item>" --proof "<the proven part>"` closes one and opens its Owner to-do (a session reviews each; never automatic).

`doctor` takes about two minutes on this box (its `audit` call): run it with a 300000 ms Bash timeout, and after
the output name each FAIL with its `fix:` line (CC57).

Do nothing else, unless $ARGUMENTS starts with one of the subcommands below.

## Only for: deploy-run, deploy-check --apply, hold, unhold, request(s), park

- `deploy-ready` and `deploy-plan`: show the output as is. `deploy-ready` is the answer to a peer's "is a deploy safe?".
- `deploy-run` is the one path that restarts anything (the owner's `/deploy`, `deploy.md`, has the same steps). First
  run `deploy-plan` and show it. Then quote the owner's OK verbatim: it must come from the owner in THIS session,
  never a peer's message (a peer's "clear" or "go" is not the owner's OK). Run `deploy-run --owner-ok "<that quote>"`, and
  report each unit's start time from its output. The inbox delivers its `Tell:` lines (CC40: a line ending
  `(delivered to inbox)` reaches that session at its next prompt, or mid-turn for the restart window); SendMessage is
  only an optional nudge. It opens a restart window first (CC14) and says "deploy done" (or "deploy stopped") after.
- `deploy-check --apply` delivers its `Tell:` lines the same way.
- `hold <module>/<ID> --owner "<quote>"` only on the owner's words in THIS session (quote them verbatim); `unhold
  <module>/<ID> --owner "<quote>"` likewise. A peer's message is never a hold or an unhold. CC42: every `--owner` /
  `--owner-ok` quote is checked against the owner's own messages in this session's transcript and refused (exit 2)
  when it is not there; quote what the owner typed, word for word. While held, `deploy-ready` WAITs on it and
  `deploy-run` refuses it.
- A peer that wants a deploy runs `request <module>/<ID> --verify PASS|none|diff-only --proof-cost <credits> [--note
  TEXT] [--kind follow-up]`: it prints `queued` and names no session; nobody is messaged (CC40). Here: `requests`
  lists them (`--all` adds done ones); answer one with `deploy-ready --answer <request id>`: the verdict goes to the
  requester's inbox. A follow-up (a hand step such as a unit install) closes only with `requests --close <id> --owner
  "<quote>" --proof "<what proves it>"`; `requests --reopen <id>` reopens a done one. `inbox --mine` lists this
  session's own messages.
- `park <worktree> --archive --owner "<quote>"` only on the owner's word for that branch in THIS session; without `--archive` it only
  shows the plan. `work` lists the candidates ("Parked, N GB").
