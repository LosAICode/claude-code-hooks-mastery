#!/usr/bin/env python3
"""Every Claude Code session the hooks have seen, newest first: what it is doing and whether it waits on you.

Reads the files written by .claude/hooks/utils/session_tracker.py (~/.claude/session-tracker/, override
SESSION_TRACKER_DIR). Ended sessions older than 24 h are hidden (--all shows them). A session not ended and not live
shows as "stale?": live is the Command Center's one rule (CC42, ``prompt_center.is_live``): its process is alive
(pid and start time match ``~/.claude/sessions/<pid>.json``), or it has no session file and was seen within 2 h.

    python3 scripts/sessions.py [--all]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "utils"))
import prompt_center as pc  # noqa: E402
from prompt_center import load_sessions  # noqa: E402
from session_tracker import (  # noqa: E402
    HIDE_ENDED_AFTER_S,
    load_config,
    parse_iso,
    tracker_dir,
)

COLUMNS = [("id", 8), ("state", 16), ("seen", 5), ("model", 12), ("task", 44), ("prompt", 16),
           ("worktree / branch", 40), ("last commit", 40)]


def model_labels(cache: dict[str, Any] | None) -> dict[str, str]:
    """CC133: ``opus/medium`` per session from the usage cache's ``sessions`` rows (their latest call)."""
    from cc_render import model_effort

    rows = (cache or {}).get("sessions")
    out = {}
    for sid, row in (rows if isinstance(rows, dict) else {}).items():
        last = row.get("last") if isinstance(row, dict) else None
        if isinstance(last, dict) and last.get("model"):
            out[str(sid)] = model_effort(str(last["model"]), last.get("effort"))
    return out


def load_models() -> dict[str, str]:
    """``model_labels`` of the configured usage cache; empty when there is none. Never raises."""
    try:
        import usage_cache as uc

        return model_labels(uc.load(str((uc.usage_cfg() or {}).get("cache") or uc.DEFAULT_CACHE)))
    except Exception:  # noqa: BLE001 - the column stays empty
        return {}


def prompt_labels(rels: list[str], index: list[Any], moved: dict[str, str]) -> dict[str, str]:
    """``<module>/<ID>`` for each claimed prompt path that is in the index (directly or through a move)."""
    by_rel = {p.rel: p for p in index}
    out = {}
    for rel in rels:
        p = by_rel.get(rel) or by_rel.get(moved.get(rel, ""))
        if p is not None:
            out[rel] = f"{p.module}/{p.id or p.name}"
    return out


def load_labels(sessions: list[dict[str, Any]]) -> dict[str, str]:
    """Labels for the sessions' claimed prompts; empty when there is no prompts config. Never raises."""
    rels = [str(s["prompt_file"]) for s in sessions if s.get("prompt_file")]
    if not rels:
        return {}
    try:
        import prompt_center as pc

        cfg = load_config()
        spec = pc.prompts_cfg(cfg)
        return prompt_labels(rels, pc.scan(cfg), pc.moved_map(spec)) if spec else {}
    except Exception:
        return {}


def display_state(s: dict[str, Any], now: float, alive: dict[str, bool] | None = None) -> str:
    """The /cc state (CC42: ``pc.session_display_state``, so both views agree on who is live)."""
    return pc.session_display_state(s, now, alive=alive)


def visible(sessions: list[dict[str, Any]], now: float, show_all: bool) -> list[dict[str, Any]]:
    keep = [
        s for s in sessions
        if show_all or s.get("state") != "ended" or now - (parse_iso(s.get("last_seen")) or 0) <= HIDE_ENDED_AFTER_S
    ]
    return sorted(keep, key=lambda s: parse_iso(s.get("last_seen")) or 0, reverse=True)


def age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def short_path(path: str | None) -> str:
    if not path:
        return ""
    parts = Path(path).parts
    return "/".join(parts[-2:]) if len(parts) > 2 else path


def fit(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def render(sessions: list[dict[str, Any]], now: float, labels: dict[str, str] | None = None,
           alive: dict[str, bool] | None = None, models: dict[str, str] | None = None) -> str:
    alive = pc.process_states() if alive is None else alive
    waiting = sum(1 for s in sessions if display_state(s, now, alive) == "WAITING ON YOU")
    live = sum(1 for s in sessions if pc.is_live(s, now, alive))
    lines = [f"{live} live session{'s' * (live != 1)} · {waiting} waiting on you", ""]
    lines.append("  ".join(name.ljust(w) for name, w in COLUMNS).rstrip())
    for s in sessions:
        where = short_path(s.get("worktree") or s.get("cwd"))
        if s.get("branch"):
            where += f" @{s['branch']}"
        cells = [
            str(s.get("session_id", ""))[:8],
            display_state(s, now, alive),
            age(now - (parse_iso(s.get("last_seen")) or now)),
            (models or {}).get(str(s.get("session_id") or ""), ""),
            short_path(s.get("task")) if "/" in str(s.get("task") or "") else str(s.get("task") or ""),
            (labels or {}).get(str(s.get("prompt_file") or "")) or Path(str(s.get("prompt_file") or "")).name,
            where,
            str(s.get("last_commit") or ""),
        ]
        lines.append("  ".join(fit(c, w).ljust(w) for c, (_, w) in zip(cells, COLUMNS)).rstrip())
    if not sessions:
        lines.append("(no sessions)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--all", action="store_true", help="include sessions that ended more than 24 h ago")
    args = ap.parse_args(argv)
    directory = tracker_dir()
    if not directory.is_dir():
        print(f"No tracker files yet ({directory}).")
        return 0
    now = time.time()
    shown = visible(load_sessions(directory), now, args.all)
    print(render(shown, now, load_labels(shown), models=load_models()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
