# Which rule refuses a build session's commands: CC93, 2026-12-02 (#1502)

**Answer:** not our settings. No settings layer read (user, project, conductor) has an `ask` rule, and nothing probed
is in `deny`. Claude Code's own checks want an approval for these forms even when every command in them is on `allow`,
and don't-ask mode turns each approval into a refusal. Docs (code.claude.com/docs/en/permissions, dontAsk row):
"Auto-denies every call that would otherwise prompt".

## How it was probed
In session e58c670a, a real conductor build session (dontAsk), v2.1.335, one harmless command per call.
The plan's `claude -p` runs were not made: `claude` is not on the allow list and the call was refused; starting it
through an allowed `python3` would have bypassed that. So "with the note, the same task passes" is shown by the passing
controls below, not by a second session.

Every refusal is the same text: `Permission to use Bash has been denied because Claude Code is running in don't ask
mode. IMPORTANT: You *may* attempt …`. It never names the rule, so the rule comes from the docs where they cover the
form ("documented") and otherwise only from the controls ("probe only").

## Results
| Kind | Refused | Passed (control) | Rule |
|---|---|---|---|
| `cd` + `git` (the largest group) | `cd /opt/neurogenserver && git log --oneline -1` | `git -C /opt/neurogenserver log --oneline -1`; `cd <current folder> && git log`; `cd /opt/neurogenserver && ls CLAUDE.md`; `ls ruff.toml; git log` | Documented: "`cd` with `git`: prompts when the `cd` changes into a different directory, since running `git` in a new directory can execute that directory's hooks." |
| Assignment prefix | `FOO=1 ls …`, `PATH=/usr/bin ls …`, `CC_CLAUDE_BIN=/bin/true /opt/neurogenserver/venv/bin/python --version` | `NEUROGEN_SKIP_EVENTLET_MONKEYPATCH=1 ls ruff.toml` (has its own allow rule) | Documented: "An allow rule won't match past an assignment of any other variable" (other than known-safe ones) |
| Expansion | `D=/var/tmp/cc93; ls $D`, `ls $(pwd)/ruff.toml`, `for f in ruff.toml; do ls ruff.toml; done`; in transcripts `echo $CC_CONDUCTOR` | literal paths; `ls $HOME` | Probe only. The docs do not cover these on the allow side |
| `env`, `printenv` | `env FOO=1 ls …`; in transcripts `env \| grep …`, `printenv CC_CLAUDE_BIN` | the plain command | Neither is on `allow`; the docs' list of stripped wrappers does not name `env` |
| `cp` | `\cp -f a b`, `cp -f a b` | `cp a b`, also over an existing file | Probe only: the flag is enough to refuse it (`\cp` without a flag was not tried). `Bash(cp:*)` and `Bash(\\cp:*)` are on `allow` and do not help |
| Redirect to a file | `echo hi > /var/tmp/cc93/r.txt`, `echo hi > cc93-probe.txt` (in the worktree) | `echo hi \| tee /var/tmp/cc93/r.txt`, `2>&1`, `2>/dev/null` | Documented that the target is checked separately ("allows the command, not the target"). Why a target in `/var/tmp` fails that check is not proven |
| Path outside the working directories | `grep -c x /dev/null`; in transcripts `ls`/`grep` on `/var/lib/neurogen-test/…` | the Read tool on `/var/lib/neurogen-test/nightly/2026-11-30/sandbox-1.log` | Documented for reads: no prompt "within the working directory and additional directories" |
| Write under `~/.claude` | Write to `~/.claude/jobs/…/tmp/` | Write to `/var/tmp/cc93/` | The settings' own `_comment` says `~/.claude` stays unwritable; the docs' protected-path list was read only as a summary |
| EnterWorktree | all 7 refused calls listed from the transcripts used `path:` to `/var/lib/neurogen-worktrees/…` | `name:` (this session) | Probe only, not documented. `name:` starts from `origin/main`, which is far behind local `main` in the hooks repo |

After a refused `EnterWorktree(path)`, sessions 154dc71 and a1f1185 still edited files in that worktree by absolute
path or after a `cd`, so the refusal does not block the work.
`git worktree add --detach /var/tmp/cc93/wt main` ran with no refusal (removed again).

A different guard, not don't-ask: after `EnterWorktree(name:)`, `git -C /opt/claude-code-hooks-mastery status` was
refused with "This session is isolated in the worktree … a worktree-isolated session's git operations must target its
own worktree". Such a session leaves with ExitWorktree (keep) before it lands. The note's `git worktree add` + `cd`
route does not use EnterWorktree.

## Fix
`DONT_ASK_NOTE` in `scripts/prompt_conduct.py`, at the end of every launch and resume text: each refused form and the
one to use. It also says: no allowed form = `cc ask question`, never a workaround. `allow`, `deny`, the mode and the
hooks are unchanged.

## Still open
- Live proof: the next conductor build session's first read and first `git worktree add`, with no don't-ask refusal.
- A command with no allowed form still needs an owner decision; this change adds no allow rule. The documented
  pure-test line is not one of them: `NEUROGEN_SKIP_EVENTLET_MONKEYPATCH=1 NEUROGEN_TEST_NO_SHARED_REDIS=1 nice -n 10
  …/python …/run_tests.py --help` passed.
- The desk sync's `upload_asset` refusals (723 of the 2,566 unique refusals in all transcripts) come from the sync
  session's own settings, not from a build session.
