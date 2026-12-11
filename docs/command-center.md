# Prompt command center

`/sessions` shows the live Claude Code sessions. `/cc` (`/command-center` is the same command, CC46) shows the other
half: every session prompt per module, which are pending, which are running right now and by whom, which landed, which
are deployed, and which wait on the owner. The data is the prompt files themselves plus the session tracker.

## Every command on one screen (CC46)

| Command | What it shows / does | Writes? |
|---|---|---|
| `/cc` (`/command-center` is the same) | The landing: header counts, the `Flow:` line, **Projects** (CC48: one line per project, project order first), **Needs you** (verify, decisions, waiting sessions, blocked, owner to-dos, MEMORY.md), live sessions, Top 3, modules with work | no |
| `/cc flow [--all] [--module M]` | Each open prompt in one stage (building, landing, waits deploy, proving, owner to-do, ready to close), with counts, oldest ages and who acts next | no |
| `/cc work` | Session work: Stalled, Next up, Proofs owed, Parked worktrees | no |
| `/cc --full` / `--all` / `--module M` | Every old section / every prompt incl. skipped / one module | no |
| `/cc --board` / `--html` | Regenerates the module README tables / writes the HTML dashboard | yes (docs) |
| `/cc-top [N] [module]` | The N most important open prompts, each with why it ranked there | no |
| `/cc-prompts-pending [module] [--status S]` | Full path of every prompt in each `Pending/` folder; flags misfiled ones | no |
| `/cc-prompts-completed [module]` | The same for `Completed/` | no |
| `/cc next [--parallel]` | Startable prompts (dependencies met, nobody on them) | no |
| `/cc status [module]` (`/cc-status`) | CC48: one project in full (Running now, Run next, Can also start now, Held back and why, Waiting on land/deploy/proof/owner) / one line per project | no |
| `/cc proofs [--carry-candidates]` | Deployed prompts and their owed proof: proved, free, unknown, paid, owner / the proven ones with an owner item | no |
| `/cc inbox [--mine]` | Every open owner ask, oldest first / this session's Tell: lines | no |
| `/cc morning [--dry-run]` | The morning summary (the SessionStart text); `--write` also closes the night-proven fixes and the open issues of closed prompts | `--write` |
| `/cc proof-sweep` | Writes today's `Ops-PS<date>-Proof-Sweep.md` + issue: a batch of at most 15 free-hand proofs with a cursor, an unfinished sweep's unreached refs first (CC129) | yes |
| `/cc land-sweep` | CC55: writes today's `Ops-LS<date>-Land-Sweep.md` + issue: a batch of at most 15 stalled landings (salvage, rebase, needs owner) with a cursor (CC129) | yes |
| `/cc night-fixes` | Writes one NF fix prompt per new nightly failure | yes |
| `/cc tidy`, `sort`, `audit`, `issues`, `board-check`, `map-check` | Housekeeping: stale claims, misfiled prompts, data problems, GitHub mismatches; `tidy` closes closed prompts' open issues | `tidy`/`sort` yes |
| `/cc set / claim / run` | Move a prompt's status (`done --carry` opens an Owner to-do) / attach a session / claim for this session | yes |
| `/cc request(s)`, `deploy-plan`, `deploy-ready`, `deploy-check`, `deploy-run`, `hold`/`unhold` | The deploy queue and the one restart path (owner OK only) | `deploy-run` restarts |
| `/cc salvage [--module M] [--json]` | CC51: each stalled prompt and parked tree with its bucket (merged, ready, conflicting, uncommitted, stale), age, size, owning prompt and suggested outcome | no |
| `/cc doctor [--json] [--online]` | CC57: one PASS/WARN/FAIL/OFF line per check of this install (tools, config, settings, hooks, version, key files, Command Center, next.json, optional, memory, server), each problem with its `fix:`; exit 1 on any FAIL | no |
| `/cc where` | CC57: the config file in use, the project repo, its prompts folder, README and CLAUDE.md | no |
| `/cc watch <sid8\|ref> [--follow]` | CC138: what a session is doing now: its feed (header, now, waits, last 20 steps, scrubbed); `--follow` reprints on change | no |
| `/new-prompt <task>` / `/new-project <idea>` | CC57 (Fable): session-sized prompt files by the README rules, one issue each, the `run /full/path` lines / a plan, its modules and prompts | yes (prompts) |
| `/cc accept <ref>`, `drop <ref>`, `merge <ref> --into <ref2>` | CC78, the owner's answer to a prompt a session filed: it may start / skipped / superseded by an open one | yes |
| `/cc sbx-path`, `park` | Next sandbox path for a prompt / archive a parked worktree | `park --archive` |
| `/deploy` | The owner's restart: deploy-run with the owner's OK, detached | restarts |
| `/sessions` | Every session the hooks have seen (state, task, worktree, last commit) | no |
| `/night-time` | Starts tonight's full test run on main now (report-only) | runs tests |

## Layout

```
<repo>/<prompts.root>/                 e.g. docs/Prompts/
  README.md                            the board: intro + a generated block between <!-- status:begin/end -->
  _moved.json                          old path → new path for every prompt moved (`migrate`, `set`, `sort`), one hop
  <Module>/<Module>-00-README.md       the module index: free text + a generated status table between the markers
  <Module>/<Module>-<ID>-<Title>.md    one prompt = one session; its status lives in frontmatter
  <Module>/Pending/…  <Module>/Completed/…   with `status_folders` on: open prompts / done, skipped, superseded
  _batches/<date>-00-README.md         cross-module batch indexes moved in by `migrate`
```

Module = the folder, case-folded and passed through `module_aliases` (`Organization/` → `org-roles`), including one level
of sub-folders (`funnels/Completed/B1.md` is still a funnels prompt). For a prompt in a legacy folder (`legacy_globs`),
the module comes from the file-name prefix through `module_aliases` (`Sock → security`, `F3 → engine`, …) and the id from
the next token (`Funnels-B12-3-…` → `B12-3`, `01-Sock-…` → `01`). A file name is never changed by the tools, so links and
`find -name` keep working.

The same prompt saved twice counts once: a legacy copy, a `Funnels/` twin of `funnels/`, or a dated copy
(`…-Standard-10-28.md` next to `…-Standard.md`). The copy with frontmatter wins, then a root copy over a legacy one, then
the lower-case folder, then the shallower one; `set` edits that copy.

**Status folders.** A prompt filed under a `Completed/` sub-folder reads as `done` unless its frontmatter says `done`,
`skipped` or `superseded` (someone can file a finished prompt by hand). `Pending/` overrides nothing. With
`status_folders: true`, `set` also `git mv`s the prompt into `<Module>/Completed/` (done, skipped, superseded) or
`<Module>/Pending/` (every other status), records the move in `_moved.json` and commits old path, new path and the map
together. `sort` does the same for every prompt at once, leaving a `running` prompt whose session is live where it is
(its session's stored path stays valid until its own `set`). The Stop gate follows `_moved.json`, so a moved prompt still
gets its reminder. Tools find a module's folder through `module_folder` (case-folded name or alias; a capitalized
twin wins), so `Agents/` serves the `agents` module and nothing recreates a lower-case folder. Two different prompts that share an id but not a
name (`Comms-4-Consent-…` and `Comms-4-Verify-…`) are both kept.

## Frontmatter

Flat `key: value` lines (YAML-compatible; lists as `[a, b]`; a value a YAML reader would mistype, such as a commit
`0123456` or `no`, is quoted). The body below the closing `---` is never touched. Keys, in the order they are written:

