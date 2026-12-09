---
description: Start a project, or a new product area, from scratch (runs on Fable): a short interview, a written plan, one module per section, and the prompts to build it in run order (CC57)
argument-hint: <what you want to build, in as much detail as you have>
model: fable
allowed-tools: Bash(python3 /opt/claude-code-hooks-mastery/scripts/command_center.py:*), Bash(gh issue list:*), Bash(gh issue create:*), Bash(git -C:*), Read, Grep, Glob, Write, Edit
---

# New project

You are planning, not building. You write the plan and its prompts; the code is built later, one prompt per fresh
session.

The idea, in the owner's words:

$ARGUMENTS

Below, `cc` is `python3 /opt/claude-code-hooks-mastery/scripts/command_center.py`. Run `cc where` first: it prints
the config file this session uses, the project repo, the prompts folder and its `README.md`. Never guess these
paths. A separate project has its own tracker config (`SESSION_TRACKER_CONFIG=<its config> claude`); if `cc where`
names a project this idea does not belong in, say so and stop. Read the README's rules at the top (grep for
`For sessions: the rules`, `**Issue.**`, `**New prompt.**`, `**Never.**`, then Read with offset/limit) before
writing any prompt.

1. **Interview once.** In one message, ask only the questions the idea above does not answer (eight at most):
   - who uses it, and for what;
   - the three to five things a user must be able to do at launch;
   - the stack, or "choose for me" (in an existing project: its own stack, unless the idea says otherwise);
   - where it will run;
   - logins, payments and personal data (who pays for AI usage: the project's billing rules);
   - outside services it needs;
   - what is out of scope;
   - spending limits (paid APIs, hosting, credits for proofs).

   Then stop and wait for the answers.
2. **Write the plan** to `<repo>/Documentation/<Name>-Plan-<YYYY-MM-DD>.md`, with these parts:
   - a summary;
   - the users;
   - the launch scope, and what is out of scope;
   - the stack and why;
   - an architecture sketch;
   - a **modules table**: one module per section of the product, with what it owns;
   - the **milestones**;
   - risks and open questions.

   Modules are short, capitalized folder names (`Setup`, `Data`, `Api`, `Web`, `Auth`, `Billing`, `Ops`); reuse an
   existing module folder when one owns the area (`cc prompts pending` lists them). The milestones run in order:
   - **M0 Setup:** the skeleton, a test runner with one passing test, the build/test/run commands written down.
   - **M1 Walking skeleton:** the thinnest version of the main user flow working end to end.
   - **M2 Launch features:** each one a vertical slice (data, logic, screen, test).
   - **M3 Deploy and ops:** the unit map, backups, monitoring, the first deploy (through the project's deploy rules).
   - **M4 Launch check:** a final review prompt, `run_last: true`.
3. **Create the modules.** For each new module, create `<prompts>/<Module>/` with `Pending/`, `Completed/` and a
   `<Module>-00-README.md` holding one paragraph on what it owns.
4. **Write the prompts** milestone by milestone, by the same rules as `/new-prompt` (`.claude/commands/new-prompt.md`
   in the command center: README frontmatter, a `` Paste: `run /full/path` `` line under the title, Goal / Context /
   Do / Done when with one `live:` bullet / Tests / Proof):
   - each prompt fits one session (under about 250k tokens), with one checkable outcome and about six steps;
   - each has a test that fails first;
   - `depends_on` links them across modules (`<module>/<ID>`), so `cc next` only offers what can start;
   - an owner decision goes in `needs_owner`;
   - each has a `proof_class:` (free-cmd, free-hand, paid, owner, event); a free proof names a `proof_cmd` +
     `proof_account`, or says in `## Proof` why it cannot.

   Write up to about 30 prompts in full. If the plan needs more, write M0 and M1 in full and list the later
   prompts in the plan's milestone table as "to write". They are written with `/new-prompt` once the earlier
   milestones land, because plans change once code exists.
5. **Show the tracker settings.** If a module must wait for another, show the `prompts.project_order` lines to
   add to the tracker config, for example `[{"first": "api", "then": "web", "until": ["A3"]}]`. Never edit the
   config unless the owner says so.
6. **Open the issues and commit.** One GitHub issue per prompt (owner rule): `gh issue list --search "<Module>
   <ID>" --state all` first to check for a duplicate, then `gh issue create`, the number into `issue:`. Run
   `cc --board`, then `git -C <repo> diff HEAD -- <files>` and commit the plan, the module folders and the prompts
   with a pathspec (`git -C <repo> commit -m "docs(prompts): plan <name>" -- <files>`). Never `--amend`.
7. **Check it.** `cc audit --module <module>` for each new module; fix each finding that names your files.
8. **Reply briefly:**
   - the plan's full path;
   - a table of the prompts in run order (milestone, module, ID, title, full path, depends on);
   - the one to three prompts that can start now (`cc next --parallel`), each as `run /full/path`;
   - the decisions that wait on the owner.

   Then stop.
