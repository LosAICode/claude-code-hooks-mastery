"""CC49 (2026-11-22): the context gate. UserPromptSubmit asks ``gate_text(payload)``; past 250k tokens of context it
returns handoff advice (past 320k, firmer), else "". The context is the latest assistant call's input + cache read +
cache write, read from the END of the transcript only (transcripts get large). Stdlib only; any error gives "": the
gate never blocks a prompt, calls no model and touches no network. ``NEUROGEN_CONTEXT_GATE=off`` turns it off.
Thresholds are absolute token counts, not a percent of the window (ECC context-gate.js, ideas only)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

SOFT = 250_000
FIRM = 320_000
TAIL_BYTES = 1024 * 1024
FIRM_TEXT_MARK = "Stop starting new work now"
NO_PROMPT = "<full path of the prompt>"

_SCRIPTS = str(Path(__file__).resolve().parent.parent.parent.parent / "scripts")


def _call_context(usage: dict[str, Any]) -> int:
    if _SCRIPTS not in sys.path:
        sys.path.append(_SCRIPTS)
    from usage_cache import call_context  # the token report's own sum, so the two never disagree

    return call_context(usage)


def last_context(path: Any, tail_bytes: int = TAIL_BYTES) -> int | None:
    """The latest main-thread assistant call's context in tokens, from the last ``tail_bytes`` of the transcript;
    None when it is missing, unreadable or has no usage there."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            start = max(0, size - tail_bytes)
            fh.seek(start)
            lines = fh.read().split(b"\n")
        if start > 0:
            lines = lines[1:]  # a partial first line
        for raw in reversed(lines):
            if b'"usage"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            msg = entry.get("message") if isinstance(entry, dict) else None
            if (entry.get("type") != "assistant" or entry.get("isSidechain") or not isinstance(msg, dict)
                    or msg.get("model") == "<synthetic>" or not isinstance(msg.get("usage"), dict)):
                continue
            return _call_context(msg["usage"])
    except Exception:
        return None
    return None


def claimed_prompt(session_id: Any) -> str | None:
    """The full path of the prompt this session claimed (session tracker), or None."""
    try:
        import session_tracker as st

        rel = (st.load_session(str(session_id)) or {}).get("prompt_file")
        repo = ((st.load_config().get("prompts") or {}).get("repo")) if rel else None
        return str(Path(repo) / rel) if rel and repo else None
    except Exception:
        return None


def advice(ctx: int, prompt_path: str | None) -> str:
    if ctx < SOFT:
        return ""
    run = f"run {prompt_path or NO_PROMPT}"
    steps = ("finish the unit you are on; write the handoff (memory file + its MEMORY.md line, reports/STATUS.md, "
             "`python3 /opt/claude-code-hooks-mastery/scripts/command_center.py set <module>/<ID> --progress "
             f"\"<what is done, what is next>\"`); end your reply with the next session's `{run}`.")
    if ctx >= FIRM:
        return (f"Context gate (CC49): this session is at {ctx // 1000}k tokens, past {FIRM // 1000}k. "
                f"{FIRM_TEXT_MARK}: every call re-sends all of it. Now {steps}")
    return (f"Context gate (CC49): this session is at {ctx // 1000}k tokens, past {SOFT // 1000}k; every call "
            f"re-sends all of it. Close at the next clean point: {steps}")


def gate_text(payload: Any) -> str:
    try:
        if os.environ.get("NEUROGEN_CONTEXT_GATE", "").strip().lower() == "off" or not isinstance(payload, dict):
            return ""
        path = payload.get("transcript_path")
        if not isinstance(path, str) or not path:
            return ""
        ctx = last_context(path)
        if ctx is None or ctx < SOFT:
            return ""
        return advice(ctx, claimed_prompt(payload.get("session_id")))
    except Exception:
        return ""
