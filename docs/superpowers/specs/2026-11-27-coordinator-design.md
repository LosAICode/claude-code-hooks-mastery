# Coordinator: prompts run themselves, the owner approves on one page

## Context

The owner runs ~14 Claude Code sessions by hand: waits for agents, works out which prompt is next and what blocks
what, `/clear` or `/exit`, pastes `run <path>`, approves the plan, repeats. It is draining. Most of the TRACKING
already exists (`cc status`/`next`/`top`/`flow`, `depends_on:` in prompt frontmatter, `sessions.py` with
"WAITING ON YOU", deploy windows, owner inbox). What is missing is (1) something that STARTS the next prompt and
(2) ONE place where everything that needs the owner shows up. On 2026-11-27 11 of 14 live sessions said
"WAITING ON YOU", mixing plan approvals, finished work and stale sessions.

Outcome: prompts move from pending to done on their own; the owner only clicks on one page.

## Decisions (owner, this session)

- Approvals on **one page**; sessions run in the background (no terminals to visit).
- The coordinator **stops for the owner** on: the plan, any question a session asks, anything that costs credits
  (paid proofs, provider calls; Magnus builds stay forbidden unasked), and sign-off on finished work (screenshots,
  walks, before/after).
- It **does on its own**: starting the next startable prompt, landing to main once tests pass (existing land rules).
  Restarts stay with the deploy windows (unchanged).
- Approach **A**: a claude.ai Artifact page with a `db`; the coordinator syncs it through a small `claude -p` call.

## Approaches considered

- **A. claude.ai page + db (chosen)**: phone-friendly, no new internet surface; ~5 min click latency, one small
  Claude call per sync.
- B. Page served from this server: instant, but a login-protected page that steers root sessions on the production
  box. Rejected: attack surface.
- C. Native claude.ai/code session view + a "who needs me" list: native plan dialog, but still one session at a
  time, which is the pain. Rejected.

## Design

**My calls (owner can correct):** at most **4 sessions working** at once (slot system: test 2, sandbox 1); sessions
waiting on the owner don't count. The 14 current sessions finish the old way. The coordinator works the WHOLE
backlog ("until all prompts are completed"): any startable pending prompt that no live session holds. Built in the
command center first; Control Tower mirrors later (owner rule 11-27).

**Clean context, one task per session (owner, 11-27):** each prompt gets a brand-new session (a fresh `claude -p`
process, empty context). That replaces `/clear` and `/exit`. `--resume` only continues the SAME prompt's session
(plan → approved → build → review fixes), just as a hand-run session does today. When the prompt ends, its session
ends and is never reused; the next prompt starts a new one. The command center is the dispatcher that hands
prompts to sessions and manages them; the sessions are background processes, not terminal windows.

**More calls (from the builder check):**
- Only sessions the coordinator launched use `cc ask`: it sets `CC_CONDUCTOR=1`, and the README rule applies only
  under it. Hand-run sessions are untouched, so two processes never drive one session.
- A page answer is NOT an owner quote. The allow-list blocks the owner-quote commands (`hold`/`unhold`,
  `deploy-run`, `requests --close`, `park --archive`); a card's Hold only parks that card in the coordinator.

**Owner answers to the builder check:**
- **Sign-off comes before shipping.** Work lands on main, then the prompt waits for review: `deploy-ready` gets a new
  check, "review pending", read from `prompt_asks`, the same way it checks `tests:` verdicts. This is not an owner
  hold: the coordinator sets it, and approving the review card clears it. Deploy windows ship the whole of main, so
  until review a pending review WAITs the whole window, as a hold does. Review cards that block a window sort first
  on the page and say so.
- **Usage cap: 80% of the week.** At 80% of the weekly pace from `usage_cache.py` no new prompt starts; running
  sessions finish. The page shows the pace.