| key | meaning |
|---|---|
| `module`, `id`, `order` | folder, short id, sort key in the module table (defaults: folder, from the name, the id) |
| `status` | `pending` ⚪ · `running` ▶ · `on-branch` ◐ (built, not landed) · `on-main` 🔵 (landed, deploy held) · `deployed` 🟡 (live, proof open) · `done` 🟢 · `blocked` 🔴 (owner) · `skipped` (refuted / do not run) · `superseded` (`notes: by …`) |
| `needs_owner`, `cost`, `depends_on` | what the owner must decide (`inbox`; "answered …" closes it), what the run costs (`inbox`, `proofs` rank it: free · unknown · paid), ids that must be done first: a bare `CRM6` is in the prompt's own module, `crm/CRM6` names another module's (CC48); a ref naming no prompt never clears (`waits on crm/CRM99 (no such prompt)`) |
| `session_id`, `commits`, `deployed`, `updated`, `notes` | who claimed it, every commit it shipped (`[sha, …]`; `set --commit` appends; the older single `commit:` is still read and folded in on the next `set`), when it went live, last change, one line |
| `progress` | how far a running prompt is: `"3/6"` or `"3/6 tests red"` (`set … running --progress 3/6`; a bare `3` takes the numbered items under `## Do` as its total). Shown in the view, `--module`, the module tables, the HTML and `--json` |
| `tests` | the verdict behind a landing: `"<SUMMARY line> · <results file> · <sha tested>"` (`set --tests`), `"<text> · <sha>"` (a value that is not an existing file is text, whatever its length; its first 300 characters are kept, CC11), or `"none: <why>"` (`--no-tests`, a docs/config landing). `deploy-plan` lists what it would ship without one |
| `tests_red` | CC52, the fail-first proof of an app-repo landing: `"<SUMMARY> · <red .json> · <merge base>"` (`set --red`: a `run_tests.py --out` run of the branch's test files on the merge base, one failing, BROKEN counts) or `"none: <why>"` (`--no-red`). `set … on-main` refuses a prompt with a commit in the prompts repo without one, unless it has `tests_red` already or lands `--no-tests`; hooks-repo prompts are exempt |
| `proof` | recommended for a new prompt (optional for old ones): what proves it live (script, probe account, cost); else `proofs` uses the first "live" bullet under `## Done when` |
| `proof_cmd`, `proof_account` | CC47: the free probe that proves it, as argv (a script under the live tree's `tests/browser/` or `tests/live_probes/`; `{out}` = its output dir), and the probe account(s) whose cookie it reads on stdin (318 320 321 322 323). Written with `set … --proof-cmd/--proof-account`, which refuses anything else; deploy-run runs it after the restart and sets done on a pass |
| `proof_class` | CC128: how the proof is done: `free-cmd`, `free-hand`, `paid`, `owner` or `event` (absent = guessed from the cost, `needs_owner`, `proof_cmd` and the proof text). CC129: `set … --proof-class <class>` writes it (any other value is refused) |
| `batch`, `cursor`, `carried`, `carried_out`, `carried_to` | CC129, on a generated proof or land sweep: the refs it owns (at most 15), the refs whose outcome is written (`set … running --cursor <ref>`), how many it carried in, the refs it handed to a newer sweep, and on a superseded one the sweep id its last unreached refs went to. Unreached = batch − cursor − carried_out. See "Batches" under the morning |
| `after`, `run_last` | optional: `[ID, …]` (or `module/ID`, CC48) that must be done first besides `depends_on`; `true` = not while another prompt of the module runs or is on a branch. Without them `next` reads "Run after <ID>" / "Run last" in the body (a quoted mention is not a hint) |
| `priority` | optional: `high` ranks first in `top`, `low` last; any other value is flagged and ignored (the owner's override, CC16) |
| `holder`, `branch` | CC108: `holder: laptop` + `branch: laptop/<name>` on a `pending` prompt = held for laptop hand work (`claim <ref> --laptop`; see "Laptop work"). `claim --release` removes both; `adopt-branch` removes `holder` and keeps `branch` (then the worktree's branch) |
| `filed_by`, `accepted` | CC78: the id of the session that filed this fix prompt, and `no` until `cc accept` writes `yes` (absent = `no`). The conductor does not start it before that, but for one exception (see "Fix prompts a session files") |
| `todo: confirm` | written by `migrate` when it could not read the old README row: check the status by hand |
| `issue` | the prompt's GitHub issue (an int, a quoted number or a list); one issue per prompt |

A file without frontmatter is `pending`. Progress = done + deployed over everything except skipped and superseded.
The view shows the status written (CC41): a live session on a prompt that is not `running` adds a marker,
`deployed · session live`, and never changes the status; a `running` prompt whose session is gone shows as `stalled`.
`--expect-status` and every guard read the frontmatter `status`. (Until CC41 a live session's `pending` prompt showed as
`running`.)

## Commands

```
python3 scripts/command_center.py                 # one screen (CC39): header, Needs you, Sessions, Work queue line, Top, Modules
python3 scripts/command_center.py work            # the session work (CC39): Stalled, Next up, Proofs owed, Parked, Parked N GB
python3 scripts/command_center.py --full          # the pre-CC39 view: every section, every action and proof paragraph
python3 scripts/command_center.py --module M      # every prompt of one module (order, id, status, owner, session, commit, updated, title)
python3 scripts/command_center.py --all           # every module, including skipped and superseded
python3 scripts/command_center.py --json          # for scripts (ops checks); --json --prompts adds every prompt with its frontmatter
python3 scripts/command_center.py --board         # rewrite the status block of every module README + the root board; prints what changed
python3 scripts/command_center.py --html          # write the HTML page now (prompts.html, default ~/.claude/session-tracker/command-center.html; CC19: rewritten by itself too)
python3 scripts/command_center.py set <ID|module/ID|file> <status> [--commit SHA]… [--deployed TS] [--notes TEXT | --add-note TEXT | --replace-notes TEXT] [--expect-status S] [--force WHY] [--needs-owner TEXT] [--proof TEXT]
                                  [--tests FILE|DIR|TEXT [--tested SHA] | --no-tests WHY] [--red FILE | --no-red WHY] [--progress N[/M] [text …]]
                                  [--clear KEY]… [--comment] [--close] [--no-commit] [--proof-class CLASS]
                                  a proof or land sweep: [--cursor REF] (CC129: REF of its batch: has its outcome written)
                                  done|skipped|superseded: [--dry-run] [--keep-worktree]; done: [--no-deploy WHY]
python3 scripts/command_center.py run <path|module/ID> [--no-commit]      # claim it for THIS session (CC35): the README's `run <path>`, typed in Bash
python3 scripts/command_center.py claim <ref> [--session SID] [--no-commit] # attach a live session by hand (running + session_id + its Stop gate),
                                                                          # or take over an on-branch/on-main/deployed prompt (CC14); SID defaults to this session (CC35)
python3 scripts/command_center.py claim <ref> --laptop laptop/<name> | claim <ref> --release   # hold a pending prompt for laptop hand work / give it back (CC108)
python3 scripts/command_center.py adopt-branch <ref> [--repo PATH] [--no-commit]   # a laptop hold's pushed branch → <worktree_root>/<module>-<id>-laptop, running under this session (CC108)
python3 scripts/command_center.py sbx-path [module/ID] [--session SID]     # /var/tmp/sbx-<module>-<ID>-<n> for a frozen sandbox copy (CC14), reserved (CC41)
python3 scripts/command_center.py conduct [--dry-run] [--json] | conduct on|off | conduct add|remove <ref> [--open] | conduct adopt <ref> [--dry-run] | conduct close | conduct --queue | conduct auto-start on|off | conduct auto-approve on|off | conduct auto-approve hold migration|restart-deploy|paid on|off  # one conductor tick: start next prompts as `claude --bg`, resume answered asks, flag stalls (CC60); sync the approval page (CC61)
python3 scripts/command_center.py accept <ref> | drop <ref> | merge <ref> --into <ref2>  # the owner's answer to a prompt a session filed (CC78)
python3 scripts/command_center.py priority [set <pattern>... | clear]  # the desk's start order: listed patterns first (owner 11-29)
python3 scripts/command_center.py park <worktree> [--archive]             # commits + uncommitted edits + stray files -> archive/<name>.*, checked, then remove (CC14/CC15)
python3 scripts/command_center.py deploy-check [--module M] [--json] [--apply [--no-commit]]
python3 scripts/command_center.py issues [--module M] [--fix [--no-commit]]
python3 scripts/command_center.py audit [--module M]      # exit 1 when it finds something
python3 scripts/command_center.py board-check             # the hand-written Status Board vs the prompts; exit 1 on a mismatch
python3 scripts/command_center.py board-markers [--no-commit]   # once: a generated Prompts: line in each module's board row
python3 scripts/command_center.py sort [--dry-run] [--no-commit]   # file every prompt under Completed/ or Pending/
python3 scripts/command_center.py top [N] [module] [--json]              # (`top 8 security`, either order, or --module M) the most important open prompts across modules, with why; default 10, reads only (/cc-top)
python3 scripts/command_center.py prompts pending|completed [--module M] [--status S]  # full paths by module; 1 = a prompt misfiled (/cc-prompts-pending [module], /cc-prompts-completed [module])
python3 scripts/command_center.py inbox [--module M] [--json]        # every open owner ask, by kind, longest waiting first
python3 scripts/command_center.py deploy-plan [--module M] [--json]  # guards, migrations, restart order, proofs: prints, runs nothing
python3 scripts/command_center.py deploy-ready [--module M] [--json] # OK or WAIT with every reason, and what would ship; exit 0/1
python3 scripts/command_center.py deploy-run --owner-ok "<the owner's words>" [--only STEP] [--dry-run] [--no-commit]
python3 scripts/command_center.py proofs [--module M] [--json]       # deployed prompts and what proves them, free first
python3 scripts/command_center.py proofs --run [REF] [--no-commit]   # CC47: run the owed proof_cmds now (same lock + guards)
python3 scripts/command_center.py next [module] [--parallel] [--json] # pending prompts that can start now, and why the rest wait (`next ops` = `next --module ops`)
python3 scripts/command_center.py migrate [--module M] [--dry-run] [--force]
```

The four planning commands read only (files, git, `systemctl show`): none restarts a unit, applies a migration,
spends credits, writes a file or starts a session.

`--json` lists `running`, `stalled` and `blocked` prompts with `updated`, `session_id` and `session_live`, so a check can
age a stalled prompt or spot a blocked one whose session is gone. `sessions` holds the Sessions rows (below) as
`{sid, sid8, state, age_s, waiting_on, prompt, unclaimed, branch, worktree, last_commit, task, usage}` (CC24: `usage`
= `{ctx, model, cost_today, code_edits}` from the usage cache, or null), `session_counts` the
header counts, `parked` the Parked prompts with their `tip` and `age_s`, and `stale_branches` the on-branch ones idle
3 days+ (shown under Stalled). CC18 adds `needs_you` (the Needs you items: `{kind, ref, rel, detail, action, age_s}`)
and `work_queue` (`{running, stalled, parked, proofs_owed, startable}`); every older key stays.

**The full view** (`--full`; the default view until CC39, which keeps it with the CC39 header) says what the owner does, then what sessions do, in 120 columns. Header: the stamp;
`Needs you: 1 restart plan · N deploy requests · N waiting · N held · N blocked · N decisions` (exactly the Needs you items; `Nothing
needs you` when there are none); `Sessions: N live · N working · N idle · N without a prompt · today $N` (CC24: today's
cost from the usage cache, the Plan week line's number); `Work queue: N running ·
N stalled · N parked · N proofs owed · N startable` (a zero is left out); then the Deploy, Plan week (CC23) and Disk
lines.

- **Needs you (N)**: numbered, each with its action on a `→` line, in this order: (CC21) one `verify` item while main's
  code has commits no `/verify` record covers (`run /verify: covers N commits (<sha9> <ID>, …)`, `→ run /verify, then
  verify_record.py`; first, since it unblocks every queued restart; the header counts it as `verify to run`), the open
  deploy requests that are not stale, as ONE **restart plan** item (CC22; see `request` below), or, with no readable
  unit map, one row per request (`→ deploy-ready --answer <id>`; a note cut at 100, `requests` has it whole),
  WAITING ON YOU sessions (`→ answer in
  session <sid8>`), owner holds (`→ unhold <ref>`), blocked prompts (`→ run <path> (after your OK)`, or the live session
  holding it), and decisions: an open prompt whose `needs_owner` is of kind `decision` and not `answered…` (`→ set <ref>
  --needs-owner "answered: <your words>"`, or the live session). A prompt shows once. The view lists the first 10
  decisions (not yet deployed first, longest waiting first) and says how many more `inbox` has. It replaces CC17's
  Inbox and Blocked on owner sections.
- **Sessions**: as below.
- **Work queue**: Stalled, each row with its action (a running prompt whose session ended: `→ claim <ref> --session
  <yours> to resume, or set <ref> on-branch` when it has commits (its `commits:`, or its worktree ahead of main), else
  `→ set <ref> pending`; on-branch 3 d+: `→ land it (merge --no-ff) or park <worktree> --archive`, naming the worktree
  only when it is a linked one, never a main tree); Top 5 (`top`); Next up (a dependency note shows `⚑ waits on …`);
  Parked; `Proofs owed: N deployed prompts (`proofs`)`; Parked, N GB.
- **Modules**: `[██████░░░░] 13/19 done · …` (10 cells); a module with every prompt finished and no live session
  collapses into the `Finished:` line.

Column widths follow the data (the module column is the longest module key + 1, at least 14; `module/ID` the longest
ref + 1, at most 28), and a line that would pass 120 continues on an indented line, cut at a word. `--module` prints
`# id status session updated issue title` (4/6/16/15/10/5/58, one space apart) with an indented second line per prompt
holding `⚑ owner: …`, `commits: …`, `notes: …` (and `issues: …` when two do not fit), each cut at 110.

**Ask kinds** (CC18, `ask_kind`): every `needs_owner` text is one of `decision` (a `?`, "decision", "question",
"which", "sign-off", "by you", "your own", or an "<x> OK" other than a deploy/restart OK: checked first, so "1
question + deploy OK" stays a decision), `deploy-ok` (names a deploy or restart OK), `dependency` ("waits on", "after …
lands", "… deployed first", "once … is done"), `proof` ("proof", "prove", "proven"), and `decision` for anything else
(the safe default). Only decisions reach Needs you; `top` counts a dependency or proof note as no owner ask; `audit`
flags one ("not an owner ask; move it to notes"). `deploy-check --apply` (and so `deploy-run`) clears a `deploy-ok`
`needs_owner` on each prompt it sets deployed, in the same commit.

**Sessions** (CC8: every live session, one list). Every live session (`pc.live_session_ids`: not ended, seen in the
last 2 h), WAITING ON YOU first (with the message it waits on, `waiting_reason`, or what it was doing, `on: <last_tool>`), then the
newest activity first. Each row shows its prompt (module, id, title) and that prompt's status, whatever it is
(`running`, `on-branch`, `deployed`, …), with `progress:`, the branch (or worktree) and the last commit. A session
with no prompt that named one (`prompt_mentioned`, or a task that resolves to a `pending`/`blocked` prompt) shows
`unclaimed: <module>/<ID> → command_center.py claim <module>/<ID> --session <sid8>`; one with none shows `no prompt`.
**Cost, context, model (CC24, 2026-11-08).** Each row adds `ctx 182k · opus · $74` (the session's latest call's
context = input + cache read + cache write, its model, its cost today with its subagents) and two flags: `⚠ past
300k: hand off and start fresh` (the existing 300k rule, no second threshold) and `⚠ Fable editing code` (a Fable
session with an Edit/MultiEdit/Write/NotebookEdit on a path not ending .md/.markdown/.rst/.txt since its last human
turn; owner rule 10-31). All of it comes from the usage cache's `sessions` block, written by `usage_cache.py refresh`
(cron */15): /cc never reads a transcript. **Cost today** = for each model, ccusage's cost for that model today, split
across every session that called it today by call units (input 1, cache read 0.1, 5-min cache write 1.25, 1-hour
write 2, output 5: the ratios every model's price list shares), so the live rows plus the ended sessions add up to
the header's `today $N`; a call repeated across files (`message.id` + `requestId`) counts once. A cache from another
day keeps ctx and model and drops the cost. A session newer than the last refresh shows nothing yet.
The `Sessions:` header line counts `N live · N working · N idle · N without a prompt` (running is on the Work queue
line); a WAITING row whose reason is the generic "Claude is waiting for your input" (or none) shows `on: <last tool>`,
without its `Tool: ` prefix, cut at 60; a module line counts a live
session on a prompt that is not `running` (A06, on-branch, 10-31) as `N active (<sid8>, <age>)`. `--html` has the
same card. A session is joined to a prompt by its `prompt_file`, by the prompt's `session_id`, or by a task whose
words claim it (`run X`); a task that only mentions a prompt (`look at X`) is no run.

**Parked** (report only): an `on-branch` prompt no live session holds whose `updated` (else the file's mtime) is 24 h
old or more (under 3 days), with its branch tip (the last sha in `commits:`) and age. Rerun its session or `set` its
real status. At 3 days+ (CC15) it moves under **Stalled** as `on-branch Nd, land or park`: land the branch, or `park`
its worktree.

`set` updates the frontmatter, regenerates that module's table and the board, and commits those files with a
pathspec (`docs(prompts): <module> <ID> → <status>`), because an uncommitted edit in a shared tree blocks any later
merge that touches the file. Setting a prompt `pending` or `blocked` also releases it from every session that held
it (its tracker `prompt_file` is cleared and the prompt goes into `released_prompts`), so the view stops showing it
running; a later claim takes it back. `--commit` repeats append every sha (`--commit A --commit B`); `--proof
"<text>"` writes `proof:`. `--no-commit` leaves the files for your own commit. `--needs-owner ""` and `--clear KEY`
remove a key (never `status` or `updated`). `--comment` posts one comment to the prompt's issue (`<module> <ID>: <old> →
<new> · commit · deployed · notes`); `--close` closes the issue with that comment and works only with `done`,
`skipped` or `superseded`. "Next up" is the first `pending` prompt per module by `order` whose `depends_on` are all done;
prompts that need nothing from the owner come first, the others are marked `⚑ needs owner: …`.

`claim` attaches a session that is live in the tracker (full id or a unique prefix) to a prompt: it writes `running` and
`session_id`, records the claim in the session's tracker file so its Stop gate applies, and commits. It refuses a gone
session, a prompt another live session holds, and anything past `blocked` (a prompt never moves backwards).
**Plan room on a claim (CC24; owner 11-07: warn, never refuse).** When the CC23 pace check warns (the Plan week
line's `⚠ ahead of pace`: used % more than 10 points past the share of the week gone), a claim, by `claim` (or a
takeover) or by a `run` message through the UserPromptSubmit hook, prints `plan room: 72% used on Thursday, 4
sessions running: consider waiting` (sessions = live in the tracker, the claimer included) and claims anyway. There
is no flag to bypass it, because nothing is blocked. The hook prints it on stdout, so the session reads it as
context; without a `usage` config, or on any error, nothing is printed.

**`deploy-check`** answers "is it live?" per unit. For each `on-main` and `deployed` prompt it reads every commit in
`commits:` (and the older `commit:`); it is live only when all of them are. It finds where each landed on main (the first first-parent commit that contains it: a branch commit lands at
its merge, not at its author time; CC12: a first-parent commit lands at the earliest time main's reflog held a tip
that contains it, so a commit that came in by a fast-forward lands then, not at its committer date: live 11-01 R3's
`6ba6cc1e1` read as landed 10-30 23:15; no reflog = the committer date), lists the files that landing brought (a merge named by its sha: its branch; a plain commit: only its own change, CC10, since
live 11-01 a main merged into a branch and fast-forwarded put main's own commits off the first-parent line), and maps them to units with the project's
map (`unit_map`; NeuroGenServer `scripts/deploy_units.json`, which `ops_drift.py` reads too: one map, owner decision
10-30). A file needs the units of every rule it matches; a `live_at_merge` rule (static files) is live when it lands;
a file no rule matches needs no unit. A unit counts when it started (`systemctl show`, read-only) after the latest
landing that needs it. States: **live** (every needed unit), **half** (some), **waiting** (none), **no-unit** (docs,
tests, scripts), **unchecked** (no commit, or a commit not on main, e.g. another repo's). `--apply` sets an `on-main`
prompt that is live to `deployed` with `deployed:` = the last needed unit's start, and commits; it never touches a
`deployed` prompt and never moves one back. A start time is the unit's latest start, so `live since` can be later than
the real moment. `--json` is what `ops_drift.py` reads for `drift-prompt-half-live-<module>-<id>` (half live > 24 h).

**`inbox`** lists every prompt with a `needs_owner` that is not done/skipped/superseded (an ask that starts with
"answered" is closed), grouped by ask kind (CC18): Decisions, Deploy OKs, Dependencies, Proofs, then "Answered by the
deploy" (a `deploy-ok` ask on a deployed prompt, with `set <ref> --needs-owner ""` as its paste), longest waiting first
in each (`--json` adds `kind` and `answered_by_deploy` per ask): `module/ID`, status, how long it waited (since
`updated`, else since the file last changed), its `cost`, the ask, and the line to paste (`run <path>` for a pending/blocked prompt;
`deploy-plan --module M` for an on-main one; `proofs --module M` for a deployed one; the holding session for a running
or on-branch one). It then lists, report only, Status Board clauses that say "owner" and name a prompt with no
`needs_owner`.

**`deploy-plan`** takes every `on-main` prompt and every `deployed` one that is half live or waiting (a later commit
not live yet), runs `deploy-check`'s logic on them and prints, in order: the prompts and the units each still waits
on; the migrations among their commits (files under `deploy.migrations`, one row per file from its newest commit,
CC12) to apply BY HAND first, and one at or below prod's `alembic_version` is shown apart as "already in
prod" (the config's `prod_revision` query; read-only; any error = "alembic_version unread" and the whole list stays:
R4b/R5 were listed 10-31 while prod was already at r5). Only while `alembic_version` is unread, one whose commit's
units all started after it landed is guessed to have run at boot and is shown apart (R4, 10-31); with prod read,
prod decides (CC12: live 11-01 R3's migration read as both "to apply" and "ran at boot" while prod lacked it). The walk parses `revision`/`down_revision` (merge tuples too)
in the migrations folder, never imports a file; "Not proven tested": every prompt it ships with no `tests:`, a tested sha that is
not on main, or a commit that landed after the tested sha; the guards; one restart step per unit in `deploy.order` that is needed
(a group's own command, e.g. `restart_web.sh` under the deploy lock, else `systemctl restart <unit>` per member), each
with the guards that must hold right before it (`before:`, e.g. 0 live calls before `-voice`) and its proofs; then
`deploy-check --apply` and the proofs owed. The project's steps live in the unit map's `deploy` block, not in code:

| `deploy` key | meaning |
|---|---|
| `migrations`, `migrate` | the migrations folder; how to apply one by hand (printed) |
| `guards` | `[{name, command, expect, before?}]`; no `before` = before the first restart |
| `order` | unit or group names in restart order; a needed unit not listed goes last |
| `restart` | `{group or unit: command, "*": "systemctl restart {unit}"}` |
| `proof`, `ready`, `after_each` | per unit (`{unit}` filled in); `{unit: its ready-line grep}`; after every step (health ×3) |

| `lock`, `freeze_file`, `proof_wait_s` | `deploy-run`'s lock (default `/run/lock/neurogen-aa-deploy.lock`); the freeze file the `/cc` line checks (default `/run/lock/neurogen-deploy-freeze`); how long a unit's start-time and ready-line proofs poll (default 120 s) |
| `ready_checks` | `deploy-ready`'s own checks: `min_available_mb` (default 1500), `locks` (files that must not be held, e.g. the sandbox lock; default none), `merge_state`, `dirty_units`, `migration_chain`, `main_line`, `verify` (booleans, default on), `landing_window_min` (default 10) |

Without a `deploy` block it uses the map's own unit order and plain `systemctl restart`, with a note.

**Commits in a second repo** (CC11). `commits:` may hold shas from any repo in `prompts.repos`
(`[{"name": "hooks", "path": "/opt/claude-code-hooks-mastery", "live_at_merge": true}]`). A sha that is not in the
project repo is looked up on each listed repo's own main line; it lands there, needs none of the map's units and, for a
`live_at_merge` repo (its hooks and scripts run from the tree), is live when it lands. `deploy-check`, `deploy-plan`
and `audit` show it as `hooks:<sha>`; only a sha found in no repo says `<sha> is not in any repo` (live 11-01: CC9 and
CC10 listed `c1c6ea0`, `fa7279d` … and could never read as live). The tracker credits a claimed prompt with its
session's commits in a listed repo too (the "only the prompts tree" skip applies to the project repo only).

**Rebased commits** (CC9). A sha in `commits:` that is not on main (the commit before a rebase, which the hook
recorded: R9's `0fa179e48`, 10-31) resolves to the main commit with the same `git patch-id`, else the same subject and
author. `deploy-check` and `deploy-plan` use the new sha and print `<old> → <new> (rebased)`; a resolved sha the prompt
already lists counts once. `audit` gives the `set … --commit <new>` line; nothing rewrites `commits:` on its own.

**`deploy-ready`** (CC9, read-only) is the answer to "is a deploy safe?". It runs every `deploy.guards` entry (a
`before:` guard only when its unit ships) and the `ready_checks`: free memory (`MemAvailable`) at or above the floor;
no `locks` file held (`flock -n`; a suite in the sandbox); no merge or rebase in progress in the live tree; no
uncommitted change the unit map maps to a unit or that is live at merge (static JS); every migration to apply chains
from prod's `alembic_version` or another shipped migration, with one head (prod unread = WAIT); no other live session
landing now (a pending git commit/merge snapshot in the repo, or a code commit recorded within `landing_window_min`;
the calling session and `docs(prompts):` status commits are skipped; CC11: so are, with `--answer <id>`, the requesting
session, and a commit whose files need no unit, such as tests or docs: live 11-01 07:42 A03's request waited on its own
one-file test commit); and (CC11, `main_line`, on by default) main's newest landing did not put a branch on its
first-parent line (see `audit`'s main-line check); and (CC12, `verify`, on by default, only while `board_gate.repo`
is set) a `/verify` record covers main's code, so the verify gate would let the restart through. CC21: under that
WAIT it lists the gap, oldest first: each commit on main's first-parent line after the newest record on main that
changes `board_gate.code_paths` (a `--no-ff` merge by its first-parent diff), as `<sha9> <subject> (<module>/<ID>)`,
the prompt whose `commits:` names it (or a commit the merge brought in), else `unclaimed`; the first 10, then `and N
more`; `--json` has it as `verify_gap`. `request` prints the same list when its `--verify` is not `PASS`. The gap is
empty whenever the gate passes (same net diff). One line per check (`OK  <name>` or
`WAIT: <name>: <detail>`), the verdict `Deploy: OK` / `Deploy: WAIT (<n> reasons)`, then what would ship (prompts,
units, migrations to apply, not proven tested). Exit 0 OK, 1 WAIT, 2 unit map unreadable.

**`deploy-run`** (CC9) is the one command that acts, run from the `/cc` session after the owner's OK, quoted in
`--owner-ok` (never a peer session's message). It refuses without the quote and when `deploy-ready` says WAIT; with
migrations to apply it prints `deploy.migrate` and the files and exits 3 (apply them by hand, then rerun; it never
runs a migration). Under the deploy lock (held elsewhere = exit 1) it runs each step of `deploy-plan` as its own
process with `NEUROGEN_DEPLOY_RUN=<id>` (a step's own `flock <lock>` prefix dropped: it already holds that lock), then
that step's proofs as separate reads: every member unit's `ActiveEnterTimestamp` at or after the step began, its ready
line (newer than the step when it carries a timestamp; a local stamp in the hour a DST fall-back repeats reads as the
later time, CC10), and `after_each` (`/api/health` ×3, all 200). A failed command
or proof stops it: it prints what is live and what is not, and `--only <step>` reruns one step. At the end it runs
`deploy-check --apply` and prints the `Tell:` lines. `--dry-run` prints every command in order and runs nothing (exit 1
on WAIT, 3 when migrations would stop it).

Each run writes `~/.claude/session-tracker/deploys/<id>.json` after every step: the owner's OK, the session, the plan,
per step its start, end, commands with exit codes and proofs with their output, the result and the prompts set
deployed. A file with no `end` is a run in progress (the restart gate below reads exactly that). `/cc` shows one line:
`Deploy: OK | WAIT (<first reason>) · last deploy <age>`, from the cheap checks only (freeze file, locks, merge state,
memory: no psql, no systemctl).

**`Tell:`**. After `deploy-run`, and after `deploy-check --apply` alone, one line per prompt set deployed:
`Tell: <session> · <module>/<ID> · owes: <its proof>` (`(no live session)` when its session ended). CC40: each line
is also written into that session's inbox (`(delivered to inbox)`), so SendMessage is only a nudge.

**`proofs`** lists `deployed` prompts (live, proof open) with their `proof:` line, else the first top-level bullet
under `## Done when` that says "live". Ranked by `cost` + `proof`: free ("session tokens only", "no AI credits",
"0 credits", "NO … build") first, then unknown (no cost stated), then paid (credits, `$`, a build; the larger `$` later),
then the longest deployed. A row with a `proof_cmd` ends `· auto: proof_cmd runs at deploy`.

**Proofs as code** (CC47, owner 11-16: 0-credit only, auto-close). After `deploy-check --apply` and AFTER the restart
window ends, `deploy-run` runs the `proof_cmd` of each prompt it set deployed (`prompt_proof.py`): serially, from the
live tree, under `/run/lock/neurogen-proof-run.lock` (and the browser walkers' lock for a Chrome probe), never while a
deploy guard fails (a NeuroGen AI build running, a freeze), never after a failed unit; 5 minutes each, then the probe's
process group is killed. A probe account's cookie comes from `ux_mint.py` through `vault_exec.sh` on a pipe (no
shell). A probe that imports `build_app` (it writes its own rows) runs under `vault_exec.sh` with
`NEUROGEN_SKIP_EVENTLET_MONKEYPATCH=1` (CC54); an HTTP-only probe gets no vault. `SELECT max(id) FROM ai_usage_logs`
is read (read-only) before and the new rows after. **Pass** = exit 0 and no new row on a probe account (rows of other users pass, by `user_id`):
`set <ref> done --proof "<cmd> exit 0 · ai_usage_logs max <id> unchanged · <log>" --close` (a live holder is told
instead). **Fail** (exit, timeout, a usage row on a probe account with its cost, a refused command): one short note
(the frontmatter stays under 4096 B), the last 20 log lines to its session's inbox, still owed. The output goes only to
`/var/log/neurogen-proofs/<date>/<module>-<ID>.log` (0600), never printed. `proofs --run [REF]` runs owed ones now;
it refuses while a restart window is open. Allowlist, probe accounts, paths and the limit: `prompts.proof_cmd`
(defaults in `prompt_proof.DEFAULTS`).

**`top [N]`** (CC16) ranks every open prompt across modules and says why each ranked there. `priority: high` comes
first and `low` last; then what is nearly done: a deploy request not yet done or on-main; on-branch or stalled; waiting
on the owner (`blocked`, or a real `needs_owner`); pending that can start; pending that waits on a `depends_on`/`after`;
deployed (proof owed). Ties go to the prompt that most unfinished prompts of its module wait on, then the oldest
`updated`. Running prompts have a session and are only counted. It does not check file overlap: `next` still decides
what can start in parallel.

**`next`** lists the pending prompts that can start now: every `depends_on`/`after` id done or deployed; not run-last
while another prompt of its module runs or is on a branch; no file shared with a running/on-branch prompt (its commits'
files and its live session's worktree changes, committed, uncommitted and untracked; the live tree itself is skipped)
or with a prompt the list already starts; no unit shared with one. A prompt's files are the backticked repo files its
body names: a bare file name counts when one tracked file has it; a path with a slash when it is a file from the root,
or else when one tracked file ends in it (CC38: `core/routes.py` is `modules/blueprints/core/routes.py`); folders and
globs do not. A name that matches two or more files is never guessed: `--json` lists it in the row's `unresolved`, and
the text view says it once, under "Not checked". The unit map's `parallel` block says what sharing is no conflict:
`shared_units` (units nearly every change restarts: NeuroGenServer `web`, `-celery`), `ignore` (globs everyone edits
or only reads: docs, `tests/known_failures.txt`; dropped on every side) and `ignore_mentions` (CC38: tools prompts
tell sessions to run, like `scripts/run_tests.py`: two prompts naming one are no conflict, but a running or on-branch
prompt that really edits it still holds every prompt that names it). Without `--parallel` it lists the first
startable prompt per module. Every other pending prompt is listed with why it waits.

**`issues`** reads `gh issue list --state all` and lists: prompts with no issue (with the issues whose title names
them), issues that name a prompt whose `issue:` doesn't list them, prompts named by several issues, state mismatches
(a done/skipped/superseded prompt with an open issue; a pending/running/blocked/on-branch one with a closed issue)
and `issue:` numbers GitHub doesn't have. An issue names a prompt by its body's `Prompt: <path>` line (old paths
resolve through `_moved.json`), else by its title, `[Module] ID: …` (`[API Connections] R7:` → connections R7).
`--fix` writes `issue:` only for a prompt without one that exactly one issue names. Nothing here creates an issue:
creating them is outward-facing, so the owner OKs the list first.

**`audit`** flags `on-main`/`deployed`/`done` with no commit, a `todo:` left over, a file whose `Pending/` or
`Completed/` folder disagrees with its status, a prompt with no id (so `set <module>/<ID>` can't reach it), an id two
live prompts share, a lower-case module folder holding prompts (module folders are capitalized), (CC8) two module
folders whose names differ only by case (`connections/` beside `Connections/`), every `kind: reference` file (skipped
by `scan`: the owner's audit report is no prompt), a `Pending/` file with no `id:` and no `## Do` (add `kind:
reference`?): all report only, it never moves or deletes the owner's files; and (CC7):
- an `on-main`/`deployed`/`done` prompt whose `notes:` still say queued/pending/waiting/todo/blocked;
- a `deployed` prompt with neither `proof:` nor a "live" bullet under `## Done when` (`proofs` can't say how to close it);
- a commit on main whose subject names a prompt (`#<issue>` or `<module> <ID>`), made since that prompt's first commit,
  that no prompt's `commits:` lists and no recorded merge brought in, with the `set … --commit <sha>` line that records
  it (report only: the prompt's owner runs it). Status commits (`docs(prompts):`) and, with a unit map, commits that
  need no unit (docs, tests) are skipped: deploy-check would not miss them. Live 10-31: R4's fix `766d43595` was never
  recorded, so deploy-check called R4 live while the fix waited on web.
- (CC10) `<module>/<ID>: <sha> "<subject>" names <other module>/<ID>`: a commit in a prompt's `commits:` whose subject
  names another prompt's id and not its own (an exact, case-sensitive token; a two-character id or one two modules share
  counts only with its module named; digit-only ids are ignored). Fix by editing `commits:` by hand. Live 11-01: R9
  lists M02's `280389595`;
  (CC11) not a hit: a merge subject (`Merge …` names the branch it merged); the prompt's own base id (`A04` for
  `A04b`); an alias of the prompt (its `aliases:` list, or a prompt of its module that lists the same sha:
  connections `01` and `C1`); a prompt of its own module when the subject's conventional scope `type(<scope>):` is
  that module (A03's `test(assistants): … A01's payer check`, owner's choice 11-01).
- (CC10) `map-check` gaps, one line per unit.
- (CC11) `main line: <sha> "<subject>" put a branch on main's first-parent line`: within `prompts.main_line_days`
  (default 3), a first-parent commit on main whose subject is `Merge branch 'main' into …`, or a reflog move of main
  whose old tip left the first-parent line (a custom merge message). That is main fast-forwarded to a branch that
  merged main (live 11-01 00:48: A03's `06ea8ab38` and `d328522f0`), which moves every main commit since the fork off
  the line. `origin/main` merged into main (the push-main sync) keeps main as its first parent and is not flagged.
  Land a branch from the live tree with `git merge --no-ff <branch>`; never fast-forward main to a branch that merged
  main, and never rewrite main to "fix" it. `deploy-ready` WAITs on it only while it is still main's newest landing
  (only status or prompts-tree commits after it).

**`hold <module>/<ID> --owner "<quote>"`** / **`unhold <module>/<ID>`** (CC10) write or remove
`hold: {"owner": "<quote>", "by": "<session id>", "at": "<ISO time>"}` in the prompt's frontmatter, as a status commit.
A hold is not a status: the prompt stays on-main, deployed and so on. While a prompt is held, `deploy-ready` prints
`WAIT: <module>/<ID> held by the owner ("<quote>")` when the prompt is in what would ship (on main, its units waiting),
`deploy-run` refuses through the same check even with `--owner-ok`, and `/cc` lists it under "Blocked on owner" with the
quote. A hold on a prompt that ships nothing makes no WAIT. Only the owner's words in the /cc session hold or unhold; a
peer's message never does. `hold` marks the prompt's open and answered deploy requests `held`; `unhold` reopens them.

**`request <module>/<ID> --verify PASS|none|diff-only --proof-cost <credits> [--note TEXT]`** / **`requests [--all] [--json]
[--close-stale]`** (CC10, CC20): the deploy-request queue. A peer session that wants a deploy runs `request`; both
`--verify` (what `/verify` covered of what ships) and `--proof-cost` (the live proof's credits, `0` allowed) are
required (exit 2 without them). CC40: it always prints `queued: the owner reads /cc; send nothing`: no recipient
session (the CC20 `send to:` target, chosen by `cc_at`, named the wrong session three times on 11-14), and the verdict
comes back to the requester's inbox. Each request is
a line in `<tracker>/deploys/requests.jsonl` (`{id, ts, session, prompt, note, state, verify, proof_cost, kind}`; the
session from `CLAUDE_SESSION_ID` / `CLAUDE_CODE_SESSION_ID`). Its row in Needs you and `requests` reads `verify PASS ·
proof 0.05 cr`; under the Needs you heading (terminal and page) and in `deploy-ready` the queued requests' total reads
`proofs: 4, 0.05 credits in all` (`, N without a cost` for requests from before CC20). `deploy-ready --answer <id>` also
prints that request's verify and proof cost. States: `open` → `answered` → `held` | `done`; a request for a held
prompt starts `held`. `requests` lists every request not done (`--all` adds done). `deploy-ready --answer <id>` records
its verdict on the request (`verdict`, `answered_at`, `answered_by`), prints `request <id> answered: …` and writes it
to the requester's inbox (CC40).
A real `deploy-run` marks the requests of every prompt it set deployed `done` with its deploy id; a dry run changes
nothing. A request still open or answered whose prompt is now `deployed` or `done` is stale (CC18): `requests` marks it
`stale (prompt deployed)`, Needs you and its header count leave it out, and `requests --close-stale` or `deploy-check
--apply` closes it (`state: done`, `deploy: "by status"`). `/cc` shows the open ones first in Needs you, oldest first.

**One restart plan, and `set` closes its requests (CC22, 2026-11-07).** On 11-07 four requests showed as four rows while
one plan covered them all. Needs you now shows the open requests as one item, `restart plan`, built by
`prompt_plan.merged_plan(requests, deploy_plan(...))`: `4 requests → web, celery, celery-beat` (each unit once, in the
map's `deploy.order`, web first; a unit name loses the prefix that is itself a web unit, `neurogenserver-`), then
`also ships: …` (steps `deploy-run` restarts for on-main prompts nobody requested: it ships all of main), `no restart
for …` (a requested prompt with nothing waiting) and `guard first: …` (a step's guard, the `-voice` live-calls line).
Its action is `deploy-run --owner-ok "<your words>"`; under it one `proof:` line per prompt (its `proof:`, the newest
request's proof cost, who asked and each note). The header counts it as `1 restart plan`; `--json` and the page carry
the same item (`requests`, `units`, `proofs` keys). `requests` still lists each request; `deploy-ready --answer <id>`
still answers one. `set <ref> deployed|done|skipped|superseded` closes that prompt's open and answered requests
(`state: done`, `deploy: "by set <status>"`) and prints ``deploy requests closed by `set`: <id> (<ref>)``; a held
request stays held. `requests --close-stale` stays for strays.
`requests --close <id> --owner "<words>"` (CC37) closes one request on the owner's words; an answered request
over 24 h old reads `stale: answered <date>, never run`. `proofs --legacy [--close --owner-ok "<words>"]` (CC37): the
proofs from before tracking, see "The owner's queue shrinks".
Every write takes `deploys/requests.lock` (fcntl) and rewrites the file atomically.

**`map-check [--unit U] [--map FILE] [--json]`** (CC10): does the unit map cover what each process loads. It reads
`deploy.entry` in the unit map, `{"<unit>": {"files": [entry files], "roots": [import roots]}}` (repo-relative; a root
is a folder on the process's sys.path, normally its WorkingDirectory; an `about` note is skipped). From the entry files
it follows `import X`, `from X import Y` (Y too when it is a submodule), relative imports and
`importlib.import_module("<constant>")` at any depth (imports inside functions count) to files under a root; a
package's `__init__.py` counts as loaded. Nothing is imported or run, and `tests/` is skipped. It prints every reached
file that no rule giving that unit matches, with one import chain (entry → … → file): a change there would not restart
the process that runs it. Modules loaded by name from data (`"pkg.mod:Class"` strings) are invisible to it: list them
as entry files. Exit 0 no gaps, 1 gaps or a missing entry file, 2 map unreadable / no `deploy.entry` / unknown `--unit`.
`--map` checks another map file (a proposed one) without editing the project's. `audit` adds one line per unit with
gaps. Live 11-01: `-channels` and `-voice` each reach ~970 backend files (models/** loads at startup) while their rules
covered 13 and 4; the owner put both on the `modules/**` rule.

**`board-check`** reads the hand-written board (`status_board`) and, for each table row whose first cell names a
module, splits its State cell into clauses (at `·`, `;`, `|`, parentheses; code spans dropped). A clause that names
a prompt id with only HELD/ON MAIN/merged/🔵 words, while the prompt is `deployed`/`done`, is flagged, and so is one
with only DEPLOYED/LIVE/🟢/🟡 words while the prompt is not live yet. Ranges (`H1-H6`) and bare numbers are skipped;
"live proof/walk/check" is not a status. It prints the rows and never edits the board's prose.

**`board-markers`** (owner OK 10-30) puts `<!-- prompts:<module> --><!-- /prompts -->` at the start of the State cell
of the first board row per module. From then on every `set`, `claim`, `deploy-check --apply` and `--board` rewrites
only the text between those markers: `**Prompts:** 🟢 9/12 done or deployed (… done, … deployed) · ▶ running … ·
🔵 on-main … · 🔴 blocked … · ⚪ N pending (next …).` It has no time stamp, so it changes only when a status does. It is
never written while the board has uncommitted edits (another session's lines would ride along in the pathspec commit);
the command then says so and the next run catches up. `board-check` ignores the generated text.

## `--html`: the page at parity with `/cc` (CC19, 2026-11-07)

`--html` writes `prompts.html` (default `~/.claude/session-tracker/command-center.html`) and prints its path. The page
is built from the same `view_sections(view)` as the terminal and `--json`, so the three never drift: header chips
(Needs you / Sessions / Work queue / Deploy / Disk, the header lines word for word; a WAIT or ⚠ chip is outlined red),
a numbered **Needs you** card (kind + age, ref, detail, and the line to paste in `<code>`; decisions capped at 10 with
"+ N more decisions: `inbox` lists every one"), **Sessions**, a **Work queue** card (Stalled with its action, Top 5,
Next up, Parked, Proofs owed, Parked GB), then one card per open module with its bar and a **Finished** card. No
external asset; light and dark; one column under 520 px.

**It refreshes itself** when `prompts.html` is set (without the key nothing writes the page but `--html`):
- `set`, `claim`, `hold`/`unhold`, `request`, `deploy-check --apply` and `deploy-run` rewrite it from a fresh view
  after they run (not with `--dry-run`). That costs one more view build (~5 s live). A failed rewrite prints
  `command center page not rewritten: …` on stderr and never changes the command's exit code.
- The Stop hook (`session_tracker.refresh_html_soon`, from `stop_gate`) starts one detached
  `command_center.py --html` when the page is 60 s old or more. It bumps the file's mtime first, so parallel sessions'
  Stops start one rewrite, and never waits for it. The page is never older than the last session turn (+ 60 s).
- The open page reloads itself every 120 s (`<meta http-equiv=refresh>`); the subtitle carries the stamp.

## Clean-up, disk report, restart window, handovers (CC14, 2026-11-02)

- **Done = proven live.** `set <ref> done` is refused unless the prompt is `deployed` (or `--no-deploy "<why>"` for
  docs or tooling no unit runs; it writes `deployed: none: <why>`) and has a `proof:` (or `--proof`). Live 11-02: M18
  was set done while on main, and deploy-ready left its P0 fix out of "prompts to ship".
- **Clean up on done.** `set … done|skipped|superseded`, after its commit, removes what the prompt left
  (`scripts/prompt_cleanup.py`): each worktree a session holding the prompt worked in, or whose HEAD is one of its
  `commits:` (or the branch side of a `--no-ff` landing merge), in the prompts repo and every `repos:` entry, then
  `git branch -d` its branch, then `<sbx_root>/sbx-<module>-<ID>*`. A worktree goes only when its HEAD is an ancestor of
  main, nothing is uncommitted, every untracked file is noise (`venv`, `__pycache__`, `.pytest_cache`,
  `discovery_reports/`, `tests/browser/artifacts/`, …) or byte-identical on main, no process has its cwd or a file open
  in it, and no other prompt's `proof:`/`tests:`/`notes:` names its path. Each REMOVE and KEEP prints its reason;
  `--dry-run` shows the plan and writes nothing; `--keep-worktree` skips it. `-D` only for a branch that landed under
  another sha (CC15: `git cherry` finds every commit on main, or `git merge-tree --write-tree main <head>` equals
  main's tree, i.e. a squash or cherry-pick landing); those count as merged.
- **Nightly disk report.** neurogenserver's `scripts/cleanup_dev_copies.py` (cron 04:30) applies the same rules to
  `/var/lib/neurogen-worktrees`, deletes merged branches with no worktree (`-d`, tip older than 3 days), reads
  `/var/tmp` + `/tmp` (report only, entries over 50 MB) and writes `disk_report.json`. `/cc` then shows a disk header
  (`Disk · / 74% · /tmp 96% ⚠ · report 11-03 04:30`; ⚠ at / >= 85 %, /tmp >= 90 %) and **Parked, N GB**: worktrees with
  unmerged commits untouched 7 days+, by prompt, oldest first.
- **Plan week and hygiene (CC23, 2026-11-07).** `scripts/usage_cache.py refresh` (cron, every 15 min) runs
  `ccusage daily --since <this plan week's Sunday> --breakdown --json`, measures MEMORY.md and `~/.claude/projects`,
  and atomically replaces `/var/lib/neurogen-ops/usage-cache.json` (daily cost by model, today's cost, `fetched`).
  `/cc`, `--html`, `--json` and the Stop hook only read that file; none runs ccusage or walks a directory.
  - `Plan week: $1,816 ≈ 85% used, ~$320 left · today $363`: used % = week cost ÷ `dollars_per_percent`; "left" is
    rounded to $10. **Pace warning**: ` ⚠ ahead of pace (week 36% gone)` when used % runs more than 10 points ahead of
    the share of the Sun–Sat week gone (a fast Tuesday warns; Friday at 70% does not). Past 100%: `~$0 left, over by
    $N`. A cache older than 30 min, or from last plan week, adds `(stale: usage refresher did not run)`; no cache yet
    reads `Plan week: no usage cache yet (stale: …)`.
  - **Hygiene, in the Disk line**: `· MEMORY.md 18 KB ⚠ (cap 10 KB) · projects 3.9 GB` (⚠ over `memory_md_cap_kb`;
    session logs are kept 365 days since 11-07, `cleanupPeriodDays`, so the projects size only grows).
  - `--json` carries `usage` (week_cost, pct, left, today_cost, week_gone_pct, ahead, stale, fetched, hygiene).
  - **Calibration**: `dollars_per_percent: 21.4` was measured 11-07 from two weeks of ccusage cost against the owner's
    plan meter (usage report artifact MLfjfhzeL2vGtHfpfm7oYv). When the line and the meter drift more than 3 points,
    re-measure: (ccusage cost of a finished week) ÷ (the meter's % for that week), and set it in the config.
  - **Crontab line** (installed with the owner's OK):
    `*/15 * * * * nice -n 10 /usr/bin/python3 /opt/claude-code-hooks-mastery/scripts/usage_cache.py refresh >> /var/log/neurogenserver/usage-cache.log 2>&1`.
    `usage_cache.py show` prints the line from the cache by hand.
- **Weekly usage digest (CC25, 2026-11-07).** `python3 scripts/token_usage_report.py --week [2026-11-01] [--json]`
  prints one plan week (no date = the current one; a date that is not the week's first day exits 2). Every call counts
  on its **own timestamp** (local Sun 00:00 to the next Sun), so a session that started before the week counts only
  its calls inside it; a call is counted once per `(message.id, requestId)` across all files; files under
  `/subagents/` are helper agents. Context = input + cache read + cache creation. Lines: calls, avg and largest
  context, % of calls over 300k / 400k, sessions past 300k of all (main + helper), helper share of cache reads, cache
  reads per output token, output by model, then cost by model (each model on its own line, Fable 5.1 included),
  $ per 1M output and plan % at `dollars_per_percent`. Cost comes from the CC23 cache, never re-priced; the cache
  holds the current plan week only, so an older week prints `cost: not in the usage cache`. `--days N` keeps its
  report, now counted per call too.
  - **Hourly, linked.** With `usage.digest` set (live: `/var/lib/neurogen-ops/usage-digest.json`), the same */15
    `refresh` rebuilds the digest when it is missing, from another week, or 55 min+ old (a scan takes ~35 s niced),
    writes the JSON and its text beside it (`usage-digest.txt`). A failed digest is logged and never fails the cache.
    `/cc --html` shows a **Usage this week** card from the JSON with a `file://` link to the text; the terminal `/cc`
    and `--json` show nothing new.
  - **Model and effort (CC133, 2026-12-10).** The digest adds a **by model and effort** table (turns, input =
    fresh + cache writes, output, cache read, cost) and a **rule** block under it, also in `--days` (cost `-`). Effort
    is the transcript line's `effort`, else the subagent's `agent-<id>.meta.json` `effort`, else `-`; `<synthetic>`
    calls are left out. Cost per row = the model's ccusage cost x that effort's share of the model's call units
    (`usage_cache.call_units`), so it is a split, not a price. The rule block (build model and effort from
    `prompt_conduct.config`, default `claude-opus-5-5`/`medium`): **code written** = transcripts (main or subagent)
    with an Edit/Write/NotebookEdit on a non-doc path in the window, and those edit calls, on the build model at the
    build effort / at another effort / on another model (a transcript with edits in two buckets counts in both; a
    tool call a resumed copy repeats counts once, by its id);
    **code-writing agent calls** = `Agent`/`Task` calls whose `subagent_type` is not read-only (`READ_ONLY_AGENTS`;
    none = general-purpose), with an effort (by value) or without, on opus / another model / none named. New JSON
    keys `by_model_effort` (list of `{model, effort, turns, input, output, cache_read, cost}`) and `rule`; every older
    key and line is unchanged, and a digest without the new keys prints as before.
    The live view: `/cc` session rows show `opus/medium` (the usage cache's last call now carries `effort`), and a
    conductor session at stage `build` whose last call ran at another effort than `build_effort` gets
    `⚠ build at high (rule: medium)`. Desk rows (`board.json` `sessions`) gain `model`, `effort`, `effort_off`, and
    the same mark at the end of `why`. `sessions.py` has a `model` column from the usage cache. Limits: the rule block
    cannot tell past conductor stages apart (a "build" there = a transcript that edited code); the live mark compares
    effort only and reads the last call, so a build between turns shows the effort of its latest call.

## Names, owed proofs, liveness, holder, stages, window (CC26, 2026-11-09)

- **Names.** `Tell:` lines (deploy-run, deploy-check `--apply`, the restart window) name each session as SendMessage
  reaches it: its Claude Code name (`~/.claude/sessions/*.json`), else the tracker's `name`, else `[sid8]`.
- **Owed proofs are recorded.** After `deploy-run` and `deploy-check --apply`, each prompt that run set `deployed`
  gets `proof_owed: <its deployed time>` (once, one docs commit; CC40: live holder or not), and the Tell line says
  `(no live session: proof_owed recorded)` when its holder is gone. `/cc` (terminal and `--html`) lists each one under **Proofs owed** with its
  age in days and what it owes; `set … done` (or any closed status) clears the key.
- **Liveness.** A tracker session that has not ended is live while its pid in `~/.claude/sessions` is alive, even
  past the 2 h `last_seen` cutoff (L16's holder waited on the owner and was counted dead). CC42: and a session whose
  file names a dead or reused pid is not live at all (see the CC42 section).
- **Holder.** (Until CC40) `request` sent to `prompts.deploy_coordinator` (a session name) when it is set, live and
  not the requester; else the newest live `/cc` user. `request` no longer names one; `cc_holder` stays for CC42. The requester is the env var's session and every session whose pid is
  an ancestor of the process (`prompt_ready.own_session_ids`).
- **Stage times.** Every status write adds `stages: {<status>: <iso>}` beside `updated`, keeping earlier stages.
- **Window length.** The restart window lasts Σ each step's expected time + 10 min, at least 15; a step's expected
  time is the longest of its unit's last 5 runs in `~/.claude/session-tracker/deploys/*.json`, else 180 s.
  `deploy-run --dry-run` prints `restart window would be N min; would tell: <names>`.

## The morning: proof sweep, queue, session start, issue comments (CC29, 2026-11-09)

Split by the owner on 11-09: the parts below landed in CC29; the night's fix prompts, the deploy-window results, the
tidy step and the `ops_watch` push are CC29b (next section). Logic in `scripts/prompt_morning.py`.

- **`proof-sweep [--date D] [--dry-run] [--no-issue] [--no-commit]`** writes one generated prompt,
  `Ops/Pending/Ops-PS<yyyymmdd>-Proof-Sweep.md` (`kind: proof-sweep`, `sweep_date:`). Each row says when it was
  deployed and how many days ago, whether its session was gone at deploy (`proof_owed`), and the proof on record, or
  "No proof written down". The rules are PS1's (the owner's 11-06 conditions verbatim, 0 credits). It creates the
  prompt's issue (`[Ops] PS<yyyymmdd>: morning proof sweep <date>`) and commits the file with a pathspec. The id, not
  the date, ends the file name, because `scan()` takes a trailing `-10-29` for a dated twin of one prompt.
- **Batches (CC129, 2026-12-10).** Before, a sweep listed every deployed prompt (160 on 12-09); no session finished
  one, and the next morning superseded it with its refs unreached. Now a sweep owns `batch:` (at most `BATCH_MAX` =
  15 refs) and `cursor:` (the refs whose outcome is written; `scripts/prompt_morning.py`):
  - Only class `free-hand` proofs are listed (`prompt_plan.proof_row`, CC128), oldest deploy first. The other
    classes are counted in one line, "Not in this batch: N owner, N paid, …: see `command_center.py proofs`", and a
    sweep never attempts them.
  - Per ref, exactly one of four outcomes is written with `set` before the next starts: done (`--proof … --close`),
    a fix prompt named in `--notes`, an owner question (`--needs-owner`), or a paid proof (`--proof-class paid`,
    a `set` flag checked against `PROOF_CLASSES`). Then `set ops/PS<date> running --cursor <ref>` appends the ref
    to `cursor:` (refused for a ref outside the batch) and sets `progress: n/<batch>`.
  - A session that runs short stops at a ref boundary and sets the sweep `pending`: the cursor is the handoff. A
    sweep is never `blocked` for a context limit. Cursor = batch → `set ops/PS<date> done`.
  - The next generator (`write_sweep`, shared with the land sweep): an older open sweep that is `running` or
    `blocked` and whose session is gone (`live_sid` None) goes back to `pending` with its batch and cursor, note
    "session <sid8> gone: back to pending with its cursor". One a live session holds is not touched, and its refs stay
    out of the new batch; so do the refs of an older sweep in any other status, and of one whose write fails (a
    session claimed it meanwhile: the batch is re-planned without it). Every older `pending` sweep gives its
    unreached, still-eligible refs first (oldest sweep first; a sweep from before CC129 with no `batch:` uses its
    `- **ref**` lines) and records them in `carried_out:`. Only when nothing is left to carry (a ref that is no
    longer eligible counts as resolved) does it become `superseded` with `carried_to: <new id>` and "superseded by
    <path>: N unreached refs carried to <new id>" (its issue closed with the same words); otherwise it stays
    `pending` with "N of M unreached carried to <new id>; K still to carry", and its remaining refs go first the
    next day. No sweep is superseded with refs unreached. The rest of the batch is filled oldest first. The new
    file is written first, then the older sweeps.
  - A ref in the `cursor:` of a sweep of the same kind dated within `RESWEEP_DAYS` = 7 days is skipped: its outcome
    stands. Refs over the cap stay in the pool for the next batch.
  - `--cursor` writes only if the cursor is still what `set` read, so two sessions moving it at once cannot lose
    one (the second is refused; run it again).
  - Today's own sweep: `pending` with an empty cursor is rewritten (its issue kept, the refs it carried in kept
    first); `pending` with a cursor was
    started, so it is left as it is (exit 0, says why); any other status means a session has it (exit 1).
  - The frontmatter's `carried:` counts the refs carried in; the morning summary, the `/cc` header and the report's
    "Today's sweep" name the batch ("sweep PS<date>: 15 refs, 3 carried"); "proofs owed" stays the full count.
- **Queue lanes** (`top`, `/cc-top`, the /cc Top 5) come before every other rule: a **fix task** (any open prompt
  with `fix_for: "<night> <node id>"`, which CC29b's night fix prompts write), then **today's proof sweep**, then the
  usual order. Rows carry `lane` (0, 1, 2).
- **Session start.** `.claude/hooks/session_start.py` adds `command_center.py morning --summary` (at most 8 lines:
  proofs owed, fix tasks, today's report, the top 3 as `run <path>`) to a new or cleared session's context. It has a
  5 s budget and fails silently; `CC_MORNING_SUMMARY=0` turns it off.
- **Issue comments.** `set` posts one comment to the prompt's issue on reaching `on-main`, `deployed` or `done`, and
  `deploy-check --apply` posts one for each prompt it sets `deployed`. Nothing is posted on a re-set of the same status
  or with `--no-comment`, and a failed post never fails the status change. Tests run with `CC_AUTO_COMMENT=0`
  (conftest).
- **`morning [--date D] [--write | --summary]`**: the report. `--write` saves `reports/morning/<date>.md` (hooks repo;
  `CC_MORNING_DIR` overrides). Its sections: Night (from the night's `/var/lib/neurogen-test/nightly/<night>.json` when it exists:
  the verdict, then each new failure and the merge/prompt that brought it), Deploys (CC29b), Proofs owed, today's
  sweep, and the top 5. When today's report exists, `/cc` and `--html` show a `Morning <date> · …` header line.

## The morning after the night: fix prompts, deploys, tidy, one line (CC29b, 2026-11-10)

The rest of CC29, once CC27's nights and CC28's deploy windows existed. Logic in `scripts/prompt_morning.py`,
`scripts/prompt_cleanup.py` (`tidy_plan`) and `scripts/morning_run.py`.

- **Which night.** A night is named for the evening it started, so a report on D reads `nightly/<D-1>.json`, or
  `<D>.json` when a night started after noon on D (it is then the newer one). Only `status: finished` is a night: a
  `dry-run` says so and a `running` one says it is still running. Neither files fix prompts.
- **`night-fixes [--date D | --night N] [--dry-run] [--no-issue] [--no-commit]`**: one prompt per entry of the finished
  night's `new_failures[]`, written as `<Module>/Pending/<Module>-NF<yyyymmdd><a|b…>-Fix-<test>.md`.
  - **Module:** the one of the prompt that brought the failure (`brought_by.prompt`, from the merge subject's `(L20,
    #916)`), else Ops.
  - **Frontmatter:** `kind: night-fix`, `fix_for: "nightly <night> <file>"` (the `top` fix lane), the first 20 node
    ids, `brought_by`, its own issue.
  - **Body:** the nodes, the tail, the trace, and how to reproduce (never bare).
  - **No duplicates:** a test file that already has an open fix prompt (same file in `fix_for`, not done, skipped or
    superseded) is skipped, so a second run files nothing. The ids end in a letter, not `-NN` (dated twin).
  - **The report** lists the fix prompts filed from its night under Night.
- **Deploys (last 24 h)** in the report:
  - Each CC28 window record (`~/.claude/session-tracker/deploys/windows/*.json`; `CC_WINDOW_RECORDS` overrides).
    A shipped one shows its deploy-run (`session: "window HH:MM"`), each unit's `ActiveEnterTimestamp` from its
    proofs, and its prompts. A waiting, skipped or failed one shows why and `needs`.
  - Each deploy run no window started: the owner's `/deploy`, with its units' start times.
- **`tidy [--dry-run] [--no-commit]`**:
  - `sort`;
  - every worktree of every repo through CC14's `keep_reason`, which keeps unlanded commits, uncommitted edits,
    untracked files not on main, in-use, locked and named-by-a-prompt trees. Tidy also keeps a live session's
    `worktree`/`last_cwd` and a prompt's `/var/tmp/sbx-<module>-<ID>-<n>` copy (its `set … done` removes it), and
    removes the rest, branch with `-d`;
  - leftover `sbx-nightly-*` copies, except while the night lock is held, which `lock_held` checks read-only and
    never creates;
  - `requests --close-stale`;
  - (CC43) a `STALE CLAIM` line per running prompt whose holder ended over a day ago: holder sid8, how long ago,
    its worktree's uncommitted-edit count and the `claim <ref> --session <yours>` line. Report only, dry or not.

  Every KEEP prints its reason. The first real dry run (11-10) would have removed 24 landed, clean worktrees.
- **`scripts/morning_run.py [--date D] [--again]`** runs `night-fixes`, `tidy`, `proof-sweep`, `land-sweep` (CC55) and `morning --write`
  in order, each in its own process, so one failure does not stop the rest. It then sends one line to the owner through
  `ops_watch.send()` (e-mail + the admin bell, under `vault_exec.sh` with NeuroGen's venv): `Morning <date>: <n> proofs
  owed … · night <date> <verdict>[ · FAILED: <steps>]`.
  - **Exit codes:** 0 when everything ran, 1 when a step or the push failed, and 3 while the night lock is held.
  - **Once a day:** if today's report is already written it does nothing, unless `--again`.
  - **Triggers:** `night_launch.sh` runs it in the night's own detached process as soon as `nightly.py test` ends.
    The root crontab `20 7 * * *` is the fallback. It is a separate script because `nightly.py` writes no prompt
    (CC27's test pins that).

## Affected tests by day, full suites at night, `/night-time` (CC27, 2026-11-09)

The owner's choice (11-09): a session's gate is the tests its change can break, run by day; the full suites run on
main at night as a **report-only** safety net, never a gate. Design: `/opt/neurogenserver/Documentation/
Nightly-Cycle-Design-2026-11-09.md` § "Revision 2026-11-09 22:50".

- **Day gate** (neurogenserver `scripts/affected_tests.py --out-dir D [--run --sbx "$(command_center.py sbx-path
  <module>/<ID>)"]`, from the session's worktree): changed files = merge-base(main, HEAD)..disk; picks changed tests,
  direct importers of changed modules (`--depth 2` reaches further), tests naming a changed file, tests under a changed
  sub-conftest. A module with over `--wide` (400) importers runs nothing now and says the night covers it; so does
  the top `tests/conftest.py`. `--run` classifies first (`scripts/classify_tests.py`: PURE / GUARDED / FULL), runs
  pure + guarded files in the jail and full files in a frozen copy of HEAD in the sandbox under the wave lock, and
  writes `results.json` that `set … --tests` reads. It refuses the live tree.
  **When the sandbox half never runs (CC44, #1121):** `--lock-wait SECONDS` (default 3 h) bounds the wait on the wave
  lock. When it runs out, one line says `sandbox lock not taken after <h> h (holder: <who>, queued: <n>): <N>
  full-app files NOT RUN` (holder and queue as deploy-ready reads them, `prompt_ready.lock_queue`). Those files are
  `NOT-RUN` in the tally and the results (never BROKEN), and the exit is 3. The frozen copy this run added is
  removed, but only while it is still that worktree at that HEAD, so the same `--sbx` works again. `set … --tests`
  refuses a NOT-RUN file and names the rerun: `affected_tests.py --out-dir D --full-only --sbx …` runs only the
  manifest's full-app files (same HEAD, else refused) and merges them with `D/pure.json` into `D/results.json`. A
  sandbox run with no results for any other reason prints its stderr tail. `--lock PATH` exists for tests and
  proofs only.
- **The night** (`scripts/nightly.py test`, root): `/run/lock/neurogen-nightly.lock`; worktree `nightly-<date>` at main;
  sandbox suite first, then pure + guarded files in chunks of 25 inside `scripts/nightly_jail.sh` (no network, no
  vault, no Postgres socket; `--selfcheck`); a BROKEN or `Connection refused` file reruns once; deadline 07:00 (what
  is left is `unfinished`). A failure absent from the last finished night is **new tonight** and is traced: the
  first-parent merges since that night that select the file are rerun at the merge and its first parent (≤ 5 runs a
  file); `brought_by` names the merge that flipped it. Out: `/var/lib/neurogen-test/nightly/<date>.json` (verdict
  `green | failures-known | new-failures | unfinished`) and `reports/nightly/<date>.md`; trees removed. It merges,
  pushes, restarts and writes no prompt (pinned by a test); fix prompts for new failures are CC29b's
  `night-fixes`, run by `morning_run.py` when the night ends.
- **Triggers.** The root crontab `0 21 * * * scripts/night_launch.sh --cron`, and the owner's **`/night-time`** ("when I
  go to bed"). Both go through `night_launch.sh`: `EXIT=started` (detached; log `/var/log/neurogenserver/
  nightly-<date>.log`), `EXIT=running` (the lock is held: progress lines), `EXIT=done-today` (`--again` reruns),
  `EXIT=failed`. A night started after midnight belongs to the evening before (`<date>` = now − 12 h).
- **Scratch night.** `nightly.py test --date scratch-… --ref <branch> --since <sha> --out-dir <elsewhere>
  --report-dir <elsewhere> --only FILES` rehearses on a branch without becoming the baseline (11-09: a deliberate
  failure was traced to its merge in 3 min).

## Worktrees never pile up (CC15, 2026-11-02)

On 11-02, 82 worktrees (20 GB) stayed forever: dirty mutation trees with no commits, trees no prompt owned, squash-landed
branches, on-branch work nobody landed.

- **Names.** Make a worktree under `/var/lib/neurogen-worktrees/` as `<module>-<ID>-<what>` (lower case, the claimed
  prompt's, e.g. `ops-cc15-hooks`) or `scratch-<what>` (mutation, rehearsal, diag). A PreToolUse hook
  (`session_tracker.worktree_name_gate`, config `prompts.worktree_root`) refuses any other name once per session and
  gives the right one. A mutation check removes its own scratch tree when it ends (`git worktree remove --force`).
- **Archive.** `park <worktree> [--archive]` (`prompt_cleanup.archive`) saves everything a tree would lose to
  `<archive_dir>/<name>.*`: `.patch` (`format-patch base..head`), `.uncommitted.diff` (`git diff --binary HEAD`),
  `.untracked.tar.gz` (untracked files that are not noise and not on main) and `.json` (path, repo, branch, base, head,
  files, the restore line). It applies them in a scratch worktree on `base` and compares content trees (HEAD + tracked
  edits + those untracked files, built in a throwaway index); only on a match does it remove the tree and `-D` its
  branch. It refuses on a mismatch (the files stay), a tree in use, or nothing to save. A taken name gets a
  `-YYYYMMDD-HHMMSS` suffix.
- **Nightly (04:30).** `cleanup_dev_copies.py --apply` archives and removes a tree that would lose work once it has
  been untouched 7 days (1 day for `scratch-*`), unless an **open** prompt (not done/skipped/superseded) names its path
  or branch, a live session works in it, or a process uses it. A finished prompt naming a tree no longer keeps it.
  Each one logs `ARCHIVE <GB> <path> -> <files> (<why>)` and lands in the report's `archived`. Merged, clean trees go
  after 3 days as before.
- **Restore.** Run the `restore` line of `/var/lib/neurogen-ops/archive/<name>.json`: `git worktree add -b <name>
  <path> <base>`, then `git am <name>.patch`, `git apply --binary <name>.uncommitted.diff`, `tar -xzf
  <name>.untracked.tar.gz -C <path>` (only the files it has).
- **Sandbox copies.** Name a frozen copy `$(command_center.py sbx-path)` (`/var/tmp/sbx-<module>-<ID>-<n>`):
  `run_sandboxed_tests.sh` removes it when its run ends (`--keep-root` keeps it for a rerun); `set … done` removes any
  left. Each call reserves its number (CC41): `os.mkdir` of `<tracker>/sbx-reservations/<name>` is the claim, so
  parallel calls get `-1`, `-2`, `-3`. `set … done` removes the prompt's reservations; `tidy` removes any over a day
  old whose copy does not exist, and such a number is handed out again.
- **One restart window.** `deploy-run` writes `restart_window` (owner quote, units, expires +15 min) before its first
  restart and removes it when the run ends, also on failure. Its `Tell:` lines tell every live session "restart window
  open until HH:MM" and then "deploy done" (or "deploy stopped"). While the file is open and not expired, the
  PreToolUse landing guard (`session_tracker.landing_guard`) refuses a `git commit`/`merge`/`cherry-pick`/`revert`/`am`
  on the prompts repo's main unless the commit touches only `Documentation/` or `reports/` (its pathspec, else what is
  staged); branches and worktrees pass. In `deploy-ready`'s "no session landing", a docs-only commit never counts
  (whatever the unit map says), a `command_center.py` call never counts as "is landing" (only a git commit/merge
  snapshot does), and a command that fails closes its snapshot (PostToolUseFailure).
- **Handovers.** `claim <ref> --session SID` on an `on-branch`/`on-main`/`deployed` prompt is a takeover: the status
  stays, `session_id` becomes the new session and the old one goes into `previous_sessions:`, so `deploy-run`'s and
  `deploy-check`'s `Tell:` lines reach the new session. Refused while the old session is live.

## The landing cache: `/cc` in seconds (CC32, 2026-11-13)

A bare `/cc` took 96 s on 11-13: the Needs-you restart plan ran `prompt_deploy.check` over all ~80 on-main and deployed
prompts, and asked git again on every run where each sha landed (`History.landing`) and what each rebased sha became
(`History.resolve`, which runs `git log -p` plus `patch-id`).

- **The cache.** `~/.claude/session-tracker/cache/landing.json` (the tracker dir's `cache/landing.json`;
  `CC_LANDING_CACHE=<path>` moves it, `CC_LANDING_CACHE=off` turns it off). Each repo has a section with three parts:
  `anchor` (main's tip when it was written), `landing` (ref → `{sha, landed, files}` of a sha that has landed) and
  `resolve` (ref → `[its full sha, the main commit it became]`). A top-level `files` part holds repo → ref → the
  commit's own files (`next`'s `touched`).
- **Never cached:** "not on main", "not in this repo", "its files could not be read", or a `resolve` that found
  nothing. A sha that has not landed yet is asked about again on every run.
- **Dropped whole** when a section's `anchor` is no longer on main's first-parent line, i.e. when main was rewritten.
  A file that can't be read or parsed counts as empty. Writes merge with what another run wrote meanwhile, then go
  through a tmp file and `os.replace`.
- **Drop it by hand:** delete `~/.claude/session-tracker/cache/landing.json`. It is only a cache, and the next run
  rebuilds it (one slow run, under 30 s for the view).
- **The view plans less.** The Needs-you restart plan (`restart_plan_item`) checks only the prompts with an open
  deploy request plus every `on-main` prompt: `deploy-run` ships all of main, so "also ships" still names their
  units. It uses `check(..., only=<rels>)`, the same function the full plan runs. `deploy-plan`, `deploy-ready`,
  `deploy-run` and `deploy-check` still check every prompt (they read the cache too, and a cached answer equals
  git's). One known gap: a *deployed* prompt with a later commit still waiting is not in the view's "also ships"
  unless it is requested. `deploy-plan` lists it.

## Right session, prompt and branch (CC33, 2026-11-13)

On 11-13 `/cc` told sessions to `set ops/AE1 pending` and `set ops/HF20 pending`. AE1's worktree had 7 uncommitted
edits, and HF20's branch was 3 commits ahead with 4 more edits. The fixes:

- **Stalled advice** (`stalled_action` → `prompt_work`) finds the prompt's own trees in the prompts repo and each
  `prompts.repos` entry. A tree matches by name (`<module>-<id>` or `<module>-<id>-*`, from the path's basename or the
  branch), by frontmatter `branch`/`worktree`, or because its session recorded it. Branches with no worktree count
  too. `prompt_cleanup.tree_work` reads each tree's commits ahead of main and its non-noise `git status` entries.
  `set … pending` is advised only when every tree is readable and empty and `commits:` is empty. Otherwise the advice
  is `claim … --session <yours> to resume, or park <tree> --archive`, plus what was found
  (`· ops-hf20-fa-version +3, 4 edits`). A tree git can't read shows `commits: unreadable ⚠`, never "nothing".
- **One session, several prompts.** `prompt_center.join` attaches a session to every running prompt whose
  frontmatter names it, not just the last one. The module line names each prompt (`HF14@8d837ce4 17m`) and flags a
  session holding two (`⚠ 8d837ce4: 2 prompts`).
- **Commit credit.** If a commit's subject names a prompt (`(Ops HF17, #1040)`, `(HF17, #1040)` or `ops/HF17`;
  `prompt_center.prompt_named_in` takes it only when exactly one prompt fits), the tracker adds the commit to that
  prompt's `commits:`. Otherwise it goes to the prompt the session holds, as before. The verify gap's
  `prompt_ready.gap_prompt` checks the subject first.
- **Worktree adoption.** A `cd` (or a new cwd) becomes a session's worktree only under `prompts.repo`, a
  `prompts.repos` path or `prompts.worktree_root`. Without a `prompts` block, any path still counts.
- **Unknown is not empty.** On a git error, `verify_gap` returns one `unreadable` row. The Needs-you line then reads
  `verify: unreadable ⚠ (git failed; run /verify to be safe)` instead of disappearing.
- **Clean-up on `done`** (`cleanup_after`) keeps any tree that another live session records as its worktree. On
  11-13, CC32's `done` removed CC33's freshly made tree, because that tree's HEAD was CC32's landing merge.
- **Parked owners** (neurogenserver `scripts/cleanup_dev_copies.prompt_of`): a frontmatter `worktree`/`branch`/
  `session_id` match comes first (`session_id` = a session that recorded the tree). After that, the old "mentions the
  path or branch" match is used. READMEs never own a tree, and open prompts come before closed ones.

## Writes finish, the commands sessions guess work (CC35, 2026-11-13)

Sessions wrapped `set`, `claim` and `request` in `timeout 60..170` (×160 in 11-03..11-13). A kill after the commit left the
GitHub comment, stale-request closing and clean-up undone (×4 seen). Sessions also made 347 `--help` calls on
commands whose obvious form failed.

- **Write first.** `set`, `claim`, `run`, a takeover and `request` write the frontmatter (atomic, `os.replace`),
  regenerate the tables and commit. All of that happens with SIGTERM/SIGINT/SIGHUP held (`signals_held`), so a kill
  waits until the commit is made. Then it prints `written: <path> <X → Y> <sha9>` (`request`: `written: request <id>
  <module/ID> <state>`).
- **Then the tail**, one bounded step at a time (`tail_step`, SIGALRM; `TAIL_SECONDS`: comment 30 s, requests 15,
  cleanup 120, plan-room 15, verify-gap 30, page 30). Each step prints `<step>: done`, `<step>: timed out after N s`
  or `<step>: FAILED (…)`, and the write's exit code stays as it was. The one exception: an asked-for `--comment`/`--close`
  that was not posted exits 1, as before. A kill during the tail prints `killed during <step>: … written and
  committed; rerun the same command to finish: <command>` and exits 128+signal.
- **The journal.** Whatever a `set` still owes (issue comments, stale requests, clean-up) is kept in
  `<tracker>/cc-tails/<module>-<ID>.json` and removed step by step as each one finishes. Re-running the same command
  (same arguments, the prompt still at that status) prints `written already: …: finishing what is owed (…)`, writes
  nothing and runs only those steps, so a comment is posted once. A different `set` carries an older unfinished
  comment along. A same-status re-set keeps the stage's first time (`stages:`).
- **CLI.**
  - `run <path|module/ID>` claims for the caller's own session.
  - `claim` finds the caller's id (`prompt_ready.own_session_ids`) when `--session` is left out.
  - A prompt is found by its absolute or repo-relative path too, or by a path from before it moved (`_moved.json`,
    then its file name).
  - `next ops` / `next --module ops`.
  - `top 8 security` / `top security 8` / `top security`.
  - `--progress 1/15 tests red` (the words after it are its text).
- **`--tests`** takes:
  - a `run_tests.py` `.txt` (its last `SUMMARY … | OK`), or its `--out` `.json`;
  - a `.txt` with no SUMMARY when a same-stem `.json` sits beside it;
  - `affected_tests.py`'s `DIR/results.json`;
  - a directory (its `results.json`, else the newest results file; when the newest run FAILed, it is refused).

  A refusal names these forms. For a directory it prints which file it read (`--tests: read … N min old`):
  `/var/lib/neurogen-test/results` is shared, so its newest run can be another session's.
- **`--red FILE` / `--no-red WHY`** (CC52): the fail-first proof, owed when an app-repo prompt (a commit of it resolves in
  the prompts repo) is set on-main. FILE is a `run_tests.py --out` `.json` (or the `.txt` beside it) of the branch's
  test files run on a checkout of the merge base (`merge-base C^1 C^2` of its merge commit; `C^1` of a plain commit).
  Refused: no `head_sha` (a `run_tests.py` from before CC52), a `head_sha` that is not the merge base (the refusal names
  it), nothing failing, or failing files the `--tests` `.json` did not run. How to make one: the Prompts README.
  Reviews follow the rules in `docs/agents.md` § Review rules (CC52).
- **Pipes.** `… | head` ends quietly (exit 0) instead of a BrokenPipeError traceback.

## Claims and sets never undo work (CC34, 2026-11-13)

A claim or a status change used to undo someone's work without a word: a `run` paste of a live session's prompt claimed
nothing but still pointed the session at it (Security I, F21, L28 on 11-13), `set` wrote `running` over an owner's
`superseded` (PS1 11-09), and `--notes` wiped L16's and L21E's migration and test facts (PS20261112). Now:

- **`run <path>` in a message** (the hook, `session_tracker._claim_prompt`): a pending, blocked or gone session's
  running prompt becomes `running` for this session, as before; an `on-branch`/`on-main`/`deployed` one whose session is
  gone is **taken over** (`prompt_center.take_over`: the status stays, the old session goes into `previous_sessions`).
  Anything else claims nothing and prints why into the session's context: `ops CC91 held by live 0027ace8 since
  <updated>: claim refused` or `ops CC94 is done: not claimable`. The session's `prompt_file` is set only when the claim
  took, so a later `run` of a free prompt still claims (the CC8 gate stays open).
- **A message naming two or more prompts** (`prompt_center.resolve_prompts`: every `.md` token) claims none and lists
  each with its `command_center.py claim <module>/<ID> --session <sid8>` line. One session runs one prompt.
- **Backward moves.** Since CC41 one order, `prompt_center.ORDER`: pending < running < on-branch < on-main < deployed <
  done. A move back along it (`on-main → on-branch`, `deployed → on-main`, `done → on-branch`, `on-branch → running`, …)
  and `superseded → anything` and `skipped → running|pending` are refused unless `--force "<why>"`; the why is appended
  to notes as `YYYY-MM-DD: forced X → Y: why`. `running → pending` (a claim given back, owner 11-14) passes, and so do
  moves to the side statuses `blocked`, `skipped`, `superseded` and out of `blocked`. `prompt_center.is_backward` is the
  rule, and `CLOSED` is derived from `STATUSES` (prompt_plan imports it; a deploy request's closed states are
  `prompt_requests.REQUEST_CLOSED`).
- **`--expect-status S`** refuses when the prompt is no longer `S` (checked against the scan and again inside the
  write, `set_status(expect=…)`). Use it when you decided on an older read. `X → Y` still prints on every change.
- **Notes.** `--notes "<text>"` appends `YYYY-MM-DD: text` (`; `-joined; CC41, it used to replace); `--add-note` is the
  same, kept as an alias. `--replace-notes` is the only replace, and prints `notes replaced; the old notes were: <old>`
  in full first. The three are exclusive.
- **One running prompt per session.** `claim`/`run` (and the hook's claim) of a second prompt warns:
  `warning: 8d837ce4 also runs zeta/HF14: … set zeta/HF14 on-branch … or pending`. Nothing is changed for you.
- **Worktree hook.** A `command_center.py claim|run <ref>` earlier in the same Bash command names the prompt the
  new worktree is checked against (the hook runs before the claim does). With no claim anywhere the block says "run the
  claim as its own step first". A session `prompt_file` whose prompt now names another session is stale: it is dropped
  from the session record and not used for the suggestion.

## The owner's queue shrinks (CC37, 2026-11-13)

On 11-13 the owner's queue only grew: 66 decisions (the oldest 11 days old), none of them escalated; 9 deploy requests
open, none of them in any morning report, and `20261108T121314-35c2` sat `answered` for 5 days; proofs owed mixed in
prompts deployed before proofs were tracked; and MEMORY.md was flagged at 20 KB on every view with nothing to act on.
Now:

- **Decisions past 7 days** (`DECISION_ESCALATE_S`) move up in Needs you, above the waiting sessions, oldest first, and
  read `decision ⏰ 8d` in the terminal and in `--html`. Their age is `_since` (`updated:`, else the file's mtime),
  so any `set` resets it. `DECISIONS_SHOWN` still caps how many are listed, and the old ones are listed first.
- **The morning report** opens with `## Open deploy requests (N)` and `## Decisions over 7 days (N)`, before
  `## Night`. A request line gives the id, prompt, age, the units its prompt waits on, `verify … · proof … cr`, and
  whether it is answered or open. A decision line gives the prompt, its age, its question (cut at 240 characters) and
  the `set <ref> --needs-owner "answered: <your words>"` line.
- **Answered but never run.** An `answered` request over 24 h old (`ANSWER_STALE_S`) reads
  `stale: answered <date>, never run` in `requests` and the report. It is also its own Needs-you item (`stale
  request`), with the action `requests --close <id> --owner "<your words>"`. That command closes the one request
  (`state: done`, `deploy: closed by owner`, `owner: <words>`). It refuses without `--owner`, for an unknown id, and
  for a request that is already done. Run it only on the owner's words in your own session.
- **Proofs from before tracking** (`prompt_morning.is_legacy`): a prompt that is deployed, has no `proof:` and no
  `proof_owed`, and was deployed before CC26's merge (`TRACKED_SINCE`, 2026-11-09 20:27, hooks `9f25441`) or has no
  readable deploy date. The report lists these under `### Deployed before proofs were tracked (M)`. The SessionStart
  summary and the /cc morning card count them too (`(11 before tracking)`).
- **`proofs --legacy`** lists them, oldest deploy first, and prints the one command the owner OKs:
  `proofs --legacy --close --owner-ok "<your words>"`. That runs `set <ref> done --proof "pre-tracking; owner OK
  <date>: <words>" --expect-status deployed --close` for each one: its own status commit, and its issue is closed. It
  refuses without `--owner-ok`. A prompt that moved since it was listed is skipped and named.
- **MEMORY.md over its cap** (measured by the usage cache, `usage_cache.memory_over`) is the last Needs-you item:
  `MEMORY.md 20 KB > 10 KB: move the oldest "Current work" lines to memory_index_more.md`. It is report only. /cc
  never edits a memory file; `scripts/memory_trim.py --apply` moves the lines (nightly, or by hand: CC50,
  `docs/memory.md`).

## One screen (CC39, 2026-11-14)

On 11-14 the bare `/cc` was 323 lines, 26,421 bytes and 120 columns wide (163 lines over 80), and cc.md had the model
echo it, so every line entered the transcript twice. Most of it was session work (Stalled 62 lines, Proofs owed ~90,
Parked GB ~30) and repeats (a waiting session in Needs you and in Sessions, a hint on every row, the restart plan's proof
paragraphs). Now the bare landing is at most 45 lines (`cc_render.LANDING_LINES`) and 100 columns:

- **Width**: `min(120, terminal columns)` on a TTY, else 100 (`PIPE_WIDTH`). Every landing line is cut by display
  columns (`cols`: East-Asian wide = 2) with `…`, never wrapped. Colour only on a TTY with `NO_COLOR` unset.
- **Header, 3 lines, each number once**: `Command center <stamp> · Needs you: …`; `Sessions N live · … · Queue N
  running · N stalled · …`; `Deploy: … · Plan week: … · today $N` (parts dropped from the right to fit). Then the
  disk line only past a ⚠ threshold, and `Morning <date> · report reports/morning/<date>.md` on the first bare landing
  of the day (`landing-seen.json` next to the CC32 landing cache; nothing written with `CC_LANDING_CACHE=off`).
- **Needs you** always prints in full: one heading per run of one kind carries its hint once (`Waiting → answer in that
  session`, `Blocked → … paste its run line after your OK`, `Decisions → set <ref> --needs-owner "answered: <your
  words>" …`), then one numbered line per item (1..n, no gap). The restart plan is 3 lines (requests → units and
  guards; proofs and credits, naming any over 5 cr; the `deploy-run --owner-ok` line). Decisions: 10 shown, then
  `+N more: inbox`.
- **Sessions**: `Sessions · K more live (M under Needs you)`, then each live session not already printed, with no `$`.
- **Work queue**: one line of drill-downs (`stalled & parked 3.5 GB: /cc work · proofs owed: proofs · startable:
  next`); its counts are in the header.
- **Top** gets the lines left (3-5 rows since CC45, refs already printed skipped), and **Modules** collapses to one line
  (`Modules: N with work · M more → --all (names)`) when its block does not fit. Owner decision 11-14: the owner's
  rows are never cut; what drops out is in `--full`, `work` and `top`.
- **Run lines (CC45, owner 11-15)**: under each blocked prompt and each shown decision with no live session, and under
  each Top row, `      → run <repo>/<rel>`: the absolute path, never cut (the terminal wraps it). A row with a live
  session gets none (answer it there; a `run` would take the prompt from its holder). Needs you and these lines may
  push the landing past 45 lines; the rest still fits, and Top keeps at least 3 rows (`TOP_MIN`).

`work` prints Stalled, Next up, Proofs owed, Parked and Parked N GB, each heading with its hint once and rows with only
the specifics; 3+ rows whose ids share a stem and a common word prefix or suffix collapse to one
(`ops/NF20261110… ×15 (a b c …): …`). It wraps at the width (session-facing, accuracy first). `--full` is the old view
rebuilt from the same rows. All wording lives in `scripts/cc_render.py` (`landing`, `work`, `full`, `render_json`,
`render_html`); `command_center.py` builds the data (`needs_you_rows`, `restart_plan_row`, `stalled_facts`) and
re-exports the moved helpers. `--json` keeps every key and adds `needs_you_rows` and `landing: {lines, width}`.
`prompt_morning.session_summary` no longer prints the report path; its picks use repo-relative paths.

## Each store read once; stale claims named (CC43, 2026-11-14)

Measured 11-14 on the live tree, one warm bare landing (before): 2.2-2.35 s; `requests.jsonl` opened 7 times, the unit
map 2, `~/.claude/sessions` scanned 6 times, 561 tracker files opened (560 on disk, 161 written in the last 7 days).
After (`ab4bf6b`): requests 1, unit map 1, sessions dir 2 scans, 187 tracker files; CPU per landing 2.29 → 1.97 s (median of 5, interleaved; wall time
on a loaded box is noise). Most of what is left is `prompt_plan.next_prompts` (`resolve_mentions`, ~1.6 s).
`prompt_ready._session_of` shares one sessions scan per 10 s; only an open prompt's `session_id` keeps an old tracker
file open (done, deployed, superseded and skipped prompts name no holder).

- **Once per `View`** (`command_center.View`): `view.requests` (re-read only when `requests.jsonl`'s mtime or size
  changed, so a write in the same command is seen), `view.unit_map()`, `view.claude_sessions` / `view.alive` /
  `view.live`. The four request filters (`stale_requests`, `open_requests`, `answered_stale`, `request_rows`) and
  `top` read `view.requests`; `pc.join` takes the view's `alive` set. Commands that write requests keep calling
  `prompt_requests.load()`.
- **Fewer tracker files**: `View` passes `load_sessions(dir, 7 d, keep=<every session_id a prompt names>)`: a tracker
  file unwritten for 7 days is not opened unless a prompt names its session. `--all` reads them all. Other callers of
  `load_sessions` (`sessions.py`, the tracker hook, `usage_cache`, `migrate`) are unchanged.
- **Landing cache hygiene**: a save by a run that used the `files` section drops each `files` entry no `landing` entry
  names (by its ref or its sha) and the run did not read or write (`touched()` caches running prompts' commits, which
  have no landing entry yet).
- **Stale claims**: `stale_claims(view)` = running prompts whose holder is not live and was last seen over 24 h ago
  (the prompt's `updated` when its tracker file is gone). `tidy` prints them (above); the landing's Queue line says
  `31 stalled (7 ended)` and `work`'s Stalled heading `7 holders ended > 1 d: tidy names them`. Nothing releases a claim or touches a
  worktree: a session (`claim … --session <yours>`) or the owner acts.

## The session inbox (CC40, 2026-11-14)

Every `Tell:` line, request verdict and restart-window notice used to be only printed: a model had to SendMessage
each one to a session name that changes (`formerNames`), and it landed only when the recipient's turn ended, so a
session that was mid-turn, renamed or ended missed it (11-14: `request` named the wrong session three times). The
commands now write the recipient's inbox themselves; SendMessage is an optional nudge.

- **Store.** `<tracker>/inbox/<session id>.jsonl` (`scripts/prompt_inbox.py`), one JSON object per message: `id, at,
  from, kind, ref, text, read_at`. Addressed by session id only. Every write takes the inbox's own `flock` and
  rewrites the file atomically (tmp + replace); read messages older than 14 days are pruned on write.
- **Senders.** `deploy-run` (`window`: restart window open, deploy done, deploy stopped, to every other live session;
  `proof`: each shipped prompt's holder, live or not), `deploy-check --apply` (`proof`), `deploy-ready --answer`
  (`request`: the verdict, to the requester), `hold` / `unhold` (`hold`: the prompt's holder and its requesters),
  `claim --session <other>` (`claim`) and `set` on a prompt another session holds (`status`). A command never writes
  its own session's inbox. The printed `Tell:` line stays and ends `(delivered to inbox)` when it was written.
- **Readers.** UserPromptSubmit prints the unread messages (context), and SessionStart adds them to
  `additionalContext` on startup, resume and clear: at most 10, newest last, then `+N more: command_center.py inbox
  --mine`; all are marked read. PreToolUse (Bash) adds only unread `window` messages, mid-turn, as
  `hookSpecificOutput.additionalContext` (never a permission decision). Every reader is fail-open: an unreadable or
  corrupt inbox prints nothing and never blocks a prompt or a tool call.
- **`inbox --mine [--json]`** lists this session's messages, read or not (and marks them read). `inbox` alone is still
  the owner's open asks.
- **Proof owed for every shipped prompt.** `deploy-run` and `deploy-check --apply` record `proof_owed` on each prompt
  they set deployed, whether its holder is live or not, and the holder's inbox gets the proof line.
- **Requests need no recipient.** `request` always queues and prints `queued`; it names no session and stores no
  `target` (`cc_holder` stays for CC42's coordinator setting; `cc_at` is unchanged). `deploy-ready --answer <id>`
  writes the verdict to the requester's inbox.
- **Follow-up requests.** `request … --kind follow-up` (default `deploy`) is an ops step `deploy-run` cannot do (a
  unit install). `set … deployed|done`, `--close-stale`, `deploy-check --apply` and `deploy-run` never close one, and
  it is not part of the restart plan; `deploy-plan` lists open ones under "Follow-up steps (by hand)". Only `requests
  --close <id> --owner "<words>" --proof "<what proves the step>"` closes it (11-14: L33's unit-install request
  20261114T094113-bbbf was closed by `set … deployed` before the install). `requests --reopen <id>` turns a done
  request back to open (its close is kept as `reopened_from`).

## What the hooks do

- **Claim.** On any message that names a prompt file while the session holds no prompt (CC8: not only the first; a
  session that holds one is never re-pointed by a later mention), the tracker marks that prompt `running` with the
  session id (and commits it with a pathspec when `commit_claims` is on) when a claim verb (`run`, `execute`, `start`)
  is among the first six words (`analyze and execute X`, `Run plan and execute X`) or the message is only a prompt
  path (backticks allowed). A question (`why is X stalled`, first word why/what/how/did/is/…) or a negation before the
  verb (`do not run X`) never claims. Only `pending`, `blocked` and `running`-with-a-dead-session prompts can be
  claimed; a prompt never moves backwards. A first message that merely mentions a prompt ("look at X.md", "review
  X.md") records `prompt_mentioned` and claims nothing; `claim` attaches such a session by hand. A path a terminal
  wrapped (`…-Attach⏎  ments.md`, A04 10-31) is joined back before matching, and a token that still matches nothing but
  is a unique prefix (≥ 20 characters) of one prompt's file name resolves to it. A claim scan costs about 60 ms (113
  prompts, 80 tracker files), once per message only while the session holds no prompt.
- **Commits.** Each commit a session's own command made in the prompts repo (or one of its worktrees) is appended to
  the claimed prompt's `commits:` (`pc.add_commits`: status and `updated` untouched; a prompt filed elsewhere since the
  claim is found through `_moved.json`), then committed with a pathspec as `docs(prompts): <module> <ID> commits +<sha>`
  when `commit_claims` is on. Skipped: status commits (`docs(prompts):`), commits touching only the prompts tree, and
  commits in other repos (deploy-check reads only the prompts repo; a hooks-repo prompt still uses `set --commit`).
  A failure is logged, never raised. Only what this session's command could make counts (CC9; live 10-31: M02's docs
  commit `280389595` landed in the shared tree while Connections ran `command_center.py set` and was credited to R9): a
  `command_center.py` call makes only status commits; `git commit -m <msg>` (also `-am`, `--message=`, a
  `$(cat <<'EOF' …)` heredoc) makes a commit with that subject, and with a `--` pathspec only files under those paths;
  merge, cherry-pick, revert, am and `-F` have no subject rule. A commit whose `Claude-Session:` trailer belongs to
  another live session is skipped; a session learns its own trailer from its first subject-matched commit. Rejected
  commits go to the session's `skipped_commits` (last 20, with the reason). A command that only mentions `git commit`
  (in an echo or a grep) records nothing.
- **Restart gate** (CC9, off until `prompts.deploy_coordinator` turns it on; CC42: on live as `{"mode": "command-center"}`). A PreToolUse Bash hook stops
  `scripts/restart_web.sh` and `systemctl restart|stop|start neurogenserver*` at the command word (top-level `restart_patterns`, beside `deploy_patterns`),
  so `systemctl show`/`status`/`is-active` and a mention in an argument pass. It lets the call through when the session
  is the coordinator (`{"session": …}` only; in command-center mode no session is); when the restart's own segment sets `NEUROGEN_DEPLOY_RUN=<id>` and `deploys/<id>.json` has no
  `end`; when it sets `NEUROGEN_DEPLOY_OVERRIDE="<reason>"` (appended to `deploys/overrides.jsonl`); or when every unit
  it names is down (an outage restart is never stopped; `restart_web.sh` names the three web units). An error reading
  `systemctl is-active` lets it through (logged). Otherwise (CC20 wording): "Queue a request: run
  `command_center.py request <module>/<ID> --verify PASS|none|diff-only --proof-cost <credits>` (it prints the request
  id and `send to: <session>`), then SendMessage that session `deploy request <module>/<ID> <request id>` (it answers
  with `deploy-ready`), or send nothing when it prints `queued`." (CC40: `request` always prints `queued`; the verdict
  comes to the requester's inbox.)
- **Verify gate** (owner 11-01, on whenever `board_gate.repo` is set). The same restarts, plus
  `command_center.py deploy-run` without `--dry-run` (it restarts units from Python, out of the hook's sight), are
  stopped while a `board_gate.code_paths` file changed on `board_gate.branch` since the newest record in
  `deploys/verified.jsonl` that the repo has. `/verify` ends with `scripts/verify_record.py --summary "<result>"`, which
  records the branch tip. The message names the files and the `git diff <sha>..main -- modules/` to verify. A down
  unit and `NEUROGEN_VERIFY_OVERRIDE="<reason>"` (logged with `kind: verify`) always pass; a hook error lets the call
  through (logged). Seeded 11-01 with a BASELINE record at `771071574` (main as live since the 07:43 restart).
- **Gate.** With `prompts.gate` on, a Stop is blocked once per session when the session claimed a prompt, has commits
  or deploys, and the prompt is still `running` under its id. The message names the `set` command. It never blocks a
  session that only stopped to ask a question (no commits), and a read error lets the stop through (logged).
  (CC10) While a background subagent is open (SubagentStart adds its `agent_id` to the session's `open_agents`,
  SubagentStop removes it; an entry older than 6 h counts as closed), the status and progress gates do not fire and
  do not spend their one block: a turn end while builders run is not the end of the work (live 11-01). (CC11) The
  board gate waits the same way; the claim gate is unchanged.
- **Progress gate.** After the status gate has had its one block, a later Stop is blocked once more when the prompt is
  still `running` under the session and the session committed code (not a status commit) after the prompt's `updated`
  (its claim or last `set`): it asks for `set … running --progress <done>/<total>`. The two never ask in the same stop.
  Message override: `prompts.progress_message`.
- **Claim gate** (CC8, last). A Stop is blocked once when the session holds no claimed prompt and made a code commit
  (not a status commit) or ran a deploy command: it asks to `claim <module>/<ID> --session <sid8>` (naming the prompt
  it mentioned, when it did) or to write one from the template in `Documentation/Prompts/README.md` and claim that. A
  session that only read, viewed (`/cc`, `/sessions`) or answered questions is never asked. Override:
  `prompts.claim_message`.

## Config

The `prompts` block of `~/.claude/session-tracker/config.json` (template: `.claude/hooks/utils/session_tracker.config.example.json`):

| key | meaning |
|---|---|
| `repo`, `root` | the project and the prompts folder inside it (required) |
| `legacy_globs` | folders still holding prompts not yet moved in (also what `migrate` moves) |
| `board`, `html` | the root board file; where `--html` writes (`html` set = the page rewrites itself, CC19) |
| `claim_verbs`, `commit_claims`, `gate`, `message` | the claim and gate behaviour above |
| `status_folders` | `true`: `set` files prompts under `Completed/` / `Pending/` (see Layout) |
| `module_aliases` | file-name prefix or folder name → module (`Sock → security`, `Organization → org-roles`), case-insensitive |
| `sync_lock`, `sync_every_hours` | an auto-commit daemon's lock file and cadence; `migrate` refuses to run near it |
| `unit_map`, `main_branch` | `deploy-check`: the project's path → unit map (repo-relative JSON) and the branch it lands on (default `main`) |
| `status_board` | `board-check`: the hand-written Status Board (repo-relative) |
| `deploy_coordinator` | (CC42, one shape, read by `prompt_center.deploy_coordinator` for both the restart gate and `cc_holder`) `{"mode": "command-center"}`: the gate is on and no session is exempt (restarts go through `deploy-run`; the live setting since 2026-11-15); `{"session": "<id or ≥8-char prefix>"}`: the gate is on, that session is exempt and holds /cc while live; a plain string (before CC42: a session name) is matched by name in `cc_holder` only, the gate stays off; unset = the gate is off. Off switch: remove the key (`config.json.bak-cc42-*` beside the config is the pre-CC42 copy) |
| `repos` | (CC11) other repos a prompt's `commits:` may name: `[{"name", "path", "live_at_merge", "branch"}]` (see Commits in a second repo) |
| `main_line_days` | (CC11) how far back `audit` and `deploy-ready` look for main fast-forwarded to a branch that merged main (default 3) |
| `restart_window` | (CC14) the restart-window file `deploy-run` writes and the landing guard reads (live: `/run/lock/neurogen-restart-window`); unset = no window |
| `usage` | (CC23) `{cache, dollars_per_percent, week_starts, week_starts_hour, memory_md, projects_dir, memory_md_cap_kb, ccusage, note}`; unset = no Plan week line. (CC25) `digest`: the hourly digest JSON path; unset = no digest, no card |
| `disk_report` | (CC14) the nightly `disk_report.json` (live: `/var/lib/neurogen-ops/disk_report.json`); unset = no disk header / Parked GB |
| `sbx_root`, `archive_dir` | (CC14) where `sbx-<module>-<ID>-<n>` copies live (default `/var/tmp`); where `park` writes archives (default `/var/lib/neurogen-ops/archive`) |
| `worktree_root` | (CC15) where new worktrees must be named `<module>-<id>-…` or `scratch-…` (live: `/var/lib/neurogen-worktrees`); unset = no name gate |
| `project_order` | (CC48) `[{"first": "crm", "then": "engine", "only": ["EC2", …], "until": ["CRM12", …]}]`: `next`, `top`, `status` and the module's Next hold the `then` prompts named in `only` (the whole module when omitted) as `held: crm first (n of m open)` until every `until` prompt of `first` (all of them when omitted) is done or deployed; a prompt an open `until` prompt waits on is never held (`not held: crm needs it (CRM16)`). It also orders `status` and the landing's Projects |
| `notify_cmd` | (CC56) the command that gets each owner push, as an argv list (`["curl", "-s", "-d", "@-", "https://ntfy.example/topic"]`), the message on stdin; exit 0 = sent. Unset or failing: the owner inbox (`<tracker>/inbox/owner-inbox.jsonl`) |
| `prod_revision` | `deploy-plan`: a read-only shell query printing prod's `alembic_version` head(s), e.g. `psql -h 127.0.0.1 -U postgres -d neurogenserver -tAc 'SELECT version_num FROM alembic_version'`; unset = "alembic_version unread" |

## Migration

`migrate` is idempotent. It `git mv`s every prompt and module README out of each legacy folder into `<root>/<module>/`
(batch `00-README.md` files go to `_batches/`), records the moves in `_moved.json`, adds frontmatter to each moved
prompt from its module README's table row (✅ DEPLOYED/LIVE → `deployed`, ✅ DONE or bare ✅ → `done`, 🔵/ON MAIN/HELD →
`on-main`, refuted → `skipped`, the first backticked sha after "main" → `commit`), marks a bare-id twin of a
module-prefixed prompt `superseded`, and writes `pending` + `todo: confirm` where no row matched. It inserts the markers
above the old `## Order` table (kept, marked frozen), points the README's handoff rule at `set`, rewrites each prompt's
`Paste:` line and the README's `Run `…`` example to the new path, leaves a one-line redirect `README.md` in each old
folder, and creates the board if missing. Pre-flight refuses (override with `--force`) on uncommitted changes under the
old folders, on live sessions running prompts that would move, and near the auto-sync. It never commits: it prints the
pathspec commit command. Old paths keep resolving through `_moved.json` and by file name, so sessions started before
the move still match.

## A live holder's prompt; writes under locks (CC41, 2026-11-14)

Live 11-14 (Security L33): while L33's session was live its frontmatter said `deployed`, yet /cc showed `running`,
`set … --expect-status deployed` was refused as "pending", and a `set` rebuilt `stages`. The cause: prompt_center read only
the first 4096 bytes (`HEAD_BYTES`), and L33's notes pushed the closing `---` past them (CRM2 the same day). The head
parsed as no frontmatter, so the prompt read as `pending` (shown `running` with its live session), and `set_status`
rebuilt `stages` and `commits` from an empty map. Now:

- **The head reads on** to the closing `---` (up to 64 KB, `FRONTMATTER_MAX_BYTES`): every reader (scan, `set`, claims,
  commit recording) sees the whole frontmatter, so `set` never drops `stages`, `commits`, `tests` or `deployed`.
- **A live holder's prompt.** `set` and `claim --session <other>` on a prompt whose `session_id` is another live
  session exit 2, write nothing and name the holder. `--force "<why>"` goes through: `YYYY-MM-DD: forced by <sid8>
  over <holder8>: <why>` goes into the notes (with the claim itself, for `claim`), and the holder's inbox gets a
  `forced` message. A refused attempt tells the holder nothing. A prompt with no live holder is settable by anyone.
  The holder test is `prompt_center.live_holder(meta, live, me)`; `live` is `view.live`, CC42's `is_live` rule.
- **Locks.** The Pending/Completed move runs inside the prompt's lock (`set_status(place_it=True)`; `place()` takes it
  itself); `_moved.json` is read, merged and replaced under its own lock; the restart-window file under
  `<window>.lock`; the landing cache's `save` under `<cache>.lock`; the worktree-name hook's session-file write under the
  session's lock, re-read inside it.
- **Wave lock first** (neurogenserver `scripts/affected_tests.py`): `run_full` adds the frozen copy only once it holds
  the wave lock (`flock … sh -c 'git worktree add … && exec run_sandboxed_tests.sh …'`), so a lock timeout leaves no copy
  and two runs never race on one path.

Tests: `python3 -m pytest tests -q` (pure; fixtures are synthetic).

## One liveness rule, the restart gate on, owner quotes checked (CC42, 2026-11-15)

Found 11-14: `pid_alive` only sent signal 0, so a reused pid kept an ended session live and its claims never went
stale; a crashed session stayed live up to 2 h; `/sessions` used the 2 h rule alone and disagreed with `/cc`. The
restart gate was off (no `prompts.deploy_coordinator`), and the gate and `cc_holder` read that key in two shapes. Owner
quotes were any non-empty text. `deploy-run` opened the restart window after its readiness check, and the auto-sync
cron ignored the window. Now:

- **Liveness: `prompt_center.is_live(session, now, alive)`**, the one rule for `/cc`, `/sessions`
  (`scripts/sessions.py`), the CC41 holder check, `request`'s holder, the claim hook and `usage_cache`. Live = not
  ended, and its process alive, or no `~/.claude/sessions` file for it and seen within 2 h. Process alive = the pid
  answers signal 0 and its start time (`/proc/<pid>/stat` field 22) equals the file's `procStart`; when either cannot
  be read, signal 0 alone decides (the old rule). `alive` is `process_states()`: `{sid: bool}` for every session
  with a file (False: its pid is dead or reused). `claude_sessions()` lists only the live files (`with_dead=True`:
  all of them, each with `_alive`), so a reused pid never maps to an old session in `own_session_ids` either.
- **Coordinator config** (see Config): `prompts.deploy_coordinator` is `{"mode": "command-center"}` (gate on, no
  session exempt: restarts go through `deploy-run`) or `{"session": "<id>"}` (gate on, that session exempt and the
  /cc holder). `prompt_center.deploy_coordinator(spec)` reads it for both the gate and `cc_holder`. Missing = off.
  The live config is `{"mode": "command-center"}` since 2026-11-15; to turn the gate off:
  `python3 -c 'import json,pathlib;p=pathlib.Path.home()/".claude/session-tracker/config.json";c=json.loads(p.read_text());c["prompts"].pop("deploy_coordinator",None);p.write_text(json.dumps(c,indent=2)+"\n")'`.
- **Owner quotes are checked** (`scripts/prompt_quote.py`). `deploy-run --owner-ok` (also with `--dry-run`),
  `hold --owner`, `unhold --owner` (new, required), `requests --close --owner`, `proofs --legacy --close --owner-ok`
  and `park --archive --owner` (new, required with `--archive`) exit 2 unless the words are in one of the owner's
  own messages in the calling session's transcript. The calling session is `prompt_ready.own_session_ids()` (the env
  var, or a session whose pid is an ancestor). Its transcript is the `transcript_path` the tracker now records
  from every hook payload, else `~/.claude/projects/*/<sid>.jsonl` (`CLAUDE_PROJECTS_DIR`). Counted: `type: user`
  lines with `origin.kind == "human"`, or no `origin` (older lines) and not hook or peer text, with
  `<system-reminder>` blocks cut out. Not counted: tool results, `isMeta`, compaction summaries, task
  notifications, peer messages. The match is case-folded with whitespace collapsed and curly quotes straightened.
  With no calling session (cron, the deploy windows under the standing OK) or no transcript, the check prints
  `owner quote not checked: … (standing-OK path)` and the command goes on as before.
- **Window before the check.** `deploy-run` writes the restart window (silently) before `prompt_ready.ready`, so no
  landing fits between the check and the restarts. A WAIT, migrations to apply or nothing to restart removes it again,
  unless a window was already open before this run (a CC36 rerun), which stays. On OK it is rewritten and every live
  session is told, as before. `--dry-run` writes none.
- **Auto-sync respects the window** (neurogenserver `scripts/git-auto-sync.sh` + `scripts/autosync_window_check.py`):
  while the window file exists and has not expired, staged non-docs paths are unstaged and left for the next run, and
  docs still commit.

Tests: `tests/test_command_center_cc42.py` (fake session files, a fake projects dir; the gate is fed its payload);
neurogenserver `tests/test_autosync_window_check.py` (a scratch repo; the .sh is never run). `tests/conftest.py`
points `CLAUDE_PROJECTS_DIR` at an empty dir for every test, so no test reads a real transcript.

## Close the loop (CC46)

Owner 11-16: 63 prompts sat at `deployed` because nobody owns a prompt between its deploy and done. CC46 names the
stage each one is in, ranks proofs honestly and closes what is already proven (analysis:
`reports/cc-analysis-2026-11-16.md`).

- **Flow.** `prompt_plan.flow` puts each open prompt in one stage. pending, running and blocked without an owner ask
  are *building*; on-branch is *landing*; on-main is *waits deploy*. A deployed prompt is *ready to close* when it ranks
  `proved`, *owner to-do* when it ranks `owner`, else *proving*. A blocked prompt with an owner ask or `kind:
  owner-todo` is *owner to-do*. The landing's fourth header line is `Flow: building N (oldest) · …` (short words when
  100 columns are too few); `flow` lists each stage, oldest first, with who acts next.
- **Proof ranks** (`prompt_plan.proof_rank`, order `proved, free, unknown, paid, owner`):
  - `proved`: the proof line records a pass (`LIVE … PASS`, `PS2026…`, `proven live`) with no FAIL and no part still
    owed. With an owner item it is a carry candidate.
  - `owner`: `OWED, waits on owner`, `needs_owner` set (not `no`, `no (…)`), a vault key, an owner build or OK.
  - Else the cost: a paid step that "goes to the owner first" is left out before ranking, so "0 credits for the fixes
    and probes (a paid live proof goes to the owner first)" is `free`; `~35 cr` is paid.
  - `tests/fixtures/cc46_live_proofs.json` pins the 63 rows of 11-16, each ranked by hand.
- **Top.** An on-main or deployed row says what it waits on (`waits deploy: web, celery`: the units its commits need, from git and the unit map,
  no `systemctl`; `on main, no unit to restart`; `live, proof owed (<rank>)`) and has no `run` line; it is never a CC29 fix-lane row, and the
  morning's "Top 3 to claim" skips it.
- **The night closes fixes** (`prompt_morning.night_closes`). A fix prompt (`kind: night-fix` or `fix_for:`) closes with
  `set done --proof "night <date> <sha>: PASS <files>" --close` when:
  - the night finished;
  - every test file its proof names is PASS in `<night>/results.json`;
  - every commit it lists is an ancestor of the night's `main_sha`.

  It must also be deployed, or on-main with every commit changing only `tests/` (then `--no-deploy "test-only
  change"`). A FAIL, EMPTY, missing file or night, or a commit not in that main keeps it open, with why; a live
  holder's prompt is left to its session. `morning --write` (what `morning_run.py` runs) closes them; `morning
  --dry-run` lists them; the report lists both.
- **Close + carry.** `set <ref> done --carry "<owner item>" --proof "<the proven part>"` writes
  `Ops/Pending/Ops-OT-<module>-<ID>.md` (`kind: owner-todo`, blocked, `needs_owner` = the item, `parent: <ref>`, its
  own issue with a `Prompt:` line). Then it sets the parent done and closes the parent's issue with a link to the new
  one. A re-run reuses the file. Needs you groups these as "Owner to-do (N)", after the decisions.
  `proofs --carry-candidates` lists the proven deployed prompts with an owner item: a session reviews each; nothing is
  carried automatically.
- **Issue tidy.** `tidy` (and `morning --write`) closes the open issue of each done, skipped or superseded prompt with a
  comment (`prompt_issues.audit` → `closed_open`); `--dry-run` lists them.
- **Aliases.** `.claude/commands/command-center.md` is "Same as /cc." with `cc.md`'s body, word for word (a test
  holds them equal).

Tests: `tests/test_command_center_cc46.py`.

## Project status, project order, prompt order (CC48)

Owner ask 2026-11-22: see each project's progress, what is running, what to run next, what holds a prompt back and
what can run at the same time, with "CRM first, then the Engine" built in.

- **Cross-module `depends_on`.** `depends_on` and `after` take `<module>/<ID>` (`crm/CRM6`); a bare `<ID>` stays in
  the prompt's own module. One resolver (`prompt_center.dep_key` / `unmet_deps` / `waits_text`) serves `next`, `top`
  and the module's Next (`prompt_center.progress`). Before CC48 each resolved only within the module, so a Funnels
  `depends_on: [CRM6]` never cleared. A ref that names no prompt reads `waits on crm/CRM99 (no such prompt)` and
  never clears. "Run after crm/CRM6" in a body counts too.
- **Project order.** The config's `prompts.project_order` rules (see Config), read by `prompt_center.project_holds`
  and `prompt_plan.holds_of`. A held prompt reads `held: crm first (n of m open)` in `next`, `top` (a wait, tier 4)
  and `status`, and is never a module's Next. Only `pending`/`blocked` prompts are held, not one already started.
  **Deadlock guard:** a prompt an open `until` prompt waits on, directly or through others, in any module, is never
  held. Live rule (owner 11-22): `{first: crm, then: engine, only: [EC2, EC3, EC4, EC5], until: [CRM12, CRM12b,
  CRM13, CRM14, CRM15, CRM16, CRM17, CRM18, CRM19, CRM20, CRM22, CRM22-S, CRM23]}`. CRM16 depends on
  `engine/EC2` and `engine/EC3`, so those two run and EC4/EC5 wait.
- **Prompt order.** Within a project, **Run next** is the startable prompt with the lowest `order:` (`next
  --parallel`: deps done, not held, no file or unit overlap with a running, on-branch or listed prompt). Every
  other startable prompt is under **Can also start now**. Each has its full `run <path>` line.
- **`status [module] [--module M] [--json]`** (`/cc-status`, `/cc status`). One module shows:
  - a header: done/total bar, stage counts from `flow`, the project-order rule on it (holds, or what it waits on);
  - **Running now**: ref, session, age, `progress:`;
  - **Run next**, then **Can also start now**;
  - **Held back**: deps, project order, overlaps (the first 2, then `+n more overlaps`), and blocked prompts with
    their notes;
  - **Waiting on land / deploy / proof / owner**: the `flow` stages after building, with the open deploy request
    (`req 8e3c open`), the proof rank or the owner item.

  No module: one line per project with open work, the `project_order` modules first. Reads only.
- **Plain `/cc`.** A **Projects** block under the header: the `project_order` projects, then those with a prompt
  running, at most 6 (`PROJECTS_SHOWN`), one clipped line each, with how many more `status` lists. No rule and
  nothing running: no block.

Tests: `tests/test_command_center_cc48.py`.

## Salvage pass over stale work (CC51, 2026-11-23)

Idea copied from ECC's worktree lifecycle and stale-PR salvage ledger (nothing installed).
`salvage [--module M] [--json]` only reads. It lists one row per stalled prompt (running with its session gone, or
on-branch 3 d+ with none), plus one per parked tree in the disk report (CC33b names the tree's owning prompt) that no
stalled prompt already shows. A tree that two prompts share counts its size once.

Each tree, branch or recorded tip sha goes in one bucket (`scripts/prompt_salvage.py`):

- **merged**: `landed()`: an ancestor, patch-equivalent, or a merge would add nothing.
- **uncommitted**: edits that are not noise. This is checked first, so a merged tree with edits still holds work.
- **conflicting**: `git merge-tree` predicts a conflict.
- **ready**: clean, ahead, no conflict, and the last commit is under 7 days old.
- **stale**: the same as ready, but with no commit for 7 days.
- **unknown**: git could not answer. Never read as ready.
- **none**: nothing on it.

Each row gets one suggested outcome:

- **needs owner**: any prompt with an open owner ask (`needs_owner`), whatever its bucket.
- **salvage** (land it): ready.
- **already present**: merged.
- **superseded**: stale, and the prompt is on-main, deployed or closed.
- **skip**: nothing on it, so release the claim.
- **rebase** (CC55): conflicting, and the prompt is open. A session merges main in, resolves and lands.
- **salvage** also (CC55): stale, and the prompt is open. A session merges main in, reruns the affected tests and lands.
- **needs owner** also: uncommitted or unknown work, or a tree no open prompt owns.

A prompt takes the worst outcome among its trees. Each row names its next step, for example `run <full path>`,
`tidy`, `set … pending`, or an owner-batch `park … --archive --owner`. Nothing runs it.

The merge preview (`prompt_cleanup.merge_preview`) writes its objects into a scratch object store and reads the
repo's own store as an alternate. It never checks out, merges or writes. `landed()` uses it too, so `tidy` and
`set … done` no longer leave loose merge objects behind.

Tests: `tests/test_command_center_cc51.py`.

## Finish before start (CC55, 2026-11-24)

Owner, 11-23: "too many prompts landing and waiting deploy, some for over 7 days, it's unacceptable". The causes
were in `/cc` itself:

- **No-unit work leaves waits deploy.** `deploy-check --apply` also sets an on-main prompt that no unit runs (docs,
  tests, scripts: state `no-unit`) deployed, with `deployed:` its landing time. Before, it stayed on-main forever
  (NF20261113k/km, CC33b). `tidy` and `morning --write` apply it too (`apply_no_unit`: no-unit ones only; a `live`
  one is its deploy's to set), so a window that WAITs no longer holds it.
- **The night closes no-unit fixes** (`prompt_morning.night_closes`):
  - "No unit runs it" comes from the unit map (`prompt_deploy.needs`), with `tests/`-only as the fallback when there
    is no map. Such a fix closes `--no-deploy "no unit runs it"`.
  - An on-main fix that needs units is listed as `waits deploy of <units>`. It used to be skipped silently.
  - A file passes node by node (`file_passed`). That means PASS, or KNOWN-FAILURES with no new failure where the
    prompt's `nodes:` in that file are none of its known failures. NF20261120a's file carried another test's known
    failure.
  - The newest finished night since the prompt's on-main (or current) stage whose main holds its commits decides. An
    unfinished or missed night no longer holds a proven fix another day.
- **Stalled landings go to a session.** `salvage` says `salvage` for a stale branch of an open prompt and `rebase`
  for a conflicting one (above). Each next step names the branch and worktree. 26 of 32 rows were "needs owner"
  before.
- **`land-sweep [--date D] [--dry-run] [--no-issue] [--no-commit]`** writes `Ops/Pending/Ops-LS<yyyymmdd>-Land-Sweep.md`
  (`kind: land-sweep`, `sweep_date:`) and its issue. It lists a batch of at most 15 stalled prompts of the salvage
  pass (CC129): salvage first, then rebase, then needs owner (with the question), oldest first. Each row carries its
  full `run` line. It follows the proof sweep's batch rules (`write_sweep`, above): `batch:` and `cursor:`, an
  unfinished sweep's unreached refs first and that sweep `superseded` with `carried_to:`, a gone session's sweep
  back to `pending`, a live-held one untouched, the 7-day cursor skip, and a claimed one never rewritten (exit 1).
  Each landing ends with its concrete next command written into THAT prompt's notes (`LS<date> next: cc conduct add
  <ref>`, `… adopt <ref>` for a laptop branch (`adopt-branch`), `… owner applies migration <revision>`), then
  `set ops/LS<date> running --cursor <ref>`. The sweep only writes these commands; it runs none of them. Its
  session triages: no merge, no restart. Each landing is one fresh
  session. The morning chain writes it after the proof sweep.
- **Finish first.** In `status <module>`, a branch that no session has held for 3 days and whose salvage outcome is
  `salvage` or `rebase` is **Run next** ("land it"), oldest first. An owner question, uncommitted work or an unknown
  bucket keeps it out. The module's new work moves to Can also start. The git check runs only when such a branch exists.
- **Late marks.** In `flow`, a landing older than 3 days and a waits-deploy older than 1 day carry `⚠`, and each
  stage header counts them (`⚠ N late`). `status` Waiting rows carry the same mark (`prompt_plan.LATE_S`, `is_late`).

Tests: `tests/test_command_center_cc55.py`.

## A live "what's next": the status line and one push per change (CC56, 2026-11-27)

The owner sees what's next without typing `/cc-status` (each call costs a turn of context) and without opening the
page (a file on the server).

- **The cache.** `prompt_next.refresh` writes `<tracker>/next.json` atomically (tmp + `os.replace`): `next` (the
  full path of the morning's first Top pick), `next_ref`, `runnable` (`next --parallel`'s Can start now) and `runnable_paths` (ref → full path, the push's `run <path>`), `proofs_owed`
  (the morning's count), `deploy` (`next` window `HH:MM`, None when windows are off; `last` window record: window,
  start, result, needs, why), `requests_waiting` (open restart requests), `night` (last finished night: date,
  new_failures, known, files), `updated`, `sent` (push keys, last 200).
- **Writers.** Every command that refreshes the page (`set`, `claim`/`run`, `request`, `deploy-run`, `night-fixes`,
  `tidy`, …; never a `--dry-run`) as a bounded tail step; `command_center.py next-cache` from cron every 10 min, after
  each deploy window's record (`deploy_windows.refresh_next`) and last in the night chain (`night_launch.sh`).
  `CC_NEXT_CACHE=0` turns the tail step off (the tests' conftest sets it).
- **The status line.** `.claude/status_lines/status_line_v6.py` `next_segment` reads `next.json` only (no git, no
  command center import) and appends `next: <prompt> · N proofs owed · deploy HH:MM OK|WAIT|FAILED [· night N red]`;
  the deploy word is how the last window ended. Over 30 min old: `next: stale`. No file: no segment.
- **Push.** Each owner fact is a key: `runnable:<ref>`, `window:<start>:<result>` (a window that WAITs, fails or needs
  the owner), `request:<id>`, `night:<date>:new-failures`. A key not in the previous cache's `sent` is sent once, via
  `notify_cmd` or the owner inbox (`prompt_inbox`, id `owner-inbox`), and kept in `sent`. The first cache ever written
  only records what is true (no flood). Messages carry refs, paths, counts and commands only: never a secret or a
  customer name.

Tests: `tests/test_command_center_cc56.py`.

## Doctor, `where`, `/new-prompt`, `/new-project` (CC57, 2026-11-27)

Owner 11-27: "any features should be built internally first and then to Control Tower". These came from Control Tower
(TW1-TW3, v0.4.0 `8d65e3d`); from now on a feature lands here first and a TW prompt mirrors it.

- **`command_center.py doctor`** (`scripts/cc_doctor.py`): what is wrong with this install, one line per check, PASS,
  WARN, FAIL or OFF (not set up), every WARN and FAIL followed by its `fix:` line; exit 0 with no FAIL, 1 with any;
  `--json` for scripts, `--online` adds the GitHub `issues` check. It runs before the config is read, so a broken
  config is diagnosed, not refused. Read-only (the Command Center checks run `prompts`, `--json` and `audit`, which
  write nothing). It takes about two minutes here: `audit` is most of it (its limit is 300 s; past that it is a WARN, not a FAIL). Sections: Tools, Install, Settings, Hooks,
  Version, Command Center (misfiled, stalled, audit, issues, next.json), Coordinator, Optional (unit map, nightly, deploy windows,
  test runner), Memory; Server (earlyoom, CC98).
- **Not a Control Tower install.** A clone without `VERSION` (this one) turns the install-only checks OFF: version,
  unmerged `.ct-new` updates, and the project CLAUDE.md `<...>` holes (NeuroGen's CLAUDE.md has `<module>/<ID>` as
  documentation). The project folder grant is read from the local, project and user settings; missing, it is a
  WARN here (sessions edit the project in auto mode), a FAIL on a Control Tower install.
- **Key files** are found in the clone or under HOME: `/verify` and `fable-plans-opus-codes` are user-level on this
  box (`~/.claude/commands/verify.md`, `~/.claude/skills/`); `install_update.py` counts only on a Control Tower install.
- **Cron lines.** next.json is checked only when this clone's `command_center.py next-cache` is in the crontab (the
  CC56 line); the nightly is on when `nightly.test_cmd` is set or this clone's `scripts/night_launch.sh` is in it.
  So a worktree's doctor shows both OFF; the live tree's shows them.
- **Coordinator** (CC62, from Control Tower TW5 `5f3b5d3`): conduct cron (this clone's `command_center.py conduct`
  line, uncommented; OFF without it), `claude_bin` (`prompts.conduct.claude_bin`, `CC_CLAUDE_BIN`, else `claude` on
  PATH), conductor settings (a `permissions.deny` list), approval page (`prompts.conduct.sync.page_url`, a claude.ai
  link), sync folder (outside `~/.claude`, writable; a `~` dir is expanded by `prompt_sync.config`) and trusted folder
  (the conduct cwd itself accepted in `~/.claude.json`: a trusted parent does not count, `claude --bg` refuses it).
  A missing `claude` or settings file is a FAIL only while the cron line runs.
- **Conductor hooks** (CC94, section Hooks; OFF when the conductor holds no session). "conductor transcripts": the 5
  newest conductor sessions' transcripts hold no hook exit 127 since the session's last start or resume (a resumed
  copy repeats older rows); a FAIL names the missing program, and the clean sessions are listed either way.
  "conductor tracker files": every conductor session with a live process, past its first 2 minutes, has
  `<tracker>/<sid>.json`. An unreadable `claude agents` list is a WARN.
- **Stalled prompts** come from `--json`'s `work_queue.counts` (`stalled` beside it is the list of rows).
- **Test runner.** The probe asks the project's `venv/bin/python` (else `python3`) to `import pytest` from `/`:
  never `pytest` with the project as cwd, which would load its conftest (in the live tree that boots production: NeuroGen CLAUDE.md §1).
- **`command_center.py where`**: `config:`, `repo:`, `prompts:`, `readme:`, `project_guide:`, one per line. The
  planning commands start with it, so a second project (`SESSION_TRACKER_CONFIG=<its config>`) gets its own paths.
- **`/new-prompt <task>`** and **`/new-project <idea>`** (`.claude/commands/`, `model: fable`): plan only. They read
  the README rules, ask at most three (eight) questions, write prompts with the README frontmatter, a
  `` Paste: `run /full/path` `` line, Goal / Context / Do / Done when (one `live:` bullet) / Tests / Proof, open one
  GitHub issue per prompt (duplicate check first), run `--board`, commit with a pathspec, check `audit --module`, and
  reply with the full `run` lines. How to ask for a good prompt: `docs/writing-prompts.md`.

Tests: `tests/test_cc_doctor.py` (a temp copy of this repo with its own HOME, config and project; never the live
config).

## Owner asks from background sessions (CC59, 2026-11-27)

Part 1 of the coordinator (`docs/superpowers/specs/2026-11-27-coordinator-design.md`). A session the coordinator
launches (`CC_CONDUCTOR=1`) cannot stop at a dialog, so it records what it needs from the owner and ends its turn
(the README's Start rule; hand-run sessions are unchanged).

- **`command_center.py ask <plan|question|cost|review> (--text T | --file F) [--cost N]`**: the prompt and session
  come from this session's claim (no claim, or two, is refused with exit 2); `cost` needs `--cost` (credits); a
  `--file` must exist and is stored as an absolute path. Prints `written: ask <id> <module/ID> <kind>`.
- **`command_center.py asks [--open] [--json]`**: every ask, oldest first, `open` or `<answer kind>: <answer>`.
- **Store** (`scripts/prompt_asks.py`, the `prompt_inbox.py` pattern): `<tracker>/asks.jsonl`, fcntl lock, tmp +
  replace, a reader that never raises (a torn line is skipped). Row: `id, at, prompt, session_id, kind, text, file,
  cost_credits, answer, answer_kind (approve|change|hold), answered_at, applied_at`. Asks are keyed by the prompt,
  not the session: approving a plan resumes into a copy with a new session id (CC58). Nothing is pruned.
- **No command answers an ask.** A page answer is not an owner quote (CC42 is unchanged) and no session clears its
  own review gate; `prompt_asks.answer()` is the coordinator page's helper (CC61) and the tests'.
- **Review pending (deploy-ready).** Owner 11-27: sign-off comes before shipping. For each prompt the plan would ship
  (on main, units waiting), its NEWEST review ask decides: unanswered → `WAIT: <module/ID> review pending (asked
  HH:MM)`; answered `change` → `WAIT: <module/ID> review: changes asked` (the session re-asks, a newer row); `approve`
  clears it. A prompt that ships nothing never WAITs. It is not an owner hold (`hold`/`unhold` never see it) and not
  in the deploy windows' retryable set: a window WAITs on it, as on a hold.

`command_center.py asks --close-finished [--dry-run]` tidies up after finished prompts. Cards first (CC123): plan
cards and the conductor's own stalled, waiting and resume-failed cards on done, deployed, superseded or skipped
prompts close; review and cost cards and a session's own questions stay open; on-main and blocked prompts are not
touched. Then sessions (CC124): a listed background session maps to a prompt by its exact session id in `session_id`
or `previous_sessions`, else by its `cc-<module>-<ID>` name, else by an intent that is exactly `run <prompt path>`.
It is stopped only when every prompt it maps to is finished. It is never the caller's own session, an interactive or
busy one, one with work in flight, one whose prompt has an open review or cost card, or one on an on-main, blocked,
running or pending prompt. The stop is `claude stop` only: the job record stays, so `/resume <sid>` still works. The
tick does both on every run and logs "Closed cards" (finished prompts, and since CC131 the re-checked stalled cards) and "Stopped on finished prompts" in
`cc-conduct.log`; it also drops parked conductor entries on those prompts.

Tests: `tests/test_prompt_asks.py`, `tests/test_conduct_stop_finished_jobs.py`.

## The conductor: prompts start themselves (CC60, 2026-11-27)

Part 2 of the coordinator (`docs/superpowers/specs/2026-11-27-coordinator-design.md`). Each prompt gets a brand-new
background session that only ever works on that prompt; the owner answers its asks (CC59) and the conductor carries
the answer back. CC61 (below) added the owner's page and the sync, and turned it on at cap 1 (2026-11-27).

- **`command_center.py conduct`**: one tick, under a non-blocking lock (`<tracker>/conductor.lock`: a second tick
  prints "another tick is running" and does nothing). State: `<tracker>/conductor.json`, one entry per prompt it
  launched (name `cc-<module>-<ID>`, session id, stage plan|build, state working|waiting_owner|parked, the ids a
  resume retired). Session states come from `claude agents --json --all`.
  - **Answered ask, not yet applied** → `prompt_asks.mark_applied` (check-and-set: exactly once), `claude stop
    <sid>`, then `claude --bg --resume <sid> -n <name> --model M --permission-mode P --settings <conductor settings>
    "<text>"`. Plan approved → build stage, `claude-opus-5-5`, `dontAsk` (owner 11-27), text `Approved. Go ahead.`;
    plan change → plan stage again (Fable, plan mode) with the owner's words; any other answer → the same stage with
    the answer's text; `hold` → parked (no resume, the session is stopped). A failed resume becomes a question ask.
    **CC96 (2026-12-02):** a resume waits like a start: state `queued`, its ask unapplied, until the slots guard, the
    floor (auto) and the cap allow it. Oldest answer first; in auto one resume OR start per tick. The week's pace does
    not hold it, `cap: 0` still resumes one at a time, and the tick's report says why each one waits.
  - **The copy.** A resume with new flags starts a COPY with a new session id (CC58). The next tick finds it by name
    (newest row not retired) and re-claims the prompt for it (`claim <ref> --session <new>`): its first message is no
    `run` line, so the hook does not claim.
  - **Open ask** → waiting on the owner: does not count toward the cap.
    **CC97 (2026-12-03):** in auto mode, when MemAvailable is below `mem_floor_gb`, the tick stops the process of ONE
    such session per tick, the one whose open card is oldest: action `free`, its MB in the report (`Freed`). Only a
    background worker that is `idle` in `claude agents`, has nothing in flight in `~/.claude/jobs/<short>/state.json`
    (`inFlight` tasks/queued/monitors 0, `tempo` idle; unreadable = busy) and no child process carrying its session id.
    Never the tick's own session, a hand session (a terminal: only reported, `Open terminals: N · ~X GB`), or one the
    desk's stop check refuses (restart window, deploy lock, a merge/commit under it, a half-done merge). The card
    stays open and the state `waiting_owner` (no stalled card: an open card skips that check); its answer resumes it
    through the CC96 queue like any session with no process. The daemon still retires idle workers itself after 60 min.
  - **Stop means stopped (CC97).** Every stop the conductor makes (finished, park, the stop before a resume, free), the
    desk's Stop and the sync sweep runs `claude stop <short>` and then TERMs the processes whose environment has exactly
    `CLAUDE_CODE_SESSION_ID=<full sid>` (2026-12-02: a ux_walk + Chrome and a queued run_tests.py outlived their
    sessions). Waits 5 s, never SIGKILL; a merge, commit, push, deploy-run, restart, alembic/migration or vault_exec
    command and the tick's own line are kept. The report's `Freed` lines say what ended, what was kept, what still runs.
  - **Stalled builds recover themselves (CC131, 2026-12-09).** On 12-08 the owner's list held 19 conductor "stalled"
    cards; 11 were sessions still working past the clock, 5 ended on a "next session" note, 2 ended while their own
    builder ran, 1 gave its prompt back (`reports/cc131-stalled-builds.md`). A stall candidate is a session **busy
    past its stage limit** (`stage_minutes`, plan 45 / build 180), or that **ended its turn with no ask**, or that is
    **gone from `claude agents`**, with the prompt not finished. `stall_facts(sid)` reads its transcript once
    (`quiet_min` since the newest write of it or its subagents, `context` = the last turn's input tokens, the usage-
    limit message, `stall_cause`) and its job state (`in_flight`); the tick adds the prompt worktree's last commit.
    - **Still working, not stalled:** a write in the last `quiet_minutes` (20), or work in flight and a write in the
      last `in_flight_minutes` (120). No card, no resume; the row says `still working: last write N min ago`.
    - **Usage limit** (the last turn hit it and the week's pace is at the stop line, or unknown): waits, no card.
    - **Gave it back** (build stage, prompt `pending` again, turn ended): parked and stopped, no card.
    - **First stall → one automatic resume, no ask.** The entry goes `queued` and resumes through the CC96 queue
      (memory, cap) with `RECOVER` (commit, `--progress`, carry on to tests, /verify and the land, or `cc ask
      question`; no "next session" note), `recover_max` (2) per tick; the owner's answers go first. `recovered: 1`,
      `recovery {cause, at, from}`. When the copy is claimed under its new id the report prints
      `Recovered <ref>: <cause>; resumed once as <new sid8> (was <old sid8>)` (in `/var/log/cc-conduct.log`).
    - **Context over `recover_fresh_tokens` (250000)** in a build: the one resume is `HANDOFF_TEXT` (commit, write
      `/var/tmp/cc-handoff-<module>-<ID>.md`, `--progress`, end the turn). When that turn ends, or after
      `handoff_minutes` (20), the tick stops it and launches a **fresh build session** (`build_model`, `build_effort`,
      `build_mode`, no plan turn): `run <path>` plus a note naming the handoff note, the approved plan file, the branch
      and worktree. A failed handoff resume files no card (the next tick launches fresh).
    - **Second stall → one card** of kind `stalled` (fields `cause`, `commit`): `stalled: <cause>; last commit <sha
      subject>; resumed once at <time>. Adopt or Stop?`. **Adopt** writes `approve` (resumed as a Retry was, and
      `recovered` goes back to 0), **Stop** writes `hold` (park + `claude stop`). Sessions cannot file this kind.
    - **Old cards:** an open conductor question `stalled: … Retry or park?` (pre-CC131) on an unfinished prompt is
      closed ("re-checked by the conductor (CC131)") and the session goes through the rules above in the same tick.
      On on-main/blocked prompts it stays (CC123).
    - Never more than one resume without the owner; a session with an open ask is left alone; nothing is killed by
      pattern; the conductor neither merges nor deploys. A plan approval's build text (`BUILD_GO`) now also says to
      carry the build to the land in the same session. Tests: `tests/test_conduct_stall_recovery.py`.
  - **Waiting at a dialog** → a `plan` ask with its newest `~/.claude/plans/*<sid>*.md` in the plan stage, else a
    question naming what it waits for. An adopted hand session with no prompt that stalls still gets a `stalled: …`
    question (Retry / Park).
  - **Finished** (on-main, deployed, done, skipped, superseded, blocked) with no ask left → `claude stop`, entry
    dropped (one task per session). An ask comes first: a review asked at on-main is answered into the session.
  - **Starts** while working < `cap` (default 4), `slots.guard_reason()` is None and the week's pace
    (`usage_cache.summary`'s `pct`) is under `pace_stop_pct` (90 since CC68, was 80; no usage data = no start). Order and rules are
    `prompt_plan.next_prompts(view, umap, parallel=True)`, the `cc next --parallel` list (deps, project holds,
    run-last, overlaps, live holders); it also skips `needs_owner` prompts and any it already tracks (parked ones
    too). Launch: `CC_CONDUCTOR=1 claude --bg -n cc-<module>-<ID> --model claude-fable-5-2 --permission-mode plan
    --settings .claude/conductor-settings.json "run <full path>"`, from `/opt/claude-code-hooks-mastery` (`--bg` needs
    a trusted directory). The session claims itself (the `run` hook), plans, and stops at its plan dialog. A failed
    launch is not tracked and the tick exits 1.
- **`conduct --dry-run`**: the same decisions printed (Sessions, Next with start/skip and why, Actions), none run,
  state not written; the only command it runs is `claude agents --json`. It ignores the switch and says so when off.
- **`conduct on|off`**: writes `prompts.conduct.enabled` in the tracker config, the only key it changes (locked,
  tmp + replace). Off: a tick reports and does nothing.
- **Auto start (CC84, owner 11-29).** `conduct auto-start on|off` writes `prompts.conduct.auto_start`, the only key it
  changes (absent = on). Off: only prompts you queued start (`only`, `owner_starts`, an adopt); any other candidate is
  skipped as "auto start is off: waits for your Start". Answered sessions still resume and running ones go on. It
  never writes `enabled`, `only` or `owner_starts`. `conduct on|off` (Pause all) is the other control and never writes
  `auto_start`. A paid prompt waits for your Start either way. With Auto start off or a limited queue, queued prompts
  are placed first, so an unqueued one naming the same file never holds one back; a Start press counts for this from
  the next tick, 2 minutes later (CC86).
- **Start priority (owner 11-29).** `cc priority set <pattern>...` writes `prompts.conduct.priority` (the only key
  it changes): `cc next` sorts matching prompts first, in pattern order (a case-insensitive `module/ID` glob such
  as `ops/CC*`, or a module name such as `crm`), then the rest by module and order. The conductor walks `cc next`
  in that order, so it starts them first, and a listed prompt wins a "listed to start" file overlap. `cc priority`
  shows it; `cc priority clear` empties it. It ranks; it never holds (holds are `project_order`).
- **Queue a prompt (CC64).** `cc conduct add <module/ID|file|path>` puts it in `prompts.conduct.only` (the only key
  it writes, under the same lock; stored as module/ID; an unknown ref or a finished one, `on-main` and later, is
  refused; adding twice is a no-op). `cc conduct remove <ref>` takes it out. CC66: removing the LAST one CLOSES
  the queue (`only: ["none"]`, "queue: closed (nothing starts)"), because an EMPTY queue means "anything in
  `cc next`"; only `remove --open` empties it. `cc conduct close` closes it at any time. `"none"` is a sentinel,
  never a prompt (`find_prompt` refuses it); `prompt_conduct.decide` is unchanged, since "not in `only`" already
  skips every ref; `add` on a closed queue drops the sentinel. `cc conduct --queue` prints it (a
  finished ref is marked "never starts"), and each tick's head line names it. Or press **Start** on the Approval
  Desk (below). A queued prompt still waits for the cap and the week's pace, files its plan card and waits for
  Approve, and files its cost ask when it needs credits.
- **Enhanced Auto Mode (CC68, owner 11-28).** `cap_mode: "auto"` makes the cap follow memory instead of `cap`:
  - a tick starts at most ONE more session (MemAvailable lags a launch; the next tick re-reads it), only while
    MemAvailable >= `mem_floor_gb` (2.5 GB, 1 GB above the slots guard) and the pace is under `pace_stop_pct`, up to
    `cap_max` (4). Effective cap = `min(cap_max, working + 1)`, else `working`: it never stops a running session.
    Below the floor the tick says "Memory is X GB, below the 2.5 GB floor".
  - **Paid prompts wait on the owner.** A candidate whose `cost` line names a dollar amount, credits, cents or a
    build (`prompt_conduct.paid_reason`; "0 credits", "no build", "only to build", "rides the next owner-approved
    … build" and "a paid live proof goes to the owner first" are free) is skipped as "costs credits: waits on your
    Start". A Start (page or `conduct add`) on the open queue writes `owner_starts` (the queue stays open) and lets
    it through. `needs_owner` prompts never auto-start, Start or not. This is also what keeps a NeuroGen AI build
    from auto-starting.
  - **Ready, waits on you.** Each candidate skipped only for the owner (needs owner, costs credits, parked, not in
    a closed/limited queue), at most `cap_max - working` of them and never by memory, is in the board's
    `ready_waits`. Its card or Needs-you row (a `ready` row when it has none) carries `ready: true`, as does every
    conductor session's plan card. The page ranks ready rows first and heads the list "Needs you · N · K could
    run now if you answer" (no clause at 0).
  - **What still wins:** Pause all / `conduct off`, and a closed queue (`only: ["none"]`) start nothing in auto too.
  - **Back to fixed:** `cap_mode: "fixed"` (the default) is the CC60-CC67 behaviour with `cap`.
  - The board's `conduct` gains `mode`, `cap_max`, `mem_gb` (and `cap` is the effective cap); `board_hash` leaves
    out `mem_gb`, and `cap` in auto, so memory never relaunches a billed sync.
  - `cc conduct --dry-run --mem-floor GB` decides as if the floor were GB (refused without `--dry-run`).
- **Config** `prompts.conduct` (all optional): `enabled` (false), `cap` (4), `pace_stop_pct` (90), `cap_mode`
  (fixed), `mem_floor_gb` (2.5), `cap_max` (4), `owner_starts` ([]), `auto_start` (true, CC84), `stage_minutes`,
  `launch_grace_s` (300: a launch not yet in `claude agents` is still starting), `plan_model`, `build_model`,
  `build_mode` (dontAsk), `build_effort` (medium: a build/question resume passes `--effort`; empty = no flag),
  `cwd`, `settings`, `plans_dir`, `claude_bin` (else `CC_CLAUDE_BIN`, else `which claude`: set it for cron, whose
  PATH is short). CC131: `quiet_minutes` (20), `in_flight_minutes` (120), `recover_max` (2), `recover_fresh_tokens`
  (250000), `handoff_minutes` (20).
- **`.claude/conductor-settings.json`**: `env.CC_CONDUCTOR=1` (in case `--bg` does not pass the environment), an
  allow-list seeded from the sessions' commands in the week to 11-27, and a deny list: the owner-quote commands
  (`hold`, `unhold`, `deploy-run`, `requests … --close`, `proofs --legacy … --close`, `park --archive`), every
  `systemctl` start/stop/restart/reload/kill, `restart_web.sh`, `deploy_windows.py run`, `Skill(deploy)` and
  `AskUserQuestion` (a conductor session asks with `cc ask`). Deny beats allow in every mode. **Limit:** a restart
  hidden in `python3 -c` or a heredoc is not matched by a rule; the restart hooks still guard it.
- **Cron (installed by CC61, 2026-11-27):**
  `*/2 * * * * cd /opt/claude-code-hooks-mastery && CC_CLAUDE_BIN=/root/.local/bin/claude flock -n /run/lock/cc-conduct.lock /usr/bin/python3 scripts/command_center.py conduct >> /var/log/cc-conduct.log 2>&1`
- **`only`** (CC61): a list of refs; when set, only those start (the others show `skip … not in \`only\``).
- **Hooks need `env.PATH` (CC91, 2026-12-02).** The background daemon that a cron tick starts has cron's
  `PATH=/usr/bin:/bin`, where `uv` is missing. Every hook exited 127: no tracker file, so every claim was refused, and
  no PreToolUse gate ran. `conductor-settings.json` sets `env.PATH` for launches and resumes. A background session
  started any other way under that daemon still gets cron's PATH.
- **The daemon's own PATH (CC94).** The daemon inherits the environment of whoever starts it, and a running daemon
  keeps that PATH until it exits: a changed crontab reaches only the next daemon. **Never stop the daemon from a
  session**: every background session runs under it. The conduct line with a PATH, proposed to the owner 2026-12-02
  (the crontab changes only on their OK; the line above is the installed one until then):
  `*/2 * * * * cd /opt/claude-code-hooks-mastery && PATH=/usr/bin:/bin:/usr/sbin:/usr/local/bin:/root/.local/bin CC_CLAUDE_BIN=/root/.local/bin/claude flock -n /run/lock/cc-conduct.lock /usr/bin/python3 scripts/command_center.py conduct >> /var/log/cc-conduct.log 2>&1`
  The PATH is on this one line, not crontab-wide: a crontab-wide one would change every other job.
- **A stalled card says why (CC91).** After `apply`, `name_causes` puts the cause from the session's last turn
  (`stall_cause`) first in each open "stalled: …" ask, once: hooks that could not run, a don't-ask refusal (the tool's
  name only), a refused claim, or "cause not known". The ask stays open. Tests: `tests/test_conduct_stalled_cause.py`.
  Since CC131 a `stalled` card is filed with its cause already set.
- **Every launch and resume text ends with `DONT_ASK_NOTE` (CC93).** Claude Code's own checks refuse some forms in
  don't-ask mode whatever `allow` says (`cd <other dir> && git`, `VAR=x cmd`, `$(…)`, `env`, `>` to a file, `cp -f`,
  EnterWorktree with `path`); the note gives the form that passes. No rule was widened. Evidence:
  `reports/dont-ask-refusals-2026-12-02.md`. Tests: `tests/test_conduct_dont_ask.py`.

Tests: `tests/test_conduct.py` (a fake `claude` under /dev/shm logs argv and serves `agents --json`; fixed clock).

## The approval page and its sync (CC61, 2026-11-27)

**Retired 2026-12-04 (CC76).** The desk is `/master-admin/cc` on neurogen.cc. The owner skipped the planned week
side by side: "skip the trial, I'm only using the Command Center in the admin panel". The sync is off by config:
`prompts.conduct.sync = {"enabled": false, "off_since": "2026-12-04", ...}`, with `page_url` and `dir` kept and
nothing deleted. The Artifact page was not republished with a "moved" notice (the owner stopped using Artifacts), so
answers typed there are no longer read. **To turn it back on:** set `enabled` to true and remove `off_since`; the next
tick syncs again. `cc doctor` shows the sync as PASS "off on purpose since <date>" while `off_since` is set.
The rest of this section describes the sync as it ran.

Part 3 of the coordinator. The owner answers every ask on ONE private claude.ai page, **Approval Desk**
(https://claude.ai/artifact/LQeuzmTHsELwb8mu9C1yFj, source `docs/pages/cc-approvals.html`, tracker config
`prompts.conduct.sync.page_url`). Capabilities `db` (root rule: read owner, write owner), `user`, `assets`.

- **Page.** A sticky strip shows working now, need you, blocked, done today, the week's pace (bar, stop line and how
  much of the week is gone), conduct Running/Paused and cap. The cards are grouped Reviews, Plans, Questions, Costs. A
  review whose prompt is on main says "holds the HH:00 deploy window" and sorts first. Each card has a 6-line preview
  and "Show me" (the full plan or report text, screenshots), plus Approve / Change (text box) / Hold. Stalled cards
  are labelled Retry / Reply / Park (CC131's kind `stalled`: Adopt / Stop, no reply box), and plans Approve plan, costs OK the cost, reviews Sign off / Ask for changes.
  A tap writes `answers/<ask id>` `{kind, text, at, prompt}` once, and the card then reads "sent". **Pause all**
  writes `control/pause` `{paused, at}`. The page can only pause: `cc conduct on` stays in the terminal. A viewer
  who is not the owner gets a read-only page. **Start next** (CC64) lists up to 8 startable prompts from the tick's
  `cc next` (ref, title, cost, needs-you) and the queue; **Start** writes `starts/<ref with / as _>` `{ref, at}`, and
  the row reads "Start sent HH:MM" until the tick applies it, then "Queued". It sits above the card groups (owner
  11-28). CC66: the same doc is rewritten with `op`: **Cancel** on a "Start sent" row (`op: "cancel"`), **Remove**
  on a queued row (`op: "remove"`; a queued prompt that is not startable now gets its own row). The queue line
  reads "Queued: …", "Closed: nothing starts" or "Open: anything in cc next"; **Start nothing** writes
  `starts/_queue` `{ref: "_queue", at, op: "close"}`, and **Open the queue** needs a second press ("Confirm: start
  anything in cc next") before it writes `op: "open"`. A row whose ask is open reads "won't start until you
  answer: <ask>": `decide` skips it before any other check, and a Start is never that answer.
- **db layout.** `state/board` (one document, written by the sync: `conduct, pace, working, next, blocked,
  done_today, stops, pause_applied_at, queue, queue_closed, start[], start_applied_at, cards[]`; `queue` = the
  refs, None when open, `[]` with `queue_closed` when closed), `answers/*` (the page), `control/pause` (the page),
  `starts/*` (the page, CC64: `{ref, at, op}`, op `start` (default) | `cancel` | `remove`; `starts/_queue` op
  `close` | `open`, CC66).
- **Why a `claude --bg` session.** The page cannot reach this server, and `claude -p` is never offered the Artifact
  tools (CC58). Each sync is a short `claude --bg -n cc-sync-<n> --model claude-haiku-5-5 --setting-sources ""
  --permission-mode dontAsk --allowedTools "ArtifactData,Artifact,<ARTIFACT_TOOLS>,Read(//<dir>/**),Edit(//<dir>/**)"
  -- "<steps>"` (CC71b: `ARTIFACT_TOOLS` = the `mcp__claude-artifacts__` upload_asset, delete_asset, db_get, db_list and
  db_write tools).
  It runs with hooks off, so it never claims anything, and Bash and every other tool are refused (probed 11-27). The
  `--` matters, because the variadic `--allowedTools` swallows a prompt that follows it. The folder
  (`prompts.conduct.sync.dir`, default `/var/lib/neurogen-ops/cc-sync`) must be outside `~/.claude`: Claude Code
  refuses Edit/Write there even with an allow rule. Per sync `<n>` the folder holds `payload-<n>.json` (`board` +
  `uploads`), `board-<n>.json` (CC82: the board alone, since the sync has no Bash to cut it out of the payload.
  CC71b: from 2026-12-01 17:31 the db write took inline data only, no `file_path`, and 76 pushes failed. Step 3 now
  runs `upload_asset` on the board by its path, then `db_write set state/board` with a small pointer `{asset_url,
  asset_id, n}`, and deletes the previous board asset, the one `sync.json` `board_asset` names, once the set succeeds.
  The page fetches the board from that `/_blob/` url) and `out-<n>.json` → `.done`/`.bad`;
  the newest 200 syncs are kept.
- **The tick** (`cc conduct`, `scripts/prompt_sync.py`): (1) **ingest** `out-<n>.json` from the last sync. Each
  answer to a still-open ask becomes `prompt_asks.answer`, so the resume happens in the same tick. A pause newer
  than `pause_applied_at` runs `conduct off`. The `starts/*` docs are folded per ref to the newest `at` (CC66: a
  Start then Cancel before a sync is never queued); each newer than `start_applied_at` (one mark for every op, one
  ordered stream) is applied oldest first: start = `conduct add`, cancel/remove = `conduct remove` (the last one
  closes the queue; one never queued is a message), close/open on `_queue`. A refused one is a message too; a start
  applied here can start in the same tick; every message lands in
  `/var/log/cc-conduct.log`. Screenshot asset URLs are kept. The file becomes `.done`, so it is
  taken in exactly once; an unreadable one becomes `.bad`. CC82: the sync writes `"board_set": true|false`. When it
  is false (or missing and the `error` names the board), the saved hash is cleared, so the next tick pushes again,
  and the log says `sync <n>: board not set: <error>: pushed again next tick`. The Sync line shows
  `last push failed: sync <n>: …` until a sync sets the board. Answers, starts, needs and pause in that file still
  count. CC83: a sync that writes no out file within `timeout_s` is stopped the same way: the hash is cleared, so
  the next tick pushes again, and the log says `sync <n>: timed out: pushed again next tick`. (2) The conductor
  decides and acts. (3) The **board** is
  rebuilt (texts capped at `text_cap` 20 KB, everything through `redact()`: keys, tokens, `password=` values, URL
  credentials, and any email that is not `@neurogen.invalid`). Then **`due`**: push when the board changed (the pace
  numbers do not count), else while a card waits poll every `poll_fast_s` 300 for `fast_window_s` 2 h after the
  newest card or answer, then every `poll_slow_s` 1800; with no card waiting it still polls every `poll_slow_s` while conduct is on and the board offers Start rows (CC64: a Start is read within 30 min). Idle = no session. Never two at once: past `timeout_s` 600 the
  running one is stopped and the next tick starts again. Finished `cc-sync-*` sessions are stopped.
- **`claude stop` takes the short id** (`claude agents --json` `id`, the sessionId's first block); a full
  sessionId gets "No session matching" (found 11-27 on the first live sync: CC60's stops had the same bug, so every
  stop before a resume, park or finish left the old process running). `prompt_conduct.short_id`; `--resume` takes the
  full id. The tests' fake `claude stop` now refuses a full id the same way.
- **The first live run (FP20, 11-28) and its two fixes.** (1) Don't-ask refuses even an allowed command whose
  file sits outside the session's working directories. Every session runs from the hooks repo, so `grep`/`sed` on
  the prompt or the worktree, `cd <worktree> && … venv/bin/python …`, and a Write to `/var/tmp` were all refused.
  `.claude/conductor-settings.json` `permissions.additionalDirectories` now adds `/opt/neurogenserver`,
  `/var/lib/neurogen-worktrees` and `/var/tmp`, and allows `EnterWorktree`/`ExitWorktree` and a worktree's venv
  python. A dontAsk probe passed all five. `$VAR`, `$(…)` and `for` loops stay refused: no allow rule helps, and the
  prompts README tells conductor sessions to write literal values. (2) A resumed copy has a new id and holds no
  claim until a tick later, so its `cc ask` was refused. Every launch and resume now sets
  `CC_CONDUCTOR_PROMPT=<ref>` (`prompt_conduct.session_env`), and `ask` uses it when a `CC_CONDUCTOR=1` session
  holds no claim.
- **The variable does not reach the session (CC95, 12-02).** The daemon runs the session, not the launching process:
  only `CC_CONDUCTOR=1` arrives (from the settings file's `env`). Without the variable, `ask` finds the session's own
  entry in `conductor.json` (`prompt_conduct.ref_of_session`): by its id, else by the `-n` name in
  `$CLAUDE_JOB_DIR/state.json` when that file is this session's. No entry or several: refused as before.
- **A landing without a review ask gets one (11-28, FP16).** FP16 landed on main and asked for no review (its proof
  runs after the restart), so the next window would have shipped it unsigned. When a tracked session's prompt
  reaches `on-main` with no review ask since its launch, the conductor files one itself. The card's file is the
  session's last report (`<tracker>/reviews/<module>-<ID>-<sid8>.md`, `prompt_conduct.final_report`), and
  `deploy-ready` WAITs on it as on any review.
- Open (follow-up): no conductor-launched session has a tracker file, so `run`/`claim` inside one is refused ("no
  live tracker file"), and /cc shows the prompt as unheld.
- The sync runs even when conduct is OFF (cards still show). `--dry-run` prints `Sync · <push|poll|wait|skip|idle>:
  why` and starts nothing. Config `prompts.conduct.sync`: `enabled, page_url, model, dir, poll_fast_s, poll_slow_s,
  fast_window_s, timeout_s, text_cap, sent_hours` (an answered card shows as sent this long while unapplied).
- **Pace week.** `usage.week_starts` = `saturday` since 2026-11-27 and `usage.week_starts_hour` = `3` since CC92
  (2026-12-02): the plan resets Saturday 03:00. ccusage counts whole days, so `usage_cache.py refresh` takes the first
  day's spend before that hour out (its share of the day's call units, saved in the cache as `early`). The percentage is
  Anthropic's own when `status_line_v6.py` saved one to `<tracker>/plan-meter.json` in the last 30 min (`· 49%`, `source:
  anthropic`); only sessions started in this repo's folder run that status line, so otherwise it is the estimate, dollars /
  `dollars_per_percent` (`≈ 50%`). The /cc Plan week line, the desk, the conductor's 90% stop and
  `token_usage_report.py` weeks follow. Tests: `tests/test_usage_week_cc92.py`.

Tests: `tests/test_prompt_sync.py` (pure: redact, cards, fit, hash, due, argv, ingest, sweep; CLI: a page approval
resumes the session in the tick that reads it, Pause all, a timed-out sync).

## Hand sessions on the Approval Desk (CC63, 2026-11-28)

The owner, 11-28: a laptop restart lost every SSH terminal, and nothing showed which sessions were waiting on them.
The desk's ask cards come only from `cc ask` (conductor sessions). A session the owner starts by hand asks in its own
terminal. So each conduct tick now also puts one **hand card** on the desk for each hand session waiting on the
owner. Hand cards go in the group "In a terminal", after the ask groups: permission waits first, then lost
terminals, then turn-end waits.

- **What counts.** A tracker file (`~/.claude/session-tracker/<sid>.json`) in state `waiting_on_owner`:
  - **Permission waits** are shown at once. They block on a dialog: `waiting_reason` "Claude needs your
    permission …", or a question.
  - **Turn-end waits** ("Claude is waiting for your input") are shown only after `prompts.conduct.sync.hand_wait_min`
    minutes (default 30).
- **Lost terminals (owner 11-28).** An SSH drop does not leave a session waiting: Claude Code runs SessionEnd with
  reason `other`, and the tracker records `ended` and clears the wait. On 11-27, each of the owner's drops at
  19:33–19:52 ("Read error … Connection timed out") ended a session within seconds. So a session that ended with
  reason `other` and still **holds an open prompt** (the prompt's `session_id`, status not done, deployed,
  superseded or skipped) gets a card: "terminal hung up" plus its resume line. The card names the prompt the session
  holds, which can differ from the one its tracker file last named. It drops off once another session takes the
  prompt, the prompt is finished, or the session runs again. It is shown however old it is (on 11-28, Security-I's
  holder had hung up 17 days earlier).
- **Left out:**
  - the conductor's own sessions: the conduct state's `sessions[*].sid` and `retired`, whose asks are cards already;
  - `cc-sync-*` sessions;
  - every other session that is not waiting (idle, working, or ended any other way: `prompt_input_exit`, `clear`,
    or a hang-up that holds no open prompt);
  - tracker files not written for 7 days (`TRACKER_SKIP_S`), unless an open prompt names the session.
- **Where to answer.** Each card says one of two things:
  - **"Running on pts/N: answer it in that terminal."** The process still runs: its pid comes from
    `~/.claude/sessions/<pid>.json`, matched by `procStart`, and its tty from one `ps -o pid=,tty=` call. A session
    that is live by `last_seen` but has no session file shows "terminal not known".
  - **"The terminal is gone"** (or "hung up" for a lost one) plus `/resume <sid>` with a Copy button, and the folder
    the session started in. The owner pastes it into the Claude Code session they are already in (owner 11-28), one
    opened in that folder: transcripts are kept per project folder. This appears only when no process runs, because a
    second process on a live session would fork it.
- **The card** shows the session's name (or sid8), its prompt (found by file name, so a prompt moved to
  `Completed/` still resolves) or its first message, the wait reason and its age. "Last message" is the session's last
  assistant text. It is read from the transcript's last 256 KB only (`prompt_sync.last_text`), passed through
  `redact()` and capped at `text_cap` from its **end**, because the question is at the end. `fit()` also cuts a hand
  card from its start.
- **Read-only.** A hand card has no answer buttons and is never polled for answers: `due()` leaves it out of
  "waiting". A new card or a change still pushes the board. No field changes while a wait lasts (the page computes
  the age), so a waiting card does not push the board every tick.
- **The tick.** `cc conduct` prints "Hand sessions waiting on you (N: …)" with one line per session: wait kind
  (`permission`, `lost`, `input`), sid8, prompt, age, and where to answer. It does so in dry runs and real ticks
  (the cron log), with sync on or off, and `--json` has a `hand` list. The page "Need you" count includes hand cards.
- **What to do with one.** If it is running, open that terminal (`w` lists the ttys). If it is gone, paste
  `/resume <sid>` into a Claude Code session opened in the folder the card names, or hand it to the conductor with
  `cc adopt <sid8>` (CC65, below), which the card shows beside the resume line.

Tests: `tests/test_prompt_sync.py` (pure tests of `hand_cards`, including lost terminals, `last_text`, `due` and
`fit`; CLI tests: the dry run lists running, lost and gone sessions, and a tick puts hand cards after the ask cards).

## Adopting a stuck prompt (CC70, 2026-11-29)

The owner, 11-29: the Approval Desk should run prompts "automated here, instead of me running them in a session here
manually". A prompt started by hand that is left on-branch when its session ends used to wait for the owner to resume
it (security/M22W4 sat "landing 23h"). CC65 adopts a *session*; CC70 adopts a *prompt*.

- **Where.**
  - On the page, the "Stuck, no session" block under Working now: each on-branch (or stalled running) prompt with no
    live holder that no session works on. It shows ref, title, branch and idle time, and an **Adopt** button.
  - In the terminal: `cc conduct adopt <ref> [--dry-run]`.
  - The press writes the same `starts/<id>` doc with `op: adopt` (`{ref, at, op}`). The sync carries it like a Start,
    and Cancel takes it back before a tick applies it.
- **What it writes.** The ref goes into the `adopt` list in `conductor.json`. It is checked first, so a refusal is
  said at once. The next tick's `decide` applies `prompt_conduct.adopt_prompt_plan`, then one of two paths:
  - **Resume.** If the prompt's newest session (its `session_id`, `previous_sessions` or any tracker record naming its
    file) has a transcript in the conductor's folder, the tick resumes it through CC65's `adopt_plan`. The entry gets
    `retired: [sid]` and `adopted: true`.
  - **Fresh.** Otherwise it launches a fresh plan-mode session: `run <path>` plus one line naming the branch and
    worktree, and saying to land and prove it and rebuild nothing. The branch and worktree come from the prompt's
    notes and its sessions' worktrees, else a worktree named `<module>-<id>-…`.

  Either way its asks come to the desk as cards.
- **Gates.**
  - The `only` queue does not apply: the owner named this ref, and a closed queue still starts nothing else.
  - The stops (pace, memory, guard) and the cap do apply. A waiting adopt stays in the list and its row says why.
  - The press is the owner's Start for a paid prompt. Nothing is adopted without a press.
- **Refused, with the reason:**
  - an unknown prompt;
  - one that is not on-branch or running (a pending one starts with Start);
  - a live holder (named, with its terminal);
  - a ref the conductor tracks already.

## Adopting a hand session; hand sessions in tmux (CC65, 2026-11-29)

The owner, 11-28: "my laptop accidentally restarted and lost all the sessions, so I would have to resume all in
Command Tower". Hand sessions run as `sshd → sshd-session → bash → claude`, so they end with the SSH link. Two fixes:

- **`cc adopt <sid|prefix> [--force "<words>"] [--dry-run]`** hands a hand session whose terminal is gone to the
  conductor. It goes on as `claude --bg --resume <sid> -n cc-<module>-<ID>`, from the conductor's `cwd`, with
  `--settings .claude/conductor-settings.json` and the env `CC_CONDUCTOR=1`, `CC_CONDUCTOR_PROMPT=<ref>`. The resume
  text says the conductor adopted it and that owner questions go through `cc ask` now. A laptop restart no longer
  touches it, and its asks reach the Approval Desk.
  - **What it writes.** One `sessions[ref]` entry in `conductor.json` (under the tick lock), shaped like a launch's
    entry: `retired: [old sid]`, `sid: null`, `adopted: true`. The next tick finds the resumed copy by name. If
    `claude agents` already lists the copy under the old id, the entry keeps that id instead. The stage comes from the
    prompt: `plan` when the prompt is pending, or running with no plan file naming the sid; `build` otherwise. An
    adopted session counts toward the cap like any working one, and adopt itself never waits on the cap.
  - **No open prompt.** The entry is `adopt/<sid8>` with stage `question`. `cc ask` files under that ref
    (`CC_CONDUCTOR_PROMPT=adopt/<sid8>`, accepted only while the conductor tracks it), and the tick's turn-end
    "stalled" question covers the rest. Hold on its card parks it.
  - **The process.** It is stopped first only if it is still running:
    - The SSH peer must be gone (its `sshd-session` holds no established socket) or dead (`ss -tnpoi`: retransmitting
      3+ times and nothing ACKed for 60 s+). Otherwise `--force "<the owner's words>"` is needed, checked against the
      owner's messages like `--owner-ok` (CC42). Owed: `.claude/conductor-settings.json` should deny
      `Bash(*command_center.py adopt*--force*)` beside the other owner-quote commands. A conductor session's resume
      texts sit in its transcript as user turns, and the CC65 session could not edit that file (protected settings).
    - Then it sends SIGTERM to exactly the pid in `~/.claude/sessions/<pid>.json`, after re-checking that the file
      still names the sid and that `procStart` matches. It waits 30 s. Still running: it stops there and resumes
      nothing. It never sends SIGKILL (that is the owner's) and never kills by pattern.
  - **The 2 h blind spot.** sshd has `ClientAliveInterval 0` and the kernel keepalive is 7200 s. An idle session sends
    nothing, so a dead laptop behind it reads as "answers" for up to about 2 h 11 min. That is why the force words exist.
  - **Refused, each with a line saying why:**
    - a session that is the conductor's already, or a background one;
    - a prompt the conductor tracks already, or a session holding more than one open prompt;
    - a session started in another folder (transcripts are per folder: resume it there by hand);
    - more than one process holding the sid;
    - a running session whose peer answers, or that does not run under SSH (tmux: attach to it);
    - the caller's own session.
  - **A failed resume** writes nothing and prints the error (exit 1).
- **tmux.** Start hand sessions inside tmux on the server (`tmux new -s <name>`, then `claude`). After a disconnect,
  `tmux attach -t <name>`: the session never noticed. `cc doctor` WARNs, under "Sessions", for each `claude` process
  with an `sshd-session` ancestor and no tmux one, with that fix. When tmux is not installed (11-29: it is not),
  the fix starts with `dnf install -y tmux`. Background sessions run under the `claude` daemon, not sshd, so the check
  never flags them.

Tests:
- `tests/test_conduct.py`: `adopt_plan`, `ssh_tmux` and `peer_state` (pure); the CLI dry run, adopt, a kept id, a
  failed resume, the refusals, and that `_adopt_stop` signals only the recorded process.
- `tests/test_cc_doctor.py`: the tmux check against a fake process tree.
- `tests/test_prompt_sync.py` and `tests/test_cc_approvals_page.py`: the card's adopt line.
- `tests/conftest.py` clears `CC_CLAUDE_BIN`/`CC_CONDUCTOR*`. A suite run from a conductor session inherited the cron
  line's `CC_CLAUDE_BIN` and ran the real `claude` instead of the fake.

## Desk files: board.json and the inbox (CC72, 2026-11-29)

**CC76 (2026-12-04):** `/master-admin/cc` is the only desk; the Artifact sync is off (see "The approval page and
its sync"). `cc doctor`'s Coordinator section checks the desk folder: `desk board` FAILs when `board.json` is over
5 minutes old or missing; `desk inbox` WARNs on a press file (`*.json`) left over 10 minutes, naming it;
`desk bad presses` WARNs on a `.bad` file from the last 24 hours.

The Approval Desk is moving to a NeuroGenServer master-admin page, `/master-admin/cc` (owner, 11-29; plan:
`Documentation/Command-Center-Desk-Plan-2026-11-29.md`, pages CC73-CC75). The page and the conductor tick exchange
**files only**, with no model session in between. A press reaches the conductor at the next tick (2 minutes at most),
or within seconds with the fast lane installed (CC140, below).
`scripts/prompt_desk.py` holds the file side. The page imports nothing from this repo.

- **The switch.** `prompts.conduct.desk = {"enabled": true, "dir": "/opt/neurogenserver/var/cc-desk"}` in the tracker
  config. If it is unset or `enabled` is false, nothing is written or read. `dir` defaults to that path:
  NeuroGenServer's `var/` is the web units' writable data dir, and git ignores it.
- **`board.json`, out.** Every tick that got its inputs writes it last, with the Artifact sync on or off. A tick that
  exits early writes nothing: another tick holds the lock, or `claude agents` failed. The page shows the board's age.
  Shape: `{v: 1, written_at, conductor, sessions, board, needs_all, done_recent, modules, proofs_owed, last_deploy, deploy_ready, deploy_asked, results}`.
  - `conductor` (CC84) is the page's top line: `{enabled, auto_start, auto_approve_plans, cap_mode, cap, working,
    cap_max, mem_gb, stops}`, from `board.conduct`, the `auto_start` key and the tick's stops. Its `stops` are plain
    sentences with their numbers; `board.stops` has the same ones without the numbers that move (`calm_words`),
    because the board is hashed for the billed sync.
    CC142 adds three fields for the page's Settings tab (`prompt_desk.settings_block`, from the tick's config and its
    own record):
    - `settings`: `{enabled, auto_start, auto_approve_plans, auto_approve_holds: {migration, restart_deploy, paid}}`,
      all true or false. These are the switches a `setting` press writes.
    - `readonly`: `{plan_model, build_model, build_effort, cap_mode, cap}`. The page shows them; no press changes them.
      `cap` and `cap_mode` are the cap in use, the same as the block's own `cap` and `cap_mode` (in auto mode the cap
      moves with memory); the configured values show only when the board lacks them.
    - `holds_24h`: `{migration, restart_deploy, paid}`, how many plans each hold kept waiting in the last 24 hours
      (`prompt_conduct.holds_24h`, see "Auto-approve plans").
  - `sessions` (CC87) is every session: `{counts, rows}`. One row per session `claude agents --json` lists or the
    conductor holds, with or without a process: `{sid, sid_full, origin (conductor | hand | sync), ref, title, group,
    why, stage, tty, process, mem_mb, started, last_seen, last_tool, last_text, cwd, branch, last_commit, watch}`.
    `watch` (CC138) is true when the session has a feed file (`cc watch`, see "Session feed" below).
    - `group` is one of `working` (a turn, its own background work, or a start in progress), `waits_for_you` (an open
      ask or a dialog), `stalled` (a "stalled: …" ask, or no process and no ask), `idle` (a live process that asked
      nothing) and `parked`. `why` is one plain sentence. `counts` has the five groups and `total`.
    - The tracker record wins. The end of the transcript fills the rest: a conductor session started before CC91 has no tracker record.
      `last_tool` is a tool's description, never its command.
    - It is beside `board`, not in it: it moves every turn, and `board` is hashed for the billed sync. It never goes to
      the Artifact. `board.working` is unchanged.
    - The file stays under 700 KB: `last_text` (600 characters, its end) is shortened first, then `why` and `title`.
      Rows are left out only past 200 (`rows_cut` says how many; `counts` stay true). A failed block is `null`.
  - `needs_all` (CC99) is every Needs-you row, as many as `board.needs_total`: the board's row with `text` (whole,
    redacted) in place of `why`, and `parts: [{n, text, how, quick, recommend}]`. `parts` is `[]` when the row asks no question.
    - `prompt_sync.question_parts` splits a `needs_owner` text at `(1)`, `(2)` …, at its start or after punctuation, numbers
      rising. Any other text is one part. `how` is `here`, `hands` or `artifact`, by `answer_where`'s rules for that part.
      `recommend` is the answer after `Suggest:`, up to " (" or ";"; it is never invented.
    - `dup: true` marks a ready row whose prompt has its own row too: draw one of them.
    - `write_needs_answer(view, ref, {n: words})` answers parts. The others stay open with their numbers. Each answer
      goes into the notes, up to 1000 characters. `answered: …` is written when no part is left.
  - CC126 (owner 12-08: "focus on the blockers"), from `prompt_desk.rank_needs`, written only with `needs_all`:
    - Every `needs_all` row adds `rank` (the prompts it frees, `blocks` or `held_refs` when longer, +1000 when it holds
      the next deploy window), `group` (`decision`: decision, escalated, ready · `waiting` · `blocked`: blocked, held ·
      `filed` · `hands`: any other kind) and `unblocks` ("unblocks 6: INT4, INT5, INT6 …"; "ships …" for the restart plan).
    - `needs_cards` is `{card id: {group, rank, unblocks}}` for each open (unsent) ask card: `stalled` for the conductor's
      "stalled: …" question, `waiting` for a hand card, `decision` for any other.
    - `needs_now` is the 7 highest ranks over both, `[{src: need | card, id, group, rank, unblocks}]`, oldest first on a
      tie. Never a `dup` or `filed` row, and a stalled card only when nothing else waits.
    - `needs_counts` is `{decision, hands, waiting, stalled, blocked}` over the same. The page's badge is decision + hands.
  - `done_recent` (CC99) is the prompts set `done` in the last 7 days by `updated`, newest first: `{ref, title, at, commit}`.
  - Both are beside `board`, like `sessions`, and a failed one is `null`. If the file is still over 700 KB after `sessions` is
    shortened, the oldest `done_recent` rows go first (`done_recent_cut`), then `needs_all` texts are shortened (`cut`
    characters each).
  - Every command on the board is `/cc …`, pasted into Claude Code (CC99: in a shell `cc` is the C compiler), and a `set`
    line carries the prompt's status.
  - `board` is the same board the Artifact gets (`sync_board`, built once per tick).
  - `modules` is `project_summaries`, the `cc status` lines.
  - `proofs_owed` is `proofs_owed()`, which reads `owed_rows`.
  - `last_deploy` is `prompt_run.last_deploy_record()`.
  - `deploy_ready` is `deploy_ready_cheap()`: `{ok, waits, line}` from the cheap checks only, the line `/cc` prints.
  - `deploy_asked` (CC75) is the newest Request deploy press since the last deploy record, `{at, line, n}`, or `null`.
  - `results` holds the last 50 presses.

  The file is written to a temp file in the same folder, then `os.replace`d, with mode 0600. Every string passes
  `prompt_sync.redact`. A part that fails is `null` and is named on the `desk:` line; it never stops the write.
- **`inbox/<id>.json`, in.** The page writes one file per press, at most 16 KB:
  `{v: 1, id, kind, ref | ask_id | sid, answer_kind, text, at, by}`. `id` (`[A-Za-z0-9_-]{1,64}`) must match the file
  name. Write it as `<id>.json.tmp` and rename it: a `.tmp` name is never read. Kinds:
  - `answer`: `ask_id`, `answer_kind` approve, change or hold, and `text`;
  - `start`, `cancel`, `remove`: `ref`, a prompt;
  - `accept`, `drop`: `ref`; `merge`: `ref` and `into` (CC78, a prompt a session filed);
  - `queue`: `text` close or open;
  - `pause`: the conductor goes off; `resume`: it goes back on (CC84). Both write `enabled` only;
  - `auto_start`: `text` on or off (CC84, the same setter as `cc conduct auto-start`);
  - `auto_approve`: `text` on or off (CC77, the same setter as `cc conduct auto-approve`);
  - `stop` (CC89): `sid`, the full session id. One `claude stop <short id>` for a **background** session the tick
    lists. Its conductor entry becomes `parked` in the same step, so it is not relaunched, and its open plan, question and
    cost asks are closed with "stopped by the owner". A `review` ask stays open: closed, the landed prompt would never
    ship. The prompt's status, worktree, branch and transcript stay. An entry whose process already ended is only parked.
    - **Refused, nothing runs** (`prompt_ready.stop_refusal` for the last three): a session not on the board, a hand
      terminal ("close it in its terminal"), a `cc-sync-*` session; one that holds the restart window or a deploy lock
      (when the holder names no session, every stop is refused until it closes); one with a `git merge`, `commit`, `push`
      or `rebase`, a deploy-run or a restart running under it; and every one while a main repo has a half-done merge.
    - A failed `claude stop` is a result row with `ok: false`; the entry is not parked and the press is not retried.
  - `message` (CC89): `sid` and `text`. It goes to the session's inbox (`prompt_inbox`, kind `owner`), marked as the
    owner's words from the desk. Hand terminals can get one, `cc-sync-*` sessions cannot. A busy session reads it at its
    next Bash call; any other one at its next prompt, answer or resume. It wakes nobody. It is **not an owner OK** for a
    restart, a cost or a delete: `prompt_quote` reads only what the owner typed in that session.
  - `decision` (CC75): `ref` and exactly one of `text` or `answers` (`{"<part n>": words}`). It goes through CC71's
    `write_needs_answer`: `text` as `answered: <text>`, `answers` per part (the others stay open). "No longer needed"
    on the page is `text: "no longer needed (owner, desk)"`. A refusal (closed prompt, nothing asked, unknown part) is
    a finished result with `ok: false`, not a retry. Like CC71's, it is not an owner OK for a restart.
  - `adopt` (CC75): `ref`. CC70's `adopt_queue`, under the tick's own lock: refused for a live holder, a status other
    than on-branch or running, or a ref the conductor tracks; otherwise the next decide adopts it.
  - `deploy_request` (CC75): `text` optional. One line in `<tracker>/deploys/desk_asks.jsonl`
    (`prompt_requests.desk_ask`), never a request row: it names no prompt, changes no deploy-ready verdict and runs
    nothing. `/cc requests` lists the asks since the last deploy record under "From the desk"; `board.json` carries the
    newest as `deploy_asked: {at, line, n}` until that record. A restart still needs the owner's words in a session.
  - `setting` (CC142): `key` and `value`. `key` is one of `prompt_desk.SETTING_KEYS`: `auto_start`,
    `auto_approve_plans`, `enabled`, `auto_approve_holds.migration`, `auto_approve_holds.restart_deploy`,
    `auto_approve_holds.paid`. Any other key is `.bad` ("setting key is not allowed"). `value` must be JSON `true` or
    `false`; a string or a number is `.bad`. The tick's `setting` callback writes that one key through
    `command_center.set_conduct_setting` and changes this tick's config too. `enabled` takes Pause all's path (`pause`)
    or its way back (`resume`). The result reads `<plain words>: ON|OFF`. Models, effort and cap are not settings: no
    press changes them.
  - These four refuse any field outside `v, id, kind, at, by` and their own: such a file is `.bad`. The older kinds
    keep their CC72 shape.

  `start` (or the Artifact's adopt) of a **parked** prompt resumes its own conversation (CC89, `unpark`): it records one
  answered ask, and `decide` resumes it as it does any answer. Before CC89 a parked entry could not come back.

  No kind restarts a unit or spends credits. The only command a kind runs itself is `stop`'s one `claude stop`.
- **Taken in once.** Each tick takes in the inbox before `decide`, so an answer resumes its session in the same tick,
  as an Artifact answer does. The Artifact's out file is taken in first. Files are applied oldest `at` first, through
  the same functions as `prompt_sync.ingest`: `apply_answers`, `apply_pause`, `apply_queue_op`. Then:
  - **Applied** → renamed `<id>.done`. An `id` that already has a `.done` file is `.bad` and is never applied again.
  - **Malformed** → `<id>.bad`, never applied. That covers a file that is not JSON or not an object, a wrong `v`, an
    id that does not match the file name, an unknown kind, a missing field, a file over 16 KB, a bad `at`, or a ref
    that names no prompt.
  - **Refused** → `.done` with `ok: false`. That is an answer to an ask that is no longer open (the first answer wins:
    the Artifact's, or an earlier press), or a queue press the queue refuses (a finished prompt, one never queued).
  - **Failed** (the apply raised, for example the config could not be written) → the file stays in `inbox/`. Its
    result row names the reason, and the next tick tries again. Presses after it in the same tick still apply.

  Inbox presses never read or move the Artifact's `start_applied_at` mark. They are ordered by their own `at` and are
  once-only by rename, so an Artifact press older than an inbox press is never dropped. `.done` and `.bad` files
  older than 14 days are removed, and at most 500 are kept.
- **`results.json`** keeps the last 50 presses: `{id, kind, at, applied_at, ok, text}`, texts redacted. The board
  carries them, so the page can show "applied", "no longer open" or "not applied, kept: …".
- **The tick's line.** `cc conduct` prints one `desk:` line: `off`, `dry run: nothing written, nothing taken in`, or
  `board.json written HH:MM:SS · N taken in, N bad, N failed, N left`. `--json` has a `desk` key. `--dry-run` writes
  nothing and takes nothing in.

Tests: `tests/test_prompt_desk.py`, `tests/test_desk_sessions.py` (CC87, CC138 `watch`), `tests/test_desk_stop_message.py` (CC89), `tests/test_owner_questions.py` (CC99), `tests/test_command_center_cc138.py` (CC138), plus `tests/test_prompt_sync.py::test_ingest_uses_shared_apply_functions`.
`tests/conftest.py` clears `CC_CLAUDE_BIN`, so a test run from a conductor session never starts the real `claude`.

### The desk's fast lane (CC140, 2026-12-10)

A press is applied within seconds, not at the next tick. `deployment/systemd/cc-desk-presses.path` watches the inbox
(`PathChanged=`) and starts `cc-desk-presses.service` (oneshot, `Nice=10`, the conduct cron line's `PATH` and
`CC_CLAUDE_BIN`, `HOME=/root`), which runs `command_center.py conduct --presses-only`. Its output goes to
`/var/log/cc-conduct-presses.log`, one line per run: `taken N, bad N, failed N, left N; resume <ref> (1.4 s)`.

- **What it does.** It applies the inbox with `take_in` and the tick's own callbacks (`desk_fns` + `desk_take_in`,
  shared with the tick): same checks, same refusals, same `.done`/`.bad`, same `results.json`. For each ask it
  answered, it runs `decide` and keeps only that ask's `resume`, `park` or `close`, so an answer resumes its session in
  the same run. It writes `board.json`'s `results` key and leaves every other key as the tick wrote it, `written_at`
  too. A press that lands while it runs is taken in the same run (up to 5 passes): systemd merges that trigger into
  the running job.
- **What it does not do.** It launches nothing, stops or frees no other session, claims nothing, runs no
  auto-approve, sync or stale-card pass. A Start or Adopt press is queued, and the tick starts it. The cap, the
  memory floor and Pause all hold an answer's resume exactly as a tick would; the tick resumes it later.
- **Timing (live 12-10).** About 3-4 s to read the sessions and asks, then the press itself. It skips the `cc next`
  order (~15 s): a `decision`, `accept`, `drop` or `merge` press still rescans it, as in a tick, so those take longer.
- **The lock.** It takes the tick's own lock (`prompt_conduct.tick_lock`, `<tracker>/conductor.lock`) and waits up to
  20 s (`PRESS_WAIT_S`). If the tick still holds it, the run exits 0 and leaves the press for the tick. A cron tick
  that fires during a fast run prints "another tick is running" and the next tick runs 2 minutes later. Two appliers
  never run at once, and a press is applied once: the rename to `.done`, and `mark_applied` on the ask.
- **Exit 0, nothing done**, when the desk is off, the inbox is empty, or `claude agents` cannot be read.
- **Install (owner only; a session never runs these):**
  `cp /opt/claude-code-hooks-mastery/deployment/systemd/cc-desk-presses.path /etc/systemd/system/`,
  `cp /opt/claude-code-hooks-mastery/deployment/systemd/cc-desk-presses.service /etc/systemd/system/`,
  `systemctl daemon-reload`, `systemctl enable --now cc-desk-presses.path`.
- **Turn it off:** `systemctl disable --now cc-desk-presses.path`. The 2-minute tick goes on applying presses.
- **`cc doctor`**, in the Coordinator section with the desk on: `desk fast lane` PASS (installed as in the repo and
  active), WARN (installed but inactive, or the installed copy differs from the repo's), OFF (not installed, with
  the install lines).

Tests: `tests/test_conduct_presses_only.py`.

## Session feed: what each session is doing now (CC138, 2026-12-08)

Each session keeps one small file that says what it is doing now. `cc watch` prints it. CC139 shows it on the desk.

- **Who writes it.** The session's own PostToolUse and Stop hooks call `scripts/session_feed.py` `write_for`. There
  is no daemon. The write reads only the transcript's last 64 KB.
- **Where.** `<prompts.conduct.desk.dir>/watch/<first 8 chars of the session id>.json` (default
  `/opt/neurogenserver/var/cc-desk/watch/`). `CC_WATCH_DIR` overrides the folder; the tests point it at a tmp dir.
  The file is written whole (temp file, then rename), mode 0600.
- **Fields.** `now` (the newest step, one line), `waits`, `steps`, `ref` (the prompt the session holds), `model`,
  `effort`, `tty`, `worktree`, `sid`, `written_at`.
- **Steps.** The last 20, each `{at, kind, text, result?}`. Kinds: `say` (the session's own text), `edit` (Edit, Write,
  NotebookEdit), `read` (Read, Grep, Glob), `run` (Bash and any other tool), `agent` (Agent, Task), `ask`
  (AskUserQuestion, `command_center.py ask`), `wait` (ScheduleWakeup, Monitor). A Bash step is its description and the
  command's first line. `result` is `ok`, or `failed: <the first line of the error>`. A tool's output never gets in.
- **Caps.** A text keeps 3 lines and 300 characters.
- **`waits`.** `permission: <reason>` (the tracker says it waits on the owner), `owner ask <id>` (an open ask of the
  session or of its prompt), `idle since <time>`, else `nothing`.
- **Scrub.** Every text passes `scrub`. The older redactor (`prompt_sync.redact`) runs first; its hits read
  `[secret]`. Then CC138's rules: `Authorization`/`Cookie`/`Set-Cookie` headers, curl `-b`/`--cookie`, `NAME=value`
  env lines, `key`/`token`/`password`/`secret`/`credential` names with a value, `--token`-style flags, and long opaque
  strings with letters and digits (paths, uuids and git shas stay readable). Their hits read `<redacted N chars>`. A
  step that touches a sensitive file (`.env*`, `*api_keys*.json`, `secrets.json`, `credentials.json`) keeps only its
  description or path, never the command or the error.
- **Cost.** The hook's budget is 150 ms; a write measured about 20 ms. Any error is swallowed and goes to the
  tracker's `tracker.log`: the feed never breaks a hook.
- **Clean-up.** A feed not written for a day is removed by the 04:30 clean-up (`scripts/test_scratch_janitor.py`,
  run by neurogenserver's `cleanup_dev_copies.py`, and at the end of each nightly run). Each is a `session feed` row
  with `action: remove`; a dry run only lists them. A prune error never fails the janitor.
- **`cc watch <target> [--follow]`.** `target` is 4 or more characters of a session id, or a prompt (`module/ID` or
  `ID`), which means the session that holds it. It prints a header (sid8, ref, model/effort, tty, worktree,
  `written_at`), `now:`, `waits:` and one block per step: local time, kind, text (more lines indented), `→ result`.
  `waits` is worked out again at read time from the tracker, because a permission wait starts after the last hook
  write. Every line passes `scrub` again. An unknown target, an ambiguous prefix or a session with no feed exits 2
  with one line on stderr. `--follow` checks the file every second and reprints when it changes; Ctrl-C ends it.
- **Read-only.** `cc watch` writes nothing and sends nothing to the session. It takes no input.

Tests: `tests/test_session_feed.py`, `tests/test_session_feed_scrub.py`, `tests/test_command_center_cc138.py`,
`tests/test_desk_sessions.py` (`watch`), `tests/test_test_scratch_janitor_20261129.py` (the prune).

## Auto-approve plans (CC77, 2026-11-29)

The owner, 11-29: "build a toggle to auto-approve plans, more risky, but I rarely turn plans down". With the toggle on,
the tick approves a waiting **plan** for the owner, as if they had pressed Approve, when every guard rail below holds.
Everything else still waits for the owner.

- **The key.** `prompts.conduct.auto_approve_plans`. It is off by default, and a missing key means off. Only
  `set_auto_approve_plans(on)` writes it: `cc conduct auto-approve on|off`, or a desk press `{kind: "auto_approve",
  text: "on"|"off"}`. **The off switch** is `cc conduct auto-approve off`. `cc conduct off` also stops it, because
  auto-approve only runs while the conductor is on.
- **When it runs.** In `cmd_conduct`, after the Artifact's answers and the desk inbox, before `decide`. It only writes
  the answer: `prompt_asks.answer(id, "answered: auto-approved (owner toggle)", "approve")`. The resume is then the
  usual path in the same tick: `_resume_for` gives `("build", APPROVED)`, and `apply` stops the session and resumes it
  on Opus. An answer the owner gave in that tick wins, because only unanswered asks are looked at.
- **The rails** (`prompt_conduct.auto_approvable`). An ask is approved only when all of these hold:
  1. it is a `plan` ask, not answered, from a tracked session that is at its plan (`question`, `cost` and `review`
     asks always wait);
  2. the prompt is free (`paid_reason(cost)` is empty) and its `needs_owner` is "no" or absent;
  3. the plan file can be read and fits whole in the sync's `text_cap` (20 000 characters);
  4. the plan text (and the ask's text) mentions none of `prompt_conduct.RISKY`, matched case-insensitive from the
     start of a word, with -s, -d, -ed, -ing or -ment endings. The groups are: a database migration (`migration`,
     `alembic`); a restart or deploy (`restart`, `deploy`); deleting data (`drop table`, `delete from`, `truncate`,
     `rm -rf`, `delete user`); a site build (the internal build words). "redeployment" does not match. Note that a
     plan which only *says* "no restart" or "no migration" also waits: this list does not read negations;
  5. this session has had no auto-approval yet. It is one per session, read from the session's `auto_approved` entry
     and from any earlier ask of the session already answered this way. A changed plan, asked a second time, waits.
  6. the conductor is on (`enabled`).

  A plan the rails hold waits for the owner, as before. The tick prints `auto-approve holds <ref> plan <id>: <why>`.
  With the toggle on, its card gets `auto_wait: "<why>"`. The why names the group in plain words, never the codename.
- **Where approved plans are kept.** Each approval is a row `{ref, title, at, ask_id, text}` (title and text
  redacted, text capped at `text_cap`). The last 20 rows are kept in the conductor's state file
  (`<tracker>/conductor.json` › `plans_approved`). The board carries them as `plans_approved` (`board.json` and the
  Artifact; `prompt_sync.fit` shrinks their texts like the cards'), with `conduct.auto_approve_plans`. `cc asks`
  prints the toggle in its header and marks each such row `auto-approved (owner toggle)`.
- **The tick's lines.** The `Conduct ·` header ends with `auto-approve plans ON|OFF`. Each approval prints
  `auto-approved <ref> plan <id>`. `--dry-run` answers nothing and prints `would auto-approve …` or `auto-approve
  holds …`. `--json` has an `auto_approve` key: `{on, lines, waits, approved}`.
- **Holds the owner can switch off (CC142).** Three rails have a name: `migration` (a database migration),
  `restart_deploy` (a restart or deploy) and `paid` (the prompt costs credits). They live in
  `prompts.conduct.auto_approve_holds` (`prompt_conduct.HOLDS`). Each is ON by default, and a missing name means ON.
  With one switched off, that rail is skipped: a plan that mentions a migration, say, is approved when every other
  rail holds. If the plan also mentions a later group, that group's reason is given. With every hold on, the reasons
  and the tick's lines are the same as before.
  - **Never switchable:** a non-plan ask, an answered ask, a session not at its plan, `needs_owner`, an unreadable
    plan, a plan too long to show whole, deleting data, a site build, one auto-approval per session, and the conductor
    being on.
  - **Switches:** `cc conduct auto-approve hold migration|restart-deploy|paid on|off` (`restart_deploy` is accepted
    too), or a desk `setting` press with key `auto_approve_holds.<name>`. Both write through
    `command_center.set_auto_approve_hold`, which changes that one name only. `cc conduct auto-approve on|off` is
    unchanged.
  - **Approving a plan runs no deploy and applies no migration.** The session only goes on to build. Its restarts and
    migrations still go through `/deploy`, the deploy windows and the guards in CLAUDE.md §3 and §4.
  - **Counts.** Each tick (not `--dry-run`) records which hold kept each plan waiting:
    `conductor.json › auto_holds` = `{ask id: {key, at}}`. `key` is `migration`, `restart_deploy`, `paid` or `other`.
    A plan's row is overwritten each tick, dropped when it is auto-approved, and pruned after 24 hours (the newest 500
    are kept). `prompt_conduct.holds_24h(state, now)` counts the plans per named hold over the last 24 hours. The desk
    board carries the counts as `conductor.holds_24h`. The log (`/var/log/cc-conduct.log`) is never read for them.

Tests: `tests/test_conduct_auto_approve.py`, plus
`tests/test_prompt_desk.py::test_auto_approve_inbox_kind_calls_the_same_setter` and the CC142 `setting` tests there.

## Fix prompts a session files (CC78, 2026-12-02)

A session that sees a fault may file its own fix prompt. Auto start does not run it until the owner answers.

**The rule.**
- A session may file a fix prompt **only for something it saw itself**: a failing test, an error line, a wrong value. The
  evidence is quoted in the prompt, under `## Evidence` (the command and its output, or the file and line).
- It goes in the module that owns the area, after a duplicate check: `cc prompts pending --module <module>` and
  `gh issue list --search "<words>"`.
- At most **2 per session**. Never a paid prompt. One GitHub issue each.
- Frontmatter: `filed_by: <session id>` and `accepted: no`.
- It does not start until the owner accepts it, with one exception: a 0-credit bug fix whose prompt names a failing repro
  test, with no migration and no restart or deploy.

**The gate** (`prompt_conduct.filed_gate`, called in `decide`). A prompt with no `filed_by` is never gated. A filed one is
skipped with "filed by a session: waits for your Accept". This holds in auto and fixed mode, and for a ref in the queue:
`cc conduct add` or Start does not open it, only Accept does. The exception (`auto: bug fix with a repro test`) needs all
of these:
1. `needs_owner` is "no" or absent, and the prompt is free (`paid_reason`);
2. `## Tests` names a test node (`tests/….py::test_…`) on a line that says it fails, or in the list under such a line;
3. the prompt's text mentions nothing in `prompt_conduct.RISKY` (migration, restart or deploy, data deletion, a build).
   Like CC77's rail, this does not read negations: "no restart" also waits;
4. its session filed at most `FILED_CAP` (2) prompts, counting `Pending/` and `Completed/`.

**The owner's answers.** They are for the owner, or a session acting on the owner's words. A session never accepts a
prompt it filed. Each command refuses a prompt with no `filed_by`, or one already closed. No file is deleted.
- `cc accept <ref>` writes `accepted: yes`, the only key it changes. Nothing else writes that key.
- `cc drop <ref>` sets it `skipped` ("dropped by the owner") and closes its issue.
- `cc merge <ref> --into <ref2>` sets it `superseded` with the note `superseded by <ref2's path>`, closes its issue, and
  adds one comment with its evidence (redacted) to ref2's issue. ref2 must be open.

**Where they show.** `cc asks` ("Filed for you"), Needs you on the landing (kind `filed`; one that starts by itself is left
out), and the board: `filed: [{ref, title, filed_by, at, evidence, cost, auto}]`, redacted, evidence capped at 4000
characters. `auto` is "" for one that waits. Desk inbox kinds: `accept` (`ref`), `drop` (`ref`), `merge` (`ref`, `into`).
They call the same functions as the commands. A refusal is a result row with `ok: false`. The page's buttons are CC75.

**`cc audit`** flags an open filed prompt with no text under `## Evidence`, a paid one, one with no issue, one whose
frontmatter passes 4096 bytes, and a session over the cap.

**The weekly digest** (`token_usage_report.py --week`) prints how many were filed, accepted, merged and dropped, with
refs. Filed and accepted come from git history, merged and dropped from the prompt's `stages`.

Tests: `tests/test_conduct_filed_gate.py`, `tests/test_cc_filed_commands.py`, `tests/test_cc_audit_filed.py`,
`tests/test_token_usage_week.py`, plus two in `tests/test_prompt_desk.py`.

## earlyoom: the last line against running out of memory (CC98, 2026-12-03)

CC96 queues resumes; earlyoom (EPEL 1.7) covers what no queue sees: before the server freezes it ends a background
session, a test run or a render, not a customer-facing service. The owner approved these arguments; any change to them
goes back to the owner. `/etc/default/earlyoom` (the packaged file is kept beside it as `earlyoom.rpm-orig-cc98`):

```
EARLYOOM_ARGS="-m 10,5 -s 10,5 -r 3600 --prefer '^(2[.][0-9]+[.][0-9]+|chrome|chrome-headless|headless_shell|python|conda)$' --avoid '^(python3|celery|postmaster|postgres|redis-server|mariadbd|httpd|php-fpm|sshd|sshd-session|systemd|systemd-.*|dockerd|containerd.*|pdns_server|exim|dovecot|firewalld|tmux.*|claude)$'"
```

- **When it acts:** only when available memory AND free swap are both at or below 10 % (about 768 MB and 1.28 GB): TERM;
  KILL at 5 %. It logs the memory and swap it reads every hour (`-r 3600`): `journalctl -u earlyoom`.
- **Whom it picks:** the highest `oom_score` by process NAME (`/proc/<pid>/comm`); `--prefer` adds 300, `--avoid` takes
  300 off (a lower rank, not an exemption). Scored 2026-12-02: preferred 967-978, unlisted 666-672, NeuroGen units 384
  and lower. A background Claude session is named by its version (`2.1.335`), a terminal `claude`. A session it ended
  keeps its transcript and can be resumed. `chrome` is preferred, so a customer's render can be ended too.
- **`[.]`, not `\.`:** systemd drops the backslashes when it splits `$EARLYOOM_ARGS`. Check what really arrived in
  `/proc/<pid>/cmdline`.
- **Dry run:** as `nobody` with `--dryrun` and `-m 99,98 -s 99,98` it names its first choice and kills nothing. Never
  test by filling the server's memory.
- **`cc doctor`**, section Server: PASS active, WARN installed but not active, OFF not installed.
- **Undo:** `systemctl disable --now earlyoom`.

Tests: `tests/test_cc_doctor.py::test_earlyoom_line`.

## Host role: the server or the laptop (CC110, 2026-12-05)

The laptop command center (WSL2) uses the server's paths, so one marker file tells the boxes apart:
`/etc/neurogen-host` (`NEUROGEN_HOST_FILE` overrides) holds `server` or `laptop`. **Missing = `server`**: production has
no marker and behaves as before. Any other text is an error that names the file (`scripts/host_role.py`).

- **What refuses on a laptop:** `command_center.py deploy-run`, `deploy-ready`, `deploy-check`, `next-cache`, `hold`,
  `unhold`, `adopt-branch` (CC108), `proofs --run` (plain `proofs` still reads); `deploy_windows.py run`; `nightly.py`;
  `night_launch.sh`; `morning_run.py`; `deploy_launch.sh`; in NeuroGenServer `scripts/restart_web.sh` and `scripts/git-auto-sync.sh`. Each
  prints `host: laptop: <what> runs on the server only` and exits 4 before it reads or writes anything.
- **Shell callers:** `python3 scripts/host_role.py require "<what>" || exit $?` (4 on a laptop, 2 on a bad marker).
  `host_role.py` alone prints the role.
- **Limits per box:** the tracker config's top-level `host` block, read by `scripts/slots.py`: `slots` and `memory_max`
  per class (`test`, `sandbox`, `build`), `min_available_gb`, `psi_limit`. A missing or bad value keeps the server's
  (test 2 / sandbox 1 / build 1; 2G / 3G / 2G; 1.5 GB; PSI 20). `prompts.conduct.mem_floor_gb` and `cap_max` stay where
  they are. Example: `.claude/hooks/utils/session_tracker.config.example.json`.
- **`cc doctor`** prints `host: <role>` first (section Host): WARN when the role is `laptop` and
  `/etc/neurogenserver/vault.key` exists (the wrong box, or a copied secret); FAIL on a bad marker.
- **Status line:** shows `laptop` only on the laptop.
- **Tests** never read the box's marker: `tests/conftest.py` points `NEUROGEN_HOST_FILE` at a missing file. A test of a
  launcher runs a copy whose paths all point into its temp dir (2026-12-05: the first red run of
  `test_launch_scripts_refuse_on_laptop` ran the live `deploy_launch.sh`; the stray deploy-run was killed while it
  waited for the quote, nothing restarted).

Tests: `tests/test_host_role_cc110.py`.

## Laptop work (CC108, 2026-12-05)

A prompt the owner works on from the laptop is reserved for it, so the conductor never starts it in a background session
and no other session claims it; the pushed branch then enters the normal test, verify and land flow with one command.

- **Hold:** `claim <ref> --laptop laptop/<name>` writes `holder: laptop` and `branch: laptop/<name>`; the status stays
  `pending` and no session is needed. Refused: a branch not named `laptop/<name>` (letters, digits, `.`, `_`, `-`), a
  prompt that is not pending, one a live session holds, one already held for the laptop. Committed by pathspec.
- **Live everywhere:** `claim`, `run` (Bash or a `run <path>` message, through `prompt_center.mark_running`) and `set`
  are refused with `<ref> is held for laptop work on <branch>; adopt-branch <ref> takes it over`; `--force` does not
  override it, so a forced write never leaves a stale hold behind. `next`/`next --parallel`/`status <module>` list it
  under Held back (`held for laptop work on <branch>`), so the conductor never picks it; `conduct add` (and a desk
  Start) refuses it; the module's `next` skips it.
- **Shown:** the view's status reads `pending · laptop: <branch>` (`--module` adds a `laptop: <branch>` line), `work`
  has an "On the laptop" block, and the desk's `board.json` has `"laptop": [{ref, title, branch, since}]` (`since` =
  the frontmatter `updated`), read-only rows.
- **Release:** `claim <ref> --release` removes `holder` and `branch` (laptop holds only): plain pending again.
- **Adopt:** `adopt-branch <ref> [--repo PATH]`, from a live server session (server only, CC110; non-interactive, so a
  `--bg` session can run it): `git fetch origin <branch>`, then `git worktree add --track -b <branch>
  <worktree_root>/<module>-<id>-laptop origin/<branch>` (plus the `venv` symlink when `<repo>/venv` exists); the prompt
  becomes `running` under the caller, `holder` goes, `branch` stays. It prints the worktree and the next steps (merge
  main if behind, `affected_tests.py --run`, `/verify`, land with `git merge --no-ff`). Refused: no laptop hold, the
  branch not on origin, the worktree path exists, a local branch of that name exists, a caller that is not a live
  session, a `--repo` that is not `prompts.repo` or a `prompts.repos` path. Not the CC65 `adopt` (a hand session).
- **No expiry:** a hold has no session, so it never lapses by itself. `cc doctor` (Command Center section) WARNs for a
  hold whose branch has had no commit on origin in 7 days, or was never pushed 7 days after the claim (`updated`), with
  `fix: claim <ref> --release`. It fetches each held branch (bounded, no password prompt).

Tests: `tests/test_command_center_cc108_laptop.py`.

## Laptop sessions (CC111, 2026-12-05)

A Claude Code session on the laptop claims, sets, requests and asks as a server session does, but every write happens
on the server (register `Documentation/Laptop-Command-Center-2026-12-04.md`, D2 and D10). The server stays the only
claim authority and the one flocked writer, so no prompt ever starts twice.

- **Gateway** `scripts/cc_remote.py`, the forced command of the laptop's key in root's `authorized_keys`. It reads
  `SSH_ORIGINAL_COMMAND` and allows only:
  - `cc [--session <laptop sid>] <sub> …` for `claim`, `run`, `set`, `request`, `ask`, `view`, `next`, `status`,
    `prompts`, `inbox`, `asks`. It runs `command_center.py --host laptop <sub> …` with the sid as `CLAUDE_SESSION_ID`.
    Options must be spelled in full (argparse abbreviations are refused). `--session` inside the subcommand,
    `--no-commit`, `view --board` and `--html` are refused. A `set --tests/--red` or `ask --file` path that exists on the
    server must lie inside the uploads folder. `run` needs `--session`.
  - `heartbeat`: JSON on stdin (64 KB cap), `{"sessions": [{sid, prompt, cwd, branch, last_tool, last_seen}]}`. Sids
    that are not uuids are dropped. It is stored as `<tracker>/hosts/laptop.json` with `received_at` = server time.
  - `upload <tests|red|ask> <name>`: stdin goes to `/var/lib/neurogen-ops/laptop-uploads/<date>/<id>-<name>`
    (`host.upload_max_bytes`, default 8 MB; over the cap nothing is kept). It prints the server path.
  - `git-upload-pack '/opt/neurogenserver'` and `git-upload-pack '/opt/claude-code-hooks-mastery'` (read only, CC112).

  Anything else, a shell included, is refused with one line `cc_remote: refused: <why>` (exit 2). Every call is
  logged to `/var/log/cc-remote.log` (`ALLOW`/`REFUSE`, the peer address, the command).
- **The key:** `cc_remote.py --print-authorized-key <laptop .pub>` prints the exact line:
  `command="<python> …/cc_remote.py",no-pty,no-port-forwarding,no-agent-forwarding,no-X11-forwarding <key>`. The owner
  adds it by hand. Deleting that line revokes the laptop.
- **Liveness:** a sid listed in the newest heartbeat is live while the heartbeat is at most `host.laptop_live_s` old
  (default 600). `prompt_center.live_session_ids` adds those sids, so `/cc`, holder checks, the hook and the desk all
  see them. A `run` from the laptop writes `host: laptop` with the claim. That prompt's session stays held while the
  laptop is offline: claims, runs and sets by others are refused with
  `<ref> is held by laptop session <sid8> (laptop live | laptop offline since <received_at> | no laptop heartbeat yet);
  claim <ref> --force "<why>" takes it over`. Nothing takes it over automatically, and `mark_running` refuses it on
  the hook path too.
- **Taking it over:** `claim <ref> --force "<why>"` (or a forced `set`) by a server session. The claim clears `host`
  and appends the why to notes. Any server claim writes no `host`, so a stale key from an earlier laptop claim goes.
  CC108 holds (`holder: laptop`) are unchanged.
- **The proxy on the laptop** (role `laptop`, CC110): `command_center.py` sends the subcommands above over `ssh -o
  BatchMode=yes -o ConnectTimeout=10 <host.server_ssh>` (default `ng-server`; `CC_SSH_BIN` replaces `ssh`).
  - A write first sends a heartbeat of the laptop's live sessions, then uploads its file arguments (a results directory
    sends the file `set --tests` would read; a `.txt` with a `.json` twin sends the json) and forwards the command with
    the server paths.
  - It prints the server's output and exits with the server's code. When ssh cannot reach the server (exit 255) it
    prints `server unreachable: claim not made` (or `nothing sent`), exits 3 and writes nothing.
  - `command_center.py heartbeat` sends one heartbeat by hand. The CC116 tick's snapshot is the heartbeat too
    (every 2 minutes once CC114 puts `cc conduct` on a timer).
  - The `run <path>` hook on the laptop runs `command_center.py run <rel>` the same way. The session records the claim
    only when the server made it.
  - The laptop's own prompt files catch up when its tree is fetched (CC112).
- `--host laptop` is honoured only when `CC_REMOTE_GATEWAY=1` (the gateway sets it); typed by hand it is refused.

Tests: `tests/test_cc_remote_cc111.py`.

### Laptop sync (CC112, 2026-12-06)

The laptop follows the server's **live** `main` (GitHub's lags up to 2 h) and copies the sandbox inputs CC113 needs
(register D3, D7). The server stays the only writer of `main` and of prompt state.

- **Gateway verb** `fetch-input [--stat] <name>` (read-only, in `cc_remote.py`). The names are a fixed table under
  `/var/lib/neurogen-test` (`CC_REMOTE_INPUTS` in tests): `schema.sql`, `refdata.sql`, `axe`
  (`cache/axe-4.12.0.min.js`), `tiktoken-cache` (dir), `cdn-mirror` (dir). A file is streamed as it is; a dir comes as a
  tar of its regular, non-dot files (no symlinks, no `cdn-mirror/.lock`). `--stat` prints one JSON line
  `{"name","kind","size","mtime","files"}` (a dir: total size, newest mtime, file count). Any other name, an extra word
  or a path is refused (exit 2, logged); a server file that is missing exits 1 with one line. `CC_REMOTE_REPOS`
  (colon-separated) replaces the two repo paths for the tests only: sshd passes no client env to a forced command.
- **Script** `python3 /opt/claude-code-hooks-mastery/scripts/laptop_sync.py` (Python 3.9). It runs on role `laptop`
  only (`host: server: laptop_sync runs on the laptop only`, exit 4), one at a time (`flock <tracker>/sync.lock`;
  `sync: another sync is running`, exit 0). Config, all optional: `host.server_ssh`, `host.sync.clones` (server path
  → local path; default the same paths), `host.sync.inputs_dir` (default `/var/lib/neurogen-test`).
  - First it stats the five inputs: an unreachable server stops the run there, before anything changes.
  - **Repos:** remote `server` = `<server_ssh>:<path>` is added if missing (an existing one is never changed); `git
    fetch server main:refs/remotes/server/main` over `ssh -o BatchMode=yes -o ConnectTimeout=10` (`CC_SSH_BIN`
    replaces `ssh`); then `git merge --ff-only refs/remotes/server/main`, the only way `main` is written, printing
    `sync: <repo>: main <old7> → <new7> (<n> commits)`. Left alone, one line each: `local main has <n> commits not on
    the server`, `checkout is on <branch>, not main: left alone`, `checkout of main is dirty (<n> files): left alone`
    (tracked files only).
  - **Inputs:** fetched when the server's `(size, mtime, files)` differs from the last copy's, or the local copy is
    missing. A file must arrive with the stat's byte count; it goes to a temp file beside the target, then `os.replace`,
    then the server's mtime (CC113's 48 h rule reads it). A dir's tar is checked member by member (regular files,
    relative, no `..`), unpacked beside the target and swapped in by rename. **axe**'s SHA-512 must equal `AXE_SHA512`
    in the local NeuroGenServer clone's `tests/browser/ux_walk.py` (the one pin); else `sync: input axe: SHA-512
    mismatch: kept the old copy`.
- **State** `<tracker>/sync-state.json`: `{"last_run", "last_good", "items": {"repo:<clone>": {"ok","at","head",
  "detail"}, "input:<name>": {"ok","at","server","detail"}}}` (`server` = the stat of the copy held). `last_good` moves
  only when every item is ok. `cc doctor` on a laptop (section Host) PASSes `last good sync <n> min ago` and WARNs
  past 30 minutes or with no file, fix `python3 <clone>/scripts/laptop_sync.py`; the server prints no line.
- **Exit:** 0 = `sync: up to date` or one line per change; 1 = an item was left alone or failed; 3 = `server
  unreachable: nothing synced (<host>: …)` (the old `last_good` stays); 4 = not a laptop; 2 = a bad host marker.
- The CC116 tick (`cc conduct` on the laptop) runs it first; by hand it runs the same way.

Tests: `tests/test_laptop_sync_cc112.py`.

### Memory on the laptop (CC118, 2026-12-06)

Sessions on both machines follow the same rules and facts (register D9). The server's memory folder
(`~/.claude/projects/-opt-claude-code-hooks-mastery/memory/`) stays the master copy: the laptop pushes what its sessions
wrote, then mirrors the server. How server sessions write memory does not change.

- **Gateway verbs** (in `cc_remote.py`, the work in `scripts/memory_store.py`; `CC_MEMORY_DIR` replaces the folder for
  tests and the proof, else the usage config's `memory_md` folder):
  - `memory-pull --manifest` (read-only): one JSON line `{"files": [{name, sha256, size, mtime, mtime_ns}]}` of the
    top-level regular files (no dot names, so no `.git` and no temp files; no symlinks, no folders).
    `memory-pull <name …>` (at most 200 flat names): a tar, `.manifest.json` first, then those files, each read once so
    its bytes match its line.
  - `memory-ingest` (JSON on stdin, 1 MB cap): `{name, base, content_b64, index_line}`, one JSON reply line, exit 0;
    a refusal is one line on stderr, exit 2. Names `^[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.md$`, UTF-8, at most 512 KB.
    Under `flock <tracker>/memory-ingest.lock`:
    - no server file and no base → `new`: written (temp → `os.link`, never over a file), its index line added at the
      top of `## Current work` (the laptop's own line when it wrote one, else `- [<name>](<file>) — <description>`
      from the frontmatter);
    - same bytes → `same`; server sha = base → `replaced` (temp → `os.replace`);
    - anything else → `conflict`: the laptop's copy is kept as `<stem>.laptop-<YYYYMMDD-HHMM>.md`, the server file is
      untouched, one owner-inbox line (`prompt_inbox`, id `owner-inbox`, kind `memory`); a retried push with the same
      bytes reuses that copy and is not reported again.
    - `MEMORY.md`, `memory_index_more.md`, `memory_index_archive.md` are never sent whole (refused).
  - `memory-ingest --index`: `{added: [...], removed: [...]}`, the laptop's `MEMORY.md` lines since its last pull. An
    added `- ` line that links a file the server has, and whose file has no line yet, is added; a line already there
    counts as present; a reworded line (its file has a line), a line linking no file or a file the server lacks, and
    every removed line are reported (reply + owner inbox), never applied. A conflict copy's stem is cut to 120
    characters, so its name still passes the name rule.
  - Every `MEMORY.md` write is read → temp → `os.replace` (`memory_trim._atomic_write`), refused when the file moved
    since the read and retried 3 times, and refused outright if the new text lacks any line the old one had. No `##
    Current work` heading: the index is left alone and the reply says so.
- **Script** `python3 /opt/claude-code-hooks-mastery/scripts/memory_sync.py` (Python 3.9), role `laptop` only (exit 4),
  one at a time (`flock <tracker>/memory-sync.lock`). Config: `host.sync.memory_dir` (default the usage config's
  folder). State in `<tracker>/memory-sync/`: `manifest.json` (last pulled) and `base-MEMORY.md` (last pulled index).
  - `memory-pull --manifest` first: an unreachable server stops the run before anything changes (exit 3).
  - **Push:** each local file whose sha differs from the last pulled manifest goes to `memory-ingest` with that sha as
    its base (`memory: <name>: sent (new)`, `sent (replaced)`, `conflict, kept on the server as <copy>`). `MEMORY.md`
    is diffed against `base-MEMORY.md` and sent with `--index` (`not applied: <line> (<why>)`); on the first sync
    there is no base, so its lines are not sent (a stale laptop index would undo `memory_trim`). Reported, not applied:
    a changed `memory_index_more.md`/`_archive.md`, a locally deleted file. A name the server cannot take
    (`notes.txt`) is kept here and never sent (reported once per change). A refused or failed send, or a reply the
    script does not know, stops the run before the pull (exit 1). With no state (a first sync, or a lost
    `manifest.json`) a file the server also has with other bytes is not sent, since there is no base to tell who
    changed it: the laptop's copy is saved to `<tracker>/memory-sync/first-sync/<name>` and the server's is pulled.
  - **Pull:** the files whose sha differs come as tars, every member checked (a regular file named in the request,
    its sha as listed). The folder is read again first: a file a session wrote during the sync is left for the next
    run (`written here during the sync, pulled next run`). Each file is written temp → `os.replace` with the server's
    mtime, `MEMORY.md` last; local files the server no longer has are removed; a file with the server's bytes gets the
    server's mtime. Dot entries (the folder's `.git`) are never touched. Then the folder equals the server's, byte for
    byte. Files are replaced one at a time, each atomically, not the folder as a whole: a folder swap needs two
    renames (a crash between them leaves no folder) and would drop `.git`. A narrow window remains between that
    last read and the replace: a session write landing exactly there is lost (sessions write memory seldom; the
    window is one file write long).
- **Exit:** 0 = `memory: up to date` or one line per change (`memory: pulled <n> files, removed <m>`); 1 = a file
  refused or failed, nothing pulled; 3 = server unreachable (`nothing synced`, or `<n> sent before it, nothing
  pulled` when it dropped mid-run); 4 = not a laptop; 2 = a bad host marker.
- The CC116 tick runs it right after `laptop_sync.py`, before the snapshot; by hand it runs the same way.

Tests: `tests/test_memory_sync_cc118.py`.

### Laptop conductor (CC116)

On a laptop (`/etc/neurogen-host` = `laptop`), `cc conduct` runs the laptop's tick (`scripts/laptop_conduct.py`)
instead of the server's. Every 2 minutes (CC114's timer) it runs five steps in this order, and prints one line each:

1. **sync:** `laptop_sync.py`, then `memory_sync.py`. Exit 3 from either = the server is unreachable: nothing goes over
   SSH for the rest of the tick. Any other failure = `sync failed: no new starts`; the rest still runs and reports.
2. **outbox:** `outbox-take` (CC115). Each press the desk routed here goes through `prompt_desk.apply` with the server
   tick's own callbacks: an answer is written to the local ask (decide resumes its session in step 3), a stop runs
   `desk_stop` (one `claude stop`, the entry parked, the prompt's asks closed), a message lands in the local inbox, a
   Start resumes a prompt parked here, an Adopt queues it. An inbox line from the server lands in the local inbox.
   Each press's result `{id, ok, text, applied_at}` is kept in `<tracker>/laptop-conduct.json` and sent with every
   snapshot for an hour (the desk shows the newest snapshot's results only). The status is saved after each item; a
   take whose items did not all run (reply lost, tick killed) is fetched again with `outbox-take --resend` before the
   next plain take, and an item already applied (by press id, else a hash) is skipped. A press that raises is a
   failed result, never a stopped tick.
3. **starts:** `decide`/`apply` as on the server, with no local candidates: new starts come only from
   `conduct-pick --slots <free local slots>`, each launched with the laptop's own copy of the prompt. With
   `builder_host` = server the pick is refused: `builder_host is server: no picks`. A pick whose launch fails, that
   a killed tick never launched, or that the laptop's conductor already has (parked, say: not started again) gives
   its hold back (`cc claim <ref> --release` on the server, retried each tick while the server cannot be reached).
   Every SSH call counts as unreachable after 120 s. The conductor's re-claim of a resumed copy (`do: claim`)
   is sent as `cc --session <sid> claim <ref>` after a heartbeat (CC111). A claim through the gateway by a session of the
   newest laptop heartbeat may take a laptop-held prompt (the hold is for it); a server session is still refused. The week's pace is the server's: it is
   checked in `conduct-pick`, not here.
4. **freed:** CC97's free in auto mode, on the laptop's own limits: tracker config `host.conduct.cap` (default 2) and
   `host.conduct.mem_floor_gb` (default 2.5; CC114 sets both).
5. **snapshot:** sessions, Working now rows, open asks with their plan text, `conductor` (`parked`, `adoptable`),
   usage and the press results, at most 240 KiB (plan texts go first), sent with `snapshot`.

- **Server unreachable:** no new starts, running sessions go on, presses wait on the server. `cc doctor` on the laptop
  shows `conduct snapshot` with the last good snapshot time (WARN past 10 minutes, when the desk shows the laptop
  offline).
- **`conduct --dry-run`:** each step's plan. No sync, no `outbox-take` (it renames on the server), no snapshot; the
  pick is `conduct-pick --dry-run`, which prints the picks and holds nothing.
- The queue and the builder host are the server's: `conduct add|remove|close|builder-host` and `--queue` exit 4 on a
  laptop. `conduct on|off`, `auto-approve`, `auto-start` and `adopt` act on the laptop's own config and conductor.

Tests: `tests/test_laptop_conduct_cc116.py`.

## Failed deploy windows explain themselves (CC137, 2026-12-10)

- A failed `deploy-run` prints one machine line, `FAILED: {json}`: `class` (`memory`, `command`, `proof`, `other`,
  `not-ready`, `migrations`, `locked`), `step`/`of`/`unit` when a step ran, `reason` (at most 160 characters),
  `live`, `not_live` and `continue` (`prompt_run.continue_command`: the owner's `/deploy`, with what comes first).
  Never the owner's quote. A failed step also writes it as `failure` in its deploy record.
- `deploy_windows.py` reads the last `FAILED:` line of the run's log (`read_failure`): the day's report line names
  the step, the reason and class, what is live and not, the continue command and the log; a log with no such line
  keeps the old `deploy-run EXIT=<n> (log …)` text. "Never rerun without the owner" stays.
- `board.json` `last_deploy` adds `class`, `step` and `continue`; the Needs-you deploy row's `do` is the continue
  command (old records keep `/cc deploy-ready`).
- The 10 failed windows of 11-19..12-06: `reports/cc137-failed-windows.md` (all 10 the memory floor; fix prompt CC144).

Tests: `tests/test_deploy_run_failure_result.py`.
