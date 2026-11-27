# Memory: MEMORY.md, its cap, and handoff drafts (CC50, 2026-11-22)

The auto-memory lives in `~/.claude/projects/-opt-claude-code-hooks-mastery/memory/`: one fact per file, and
`MEMORY.md`, the index that is loaded on **every** call. Its cap is `prompts.usage.memory_md_cap_kb` in the tracker
config (10 KB = 10,000 bytes; `usage_cache.memory_over` measures it, and `/cc` shows `MEMORY.md N KB > 10 KB` until it
is under).

## Index files

- `MEMORY.md`: the sections (Feedback / working rules, **Current work**, Infra, …). Only "Current work" ever trims.
  Its first line is `- open work: /cc work`: `/cc` tracks the proofs and deploy requests each line would repeat.
- `memory_index_more.md`: every line moved out, under `## Moved <MM-DD>`. It is over 50 KB: grep it, never Read it
  whole.
- `memory_index_archive.md`: memory files that were never indexed.

## `scripts/memory_trim.py`

    python3 scripts/memory_trim.py            # dry run: each line it would move, and why; bytes before → after
    python3 scripts/memory_trim.py --apply    # do it

- **Order (owner 11-22):** every done line moves (even under the cap), then the OLDEST owed lines, one at a time,
  until MEMORY.md is at or under the cap. A line's day is its title's `MM-DD`, else its file name's `_YYYY_MM_DD`,
  else the file's mtime. On a tie, the line lower in the list moves first.
- **Done** means:
  - every `#<issue>` in the line is a prompt whose status is done, superseded or skipped;
  - with no issue, a prompt ID in the title names exactly one prompt (`A23` is two, so it doesn't count) and that one
    is done;
  - or the memory file's frontmatter says `metadata.status: done` (or `superseded`):

        ---
        name: …
        description: …
        metadata:
          type: project
          status: done        # optional (CC50): done | superseded; anything else, or none, counts as open
        ---

- **How it writes:** first a memory-git commit of the two index files (by pathspec), then the more file, then
  `MEMORY.md`. Each goes read → temp in the same folder → `os.replace`. If either file changed since it was read
  (another session's Edit), it writes nothing and exits 2. A crash between the two writes can leave a line in both
  files, and the next run removes it from MEMORY.md without appending it again. A line is never lost. After the
  writes, a second commit records the result.
- **What it never does:** it never edits another section, never deletes a memory file, and is never called from
  `/cc`.
- **Exit codes:** 0 at or under the cap; 1 cap not reached (every "Current work" line that could move did: the other
  sections are over); 2 error or raced (nothing written).
- **When it runs:** nightly, from `scripts/night_launch.sh` (after `nightly.py`, before `morning_run.py`), and by hand.

**Never write an index file with `open(p, 'w')`.** On 11-17 `open(more,'w').write(open(more).read()+…)` truncated the
continued index before reading it: 604 files lost their index line for 2 days
(`feedback_memory_index_truncated_by_open_w.md`). Edit with the Edit tool, or read → temp → `os.replace`.

## Handoff drafts (`reports/handoffs/<sid8>.md`)

At SessionEnd and PreCompact (not Stop, which fires after every response), `.claude/hooks/utils/handoff_draft.py`
writes a draft into the hooks repo's `reports/handoffs/` (`HANDOFF_DIR` overrides). It holds:

- the claimed prompt (full path), worktree, branch and commits, from the session tracker;
- the files changed since the fork point with `main` (`git diff --name-only <fork point>`, so uncommitted edits too);
- the last 5 user asks, 200 characters each (tool results, meta, sidechain and `<system-reminder>`/`<command-…>`
  wrappers skipped).

It is deterministic: no model call, no network. It overwrites only the session's own file; if `<sid8>.md` belongs to
another session, it writes `<full sid>.md`. Any line that matches `handoff_draft.SECRET_PATTERNS` is dropped (API keys,
Stripe/GitHub/Slack/AWS tokens, bearer headers, private keys, `token=`/`password:` pairs). Any error writes nothing and
never fails the hook.

The draft does not replace the handoff (memory file + its MEMORY.md line, `reports/STATUS.md`,
`command_center.py set`); it is what the next session reads when the last one ended without one.

Ideas from ECC (`scripts/hooks/session-end.js`, `scripts/lib/memory-vault-format.js`: the active/superseded
statuses), copied, nothing installed.
