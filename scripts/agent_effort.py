"""CC132: Fable plans, Opus codes at effort medium.

``agent_effort_warning(payload)`` is the PreToolUse check for an ``Agent`` call: one warning line when a Fable
session sends code-writing work without an ``effort`` key (the subagent would run at the saved per-model level).
Warning only: it never blocks and never raises.
"""
from __future__ import annotations

import json
import os
from typing import Any

# agent types that write code; a call with no subagent_type runs general-purpose
CODE_WRITING_AGENTS = {"builder", "general-purpose", "test-runner", "shield-sentinel", "claude"}


def session_model(transcript_path: Any, tail_bytes: int = 262144) -> str | None:
    """The model of the newest main-chain assistant line in the transcript, or None if it cannot be read."""
    try:
        with open(transcript_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - tail_bytes))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError, ValueError):
        return None
    for line in reversed(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") == "assistant" and not d.get("isSidechain"):
            model = (d.get("message") or {}).get("model")
            if isinstance(model, str) and not model.startswith("<"):  # skip "<synthetic>"
                return model
    return None


def agent_effort_warning(payload: dict[str, Any]) -> str | None:
    """The warning line for a Fable -> code-writing Agent call with no ``effort``, else None."""
    try:
        if payload.get("tool_name") != "Agent":
            return None
        ti = payload.get("tool_input")
        if not isinstance(ti, dict) or ti.get("effort"):
            return None
        kind = ti.get("subagent_type") or "general-purpose"
        if kind not in CODE_WRITING_AGENTS:
            return None
        model = session_model(payload.get("transcript_path"))
        if not model or not model.startswith("claude-fable"):
            return None
        return (f'CC132: this Agent call to {kind} has no effort key. Fable plans, Opus codes at medium: pass '
                f'effort: "medium" (and model: "opus"), or the subagent runs at the saved level.')
    except Exception:
        return None
