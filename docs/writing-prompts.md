# Writing prompts, and starting a project from scratch

CC57 (#1410): ported from Control Tower v0.4.0 (`docs/writing-prompts.md`); the rules here are NeuroGen's
(`/opt/neurogenserver/Documentation/Prompts/README.md`, top). Commands: `.claude/commands/new-prompt.md`,
`.claude/commands/new-project.md`.

A prompt is one task written down before anyone builds it: what to change, how to test it, what proves it done.
A good prompt is what lets a fresh session finish in one go, under about 250k tokens of context. A vague prompt
makes the session explore, guess and retry, and that is where the tokens go.

You don't write the prompt; Claude does. Your job is the description. Two commands do the rest, both running on
Fable (the planning model) whatever model the session is on:

| Command | Use it for |
|---|---|
| `/new-prompt <task>` | one task, or one feature that may become several prompts |
| `/new-project <idea>` | a new project: the plan, one module per section, and every prompt to build it |

Run them in a **planning session**, not the Command Center: the Command Center stays small and only tracks.

## A request that gets a good prompt

Instead of *"create a Fable 5 prompt to add password reset"*, type `/new-prompt` and fill in what you know:

```
/new-prompt
Goal: users who forget their password can set a new one by email, without contacting us.
Today: login is in web/auth.py; there is no reset. Emails go out through mailer.py.
Done when: "Forgot password" on the login page sends a link; the link works once, for 1 hour;
  the new password logs in; the old one doesn't.
Must not change: the login form's look, existing sessions, the users table's columns (add a new table if needed).
Constraints: no new paid service; use the existing mailer.
Examples: like GitHub's reset flow.
Size: split it if it's more than one session.
```

What each line buys you:
- **Goal** (who, what, why): the session picks the simplest design that meets it, instead of inventing one.
- **Today**: file names save a search. "I don't know" is fine; Claude greps for it.
- **Done when**: the most important line. Write checks someone can run: input → expected output. They become
  the tests.
- **Must not change**: it stops the "while I'm here" refactors that break other work.
- **Constraints**: cost, accounts, deadlines, stack. Unstated limits get broken.
- **Examples**: a link, a screenshot, sample data. They're worth a paragraph of description.

Leave out anything you don't know: `/new-prompt` asks at most three questions, and only ones that change the
plan. It then writes the prompts with their full paths. It splits big work into session-sized pieces chained with
`depends_on`, and opens one GitHub issue per prompt. It ends with the `run <full path>` lines to paste into
fresh sessions.

If you'd rather not use the command, the same request works in any session switched to Fable with `/model fable`,
followed by *"Write a prompt for this task and save it under `Documentation/Prompts/`"*.

## What a good prompt looks like

The template is the `**New prompt.**` paragraph of `Documentation/Prompts/README.md` (`cc where` prints its path). Check each prompt Claude writes against this
list before you run it:

- **One outcome.** If its title needs "and", it's two prompts.
- **About six numbered steps or fewer**, each naming the files it touches.
- **`## Done when` is checkable**, with one `live:` line saying what you will see once it's deployed.
- **A `` Paste: `run /full/path` `` line** under the title, and an `issue:` (one GitHub issue per prompt).
- **`## Tests` names the test that fails first**, then passes. Landing runs the affected tests
  (`scripts/affected_tests.py --run`, the `--tests` file) and the fail-first proof on the merge base (`--red`, CC52;
  hooks-repo prompts are exempt), every failure compared with main node by node.
- **`depends_on` is right**, so `/cc-status` and `cc next` only offer what can start now.
- **`needs_owner` says what only you can do**: a key, a payment, an account, a decision.

## Starting a project from scratch

1. A new product area of NeuroGen needs nothing: `cc where` already names its repo. A separate project needs a git
   repo, a prompts folder with a README, and its own tracker config, started with
   `SESSION_TRACKER_CONFIG=<its config> claude` (`cc where` then names it; `cc doctor` checks it).
2. Start a planning session: `cd /opt/claude-code-hooks-mastery && claude`, then `/new-project <the idea, in detail>`.
3. Answer the interview, a single message of up to eight questions: users, the launch features, stack, where it
   runs, logins and payments, outside services, out of scope, spending limits.
4. Claude writes three things:
   - **`Documentation/<Name>-Plan-<date>.md`:** scope, stack, architecture, a modules table and milestones.
   - **A folder per module:** one per section of the product (`Setup`, `Data`, `Api`, `Web`, `Auth`, `Ops`, …).
   - **The prompts for each milestone, in this order:**
     - **M0 Setup:** skeleton, a test runner with one passing test, the build/test/run commands written down.
     - **M1 Walking skeleton:** the main user flow, thinnest version, working end to end.
     - **M2 Launch features:** each one a vertical slice (data, logic, screen, test).
     - **M3 Deploy and ops:** the unit map, backups, monitoring.
     - **M4 Launch check:** a last review prompt that runs on its own.
5. Read the plan before running anything. It's cheaper to fix a plan than code.
6. Open the Command Center (`/cc`, `/cc-status`) and start the prompts it offers, each in a fresh session:
   `run /full/path/to/prompt.md`. Prompts with no dependency between them can run side by side.
7. After each milestone lands, re-plan the next one. Use `/new-prompt` to add or rewrite the prompts that are
   still pending: what you learned building M1 changes M2. A big plan writes M0 and M1 in full and lists the
   rest as "to write" for this reason.

## Common mistakes

| Mistake | What happens | Instead |
|---|---|---|
| "Improve the dashboard" | The session explores and guesses | Say what's wrong now and what done looks like |
| Two tasks in one prompt | A long session; one half blocks the other | Two prompts, linked by `depends_on` |
| No "must not change" | Refactors that break other sessions' work | Name what stays as it is |
| Planning in the Command Center | Its context grows on every call | A separate planning session |
| Running a prompt you haven't read | A wrong plan built well | Read the prompt first; ask Claude to fix it |
| Continuing in the same session after it lands | A 300k-token session, 5× the cost per step | Hand off, close it, start fresh |
