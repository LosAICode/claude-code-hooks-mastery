---
name: Verify Changes
description: Review all altered files and self-correct any issues found
tags: review, verification, quality, self-correction
---

# Verify Changes

Read all the files you altered and/or created in full, and then — after looking at all in one pass — identify if all is as you expect it to be or if there is anything you might want to think on correcting. Think through and then fix and adjust.

## Process

1. **Gather all modified files**: List every file you created or edited in this session

2. **Read each file completely**: Don't skim — read the full content of each file

3. **Cross-reference changes**: Look at how the files interact with each other:
   - Are imports/exports aligned?
   - Do type definitions match usage?
   - Are function signatures consistent across call sites?

4. **Critical self-review**: Ask yourself:
   - Did I miss anything from the original request?
   - Are there any logical errors or edge cases I overlooked?
   - Is there dead code, unused imports, or leftover debugging?
   - Do error messages make sense?
   - Are there any typos in strings, comments, or identifiers?
   - Did I break anything that was working before?
   - Is the code consistent with the existing codebase style?

5. **Fix issues found**: For each problem identified:
   - Explain what you found
   - Make the correction immediately
   - Verify the fix doesn't introduce new issues

6. **Final confirmation**: Summarize what was reviewed and any fixes applied

7. **Record it (NeuroGenServer, before any restart)**: a restart ships all of main, and the PreToolUse verify gate
   blocks it while code under `modules/` changed on main since the last recorded verify. The gate's message names
   what to verify (`git -C /opt/neurogenserver diff <sha>..main -- modules/`). Once that code is reviewed and any
   fixes have landed on main, record the result:
   `python3 /opt/claude-code-hooks-mastery/scripts/verify_record.py --summary "<verify: PASS / what it fixed>"`
   (it records main's tip). Put the same one line in the restart question to the owner.

## What to Look For

- Missing error handling
- Incomplete implementations (TODOs left behind)
- Hardcoded values that should be configurable
- Inconsistent naming conventions
- Missing or incorrect type annotations
- Logic that doesn't match the stated intent
- Copy-paste errors
- Off-by-one errors
- Null/undefined handling gaps
- Resource cleanup (closing connections, clearing timers)
