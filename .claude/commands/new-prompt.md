---
description: Turn a task description into session-sized prompt files (runs on Fable); asks only what blocks the plan, splits big work, files one GitHub issue per prompt, prints the full run lines (CC57)
argument-hint: <the task, in detail: goal, what done looks like, what must not change>
model: fable
allowed-tools: Bash(python3 /opt/claude-code-hooks-mastery/scripts/command_center.py:*), Bash(gh issue list:*), Bash(gh issue create:*), Bash(git -C:*), Read, Grep, Glob, Write, Edit
---

# New prompt

You are planning, not building. Write prompt files only; change no code, config or test.

The task, in the owner's words:

$ARGUMENTS

Below, `cc` is `python3 /opt/claude-code-hooks-mastery/scripts/command_center.py`.

1. **Find the folder and the rules.** Run `cc where`. It prints the config file this session uses, the project
   repo, the prompts folder and its `README.md`. Never guess these paths. Read the README's rules at the top (grep
   it: `For sessions: the rules`, `**Issue.**`, `**New prompt.**`, `**Never.**`, then Read with offset/limit; never
   the whole file). The `**New prompt.**` paragraph is the template you follow.
2. **Read what exists, cheaply.** Run `cc prompts pending` and `cc prompts completed`: they show which IDs are
   taken and whether a prompt already covers this task (then say so, with its full path, and stop). The project
   `CLAUDE.md` is already in your context. Grep for the code the task touches, then read only the lines you need.
3. **Ask only what blocks the plan.** If something you cannot work out from the code would change the plan (who
   it is for, what "done" looks like, what must not change, a cost limit, an account to use), ask at most three
   questions in one message and stop. Otherwise go on, and write your assumptions under `## Context`.
4. **Split it into sessions.** One prompt is one fresh session that finishes in under about 250k tokens of
   context: one checkable outcome, about six numbered steps or fewer, a handful of files. Bigger work becomes
   several prompts that each leave the project working. Put foundations first and chain the rest with
   `depends_on` (a bare `<ID>` in the module, `<module>/<ID>` across modules). Never two unrelated changes in one.
5. **Write each prompt** at `<prompts>/<Module>/Pending/<Module>-<ID>-<Short-Title>.md` (the module folder is
   capitalized and already exists; never create a lower-case one), using the next free ID in that module. It starts
   with the README's frontmatter, exactly these keys and nothing written by `set`:
   ```
   ---
   module: <module key, e.g. ops>
   id: <ID>
   order: "<n>"
   status: pending
   needs_owner: "no"
   cost: <session tokens only; N credits, and who pays>
   depends_on: []
   issue: "<number>"
   proof: "<what proves it live, and its cost>"
   proof_class: <free-cmd | free-hand | paid | owner | event>
   ---
   ```
   (a free proof names a `proof_cmd:` + `proof_account:` as the README says, or says in `## Proof` why it cannot;
   `cc audit` flags a free-cmd with no `proof_cmd` and free-hand proofs left over 7 days). Then the title line
   `# <Module> <ID>: <title>` and, under it, the paste line with the prompt's **full path**:
   `` Paste: `run /full/path/to/<Module>-<ID>-<Short-Title>.md` ``. The body has these sections:
   - `## Goal`: what changes for the user, and why (quote the owner's words when they asked for it).
   - `## Context`: what exists today, with file paths; what must not change; your assumptions.
   - `## Do`: numbered steps, each naming the files it touches (work in a worktree, never the live tree).
   - `## Done when`: checkable results, plus one `live:` bullet saying what the owner will see.
   - `## Tests`: the test that fails first and then passes; the affected tests
     (`scripts/affected_tests.py --run`, pure in the jail, full-app in the sandbox, every failure compared with main
     node by node); the fail-first proof for `set … on-main --red` (README, CC52), or why none applies (a hooks-repo
     prompt is exempt).
   - `## Proof`: how to prove it works live, on which probe account, and what that costs in credits.

   A step that needs the owner (a key, a payment, a decision) goes in `needs_owner`. Never write a secret's value,
   a customer's name or data into a prompt.
6. **Open one GitHub issue per prompt** (owner rule): run `gh issue list --search "<Module> <ID>" --state all` in
   the project repo to check for a duplicate first, then `gh issue create --title "<Module> <ID>: <title>"` with the
   prompt's full path and its Goal as the body. Write the number into `issue:`. If `gh` is not logged in, leave
   `issue:` empty and say so in the reply.
7. **Update the board and commit only your files.** Run `cc --board`. Then commit your prompt files, the module
   READMEs and the board with a pathspec: `git -C <repo> diff HEAD -- <files>` first, then
   `git -C <repo> add <files>` and `git -C <repo> commit -m "docs(prompts): <what>" -- <files>`. Never another
   session's lines, never `--amend`.
8. **Check it.** Run `cc audit --module <module>` and fix any finding that names your prompt.
9. **Reply briefly:** one line per prompt in run order, each with its full path (`run /full/path/to/prompt.md`),
   saying which can run in parallel (`cc next --parallel`) and what waits on the owner. Then stop. The build
   happens in a new session, one prompt per session.
