"""CC50 (2026-11-22): a handoff draft for every session, written at SessionEnd and PreCompact (never at Stop, which
fires after every response): ``reports/handoffs/<sid8>.md`` in the hooks repo (``HANDOFF_DIR`` overrides).

It holds the claimed prompt (full path), the worktree, branch and commits (from the session tracker), the files
changed since the fork point (``git diff --name-only``, uncommitted edits included), and the last 5 user asks
(200 characters each). Deterministic: no model call, no network. Any line that looks like a secret is dropped.
Only the session's own file is written; any error writes nothing (``write`` returns None) and never breaks a hook.
Idea from ECC ``scripts/hooks/session-end.js`` (read only, nothing installed).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

HOOKS_ROOT = Path(__file__).resolve().parents[3]
TAIL_BYTES = 2 * 1024 * 1024
ASKS = 5
ASK_CHARS = 200
MAX_FILES = 200
GIT_TIMEOUT = 3

_SID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]{7,63}$")
SECRET_PATTERNS = [re.compile(p) for p in (
    r"\bsk-(?:ant-)?[A-Za-z0-9_-]{12,}",
    r"\b[rsp]k_(?:live|test)_[A-Za-z0-9]{6,}",
    r"\bwhsec_[A-Za-z0-9]{6,}",
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}",
    r"\bgithub_pat_[A-Za-z0-9_]{16,}",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\bxox[abprs]-[A-Za-z0-9-]{6,}",
    r"\bAIza[0-9A-Za-z_-]{20,}",
    r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"(?i)\b[\w-]*(?:api[_-]?key|secret|token|passw(?:or)?d|pwd)[\w-]*\s*[:=]\s*[\"']?[^\s\"']{6,}",
)]
_WRAPPER = re.compile(r"<(system-reminder|command-[a-z-]+|local-command-[a-z-]+|task-notification)\b.*?</\1>", re.S)


def is_secret(line: str) -> bool:
    return any(p.search(line) for p in SECRET_PATTERNS)


def _out_dir() -> Path:
    return Path(os.environ.get("HANDOFF_DIR") or HOOKS_ROOT / "reports" / "handoffs")


def _git(cwd: str, *args: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _record(sid: str) -> dict[str, Any]:
    from session_tracker import tracker_dir

    try:
        d = json.loads((tracker_dir() / f"{sid}.json").read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _prompt_path(rel: Any) -> str | None:
    if not rel:
        return None
    if os.path.isabs(str(rel)):
        return str(rel)
    try:
        from session_tracker import load_config

        repo = (load_config().get("prompts") or {}).get("repo")
    except Exception:
        repo = None
    return str(Path(repo) / str(rel)) if repo else str(rel)


def changed_files(worktree: str | None) -> tuple[str | None, list[str]]:
    """(fork point sha, files changed since it, uncommitted edits included); (None, []) outside git."""
    if not worktree or not os.path.isdir(worktree):
        return None, []
    top = _git(worktree, "rev-parse", "--show-toplevel")
    if not top:
        return None, []
    base = None
    for ref in ("main", "origin/main", "master"):
        base = _git(top, "merge-base", "--fork-point", ref, "HEAD") or _git(top, "merge-base", ref, "HEAD")
        if base:
            break
    out = _git(top, "diff", "--name-only", base or "HEAD")
    return base, [f for f in (out or "").splitlines() if f][:MAX_FILES]


def _text_of(content: Any) -> str | None:
    """The user's own words in one message, or None (a tool result, or only wrappers)."""
    if isinstance(content, str):
        parts = [content]
    elif isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return None
        parts = [str(c.get("text") or "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
    else:
        return None
    words = []
    for p in parts:
        p = _WRAPPER.sub("", p).strip()
        if p and not p.startswith("<"):
            words.append(p)
    text = " ".join(" ".join(words).split())
    return text or None


def last_asks(transcript_path: str | None, n: int = ASKS) -> list[str]:
    if not transcript_path:
        return []
    try:
        with open(transcript_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            raw = fh.read()
    except OSError:
        return []
    if size > TAIL_BYTES:
        raw = raw.split(b"\n", 1)[-1]
    asks = []
    for ln in raw.decode("utf-8", errors="replace").splitlines():
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("type") != "user" or e.get("isMeta") or e.get("isSidechain"):
            continue
        text = _text_of((e.get("message") or {}).get("content"))
        if text:
            asks.append(text[:ASK_CHARS])
    return asks[-n:]


def _render(sid: str, event: str, rec: dict[str, Any], payload: dict[str, Any]) -> str:
    worktree = rec.get("worktree") or payload.get("cwd")
    base, files = changed_files(worktree)
    prompt = _prompt_path(rec.get("prompt_file"))
    lines = [f"# Handoff draft {sid[:8]}", f"session: {sid} · {event} · {datetime.now().isoformat(timespec='seconds')}",
             "", "Draft written by the hooks (CC50): no model, no network. The real handoff is still the memory file,",
             "reports/STATUS.md and `command_center.py set`.", "", "## Prompt", prompt or "none claimed", "",
             "## Worktree", f"- worktree: {worktree or '?'}", f"- branch: {rec.get('branch') or '?'}", "",
             "## Commits"]
    commits = [c for c in rec.get("commits") or [] if isinstance(c, dict)]
    lines += [f"- {str(c.get('sha') or '')[:9]} {c.get('subject') or ''} ({c.get('repo') or c.get('dir') or '?'})"
              for c in commits] or ["- none"]
    lines += ["", f"## Files changed (since {base[:9] if base else 'HEAD'})"]
    lines += [f"- {f}" for f in files] or ["- none"]
    lines += ["", "## Last user asks"]
    lines += [f"{i}. {a}" for i, a in enumerate(last_asks(payload.get("transcript_path")), 1)] or ["- none"]
    return "\n".join(ln for ln in lines if not is_secret(ln)) + "\n"


def _target(out: Path, sid: str) -> Path:
    short = out / f"{sid[:8]}.md"
    try:
        head = short.read_text(errors="replace")[:400]
    except OSError:
        return short
    return short if f"session: {sid}" in head else out / f"{sid}.md"


def write(payload: dict[str, Any], event: str) -> Path | None:
    """Write this session's draft; the path, or None (nothing written) on any error."""
    try:
        sid = str((payload or {}).get("session_id") or "")
        if not _SID.match(sid):
            return None
        text = _render(sid, event, _record(sid), payload)
        out = _out_dir()
        out.mkdir(parents=True, exist_ok=True)
        path = _target(out, sid)
        fd, tmp = tempfile.mkstemp(prefix=".handoff-", suffix=".tmp", dir=str(out))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return path
    except Exception:
        return None