1. **`cc ask <plan|question|cost|review> --text/--file`** (new, `scripts/command_center.py` + a small
   `scripts/prompt_asks.py`, pattern of `prompt_inbox.py`: fcntl lock, tmp + replace). A session records what it
   needs from the owner, then ends its turn. Rows: id, prompt, session id, kind, text/file, cost (credits) if any,
   answer, answered_at. The prompts README "Start" section tells every session: plan → `cc ask plan`, ask before
   paid work → `cc ask cost`, finished-work proof → `cc ask review`, never wait on a dialog.
2. **`cc conduct`** (new subcommand; cron every 2 min, `flock`; `cc conduct off|on` kill switch; `--dry-run` prints
   what it would do). Each tick:
   - reap finished `claude -p` processes; classify by their newest ask (or none = done/stalled);
   - apply answered asks: `claude -p --resume <sid> "<owner's answer>"` (Approve = a fixed "approved, go" text);
   - start new prompts while working < 4 and `slots.py` memory is OK, in `cc next`/`top` order, skipping held,
     `needs_owner: yes`, overlapping and run-last prompts (reuse `prompt_next.py` rules, don't re-implement);
     launch = `claude -p "run <full path>" --output-format json` with the coordinator's permission settings,
     session id recorded against the prompt (reuse `cmd_claim`/`run`);
   - a session past its time limit, or one that exits with no ask and no status change → "stalled" card
     (Retry / Park).
3. **Headless permissions**: a coordinator settings file with a fixed allow-list; existing hooks still block what
   CLAUDE.md forbids. Anything outside the list is denied, and the session turns it into `cc ask question`. Model:
   plan turn on Fable, code turns on Opus (owner rules 10-31, 10-05). Verify `--model` with `--resume` works.
4. **Approval page** (Artifact, `db` + `user`; db writes owner-only). Top strip: working now, next up, blocked (and
   by what), done today. Cards grouped Plans / Questions / Costs / Reviews, each with Approve / Change (text box) /
   Hold and a "show me" expand (plan text, screenshots as assets). A Pause-all button writes the kill switch.
5. **Sync**: when asks or state changed (not every tick), one `claude -p` call with only the ArtifactData tool
   writes the new cards/state and reads new answers into `prompt_asks`. Idle ticks cost nothing.

**Goals**: no hand-pasting of run lines; one place for every owner decision; blockers visible.
**Non-goals**: auto-approving plans; changing deploy windows; adopting today's live sessions; Control Tower now.
**Anti-goals**: spending credits without a card; a background session acting outside the allow-list; adding yet
another surface to check (the page must be the ONLY one needed).

**Left to the builder**: cron vs systemd timer, card layout details, time limit per stage, the exact allow-list
(start from what sessions ran in the last week, `token_usage_report.py`/transcripts).

## Delivery (after approval)

1. Save this design as `claude-code-hooks-mastery/docs/superpowers/specs/2026-11-27-coordinator-design.md`
   (docs-only commit, pathspec).
2. `/new-prompt` files it as Ops prompts, one GitHub issue each (owner rule 10-30), in run order:
   - **CC58 spike (throwaway, ~30 min)**: prove a headless `claude -p` can read and write an Artifact db, resume
     with `--resume` (and switch model), and that a denied tool comes back as text, not a hang. If the db read
     fails, stop and bring the owner B or C again.
   - **CC59** `cc ask` + `prompt_asks.py` + README Start rule (pure tests).
   - **CC60** `cc conduct` with `--dry-run`, permissions file, stalled detection (pure tests with a fake `claude`).
   - **CC61** approval page + sync; then turn on with cap 1 for a day, then 4.
3. Each prompt runs in its own session (one task per session), Opus codes.

## Verification

- CC58: a script run shows a db round trip, a resume, and a denied-tool message.
- CC59/CC60: pure tests via `scripts/run_tests.py --list` (fake `claude` binary, fake clock); `cc conduct --dry-run`
  against the live tracker prints the right next prompts matching `cc next`.
- CC61 live: cap 1, one real low-risk pending prompt (0 credits): its plan appears as a card, Approve resumes it,
  it lands, its review card appears, the next prompt starts. `cc conduct off` stops new launches within one tick.
