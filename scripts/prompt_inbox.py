"""A session's inbox: ``<tracker>/inbox/<session id>.jsonl``, one message per line (CC40).

The command center's ``Tell:`` lines, request verdicts and restart-window notices were only printed; a model had to
SendMessage each one to a session name that changes, and a session that was mid-turn, renamed or ended missed it. The
commands now write the recipient's inbox themselves (addressed by session id only), and the hooks read it:
UserPromptSubmit and SessionStart print what is unread, PreToolUse (Bash) prints unread ``window`` messages mid-turn.

Row: ``id, at, from, kind, ref, text, read_at``. Every write takes the inbox's own lock (fcntl) and rewrites the file
atomically (tmp + replace); read messages older than ``KEEP_DAYS`` are pruned on write. A reader never raises: an
unreadable inbox is empty.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

KEEP_DAYS = 14
SHOW_MAX = 10
_SID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


def inbox_dir() -> Path:
    return Path(os.environ.get("SESSION_TRACKER_DIR") or Path.home() / ".claude" / "session-tracker") / "inbox"


def inbox_path(sid: str) -> Path:
    if not _SID.match(sid or ""):
        raise ValueError(f"not a session id: {sid!r}")
    return inbox_dir() / f"{sid}.jsonl"


@contextmanager
def _locked(sid: str) -> Iterator[Path]:
    path = inbox_path(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(f"{sid}.lock"), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield path
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text()
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:  # a torn or hand-mangled line is skipped, never fatal
            continue
        if isinstance(row, dict) and row.get("id"):
            out.append(row)
    return out


def _age_s(row: dict[str, Any], now: float) -> float:
    try:
        return now - datetime.fromisoformat(str(row.get("at"))).timestamp()
    except ValueError:
        return 0.0


def _write(path: Path, rows: list[dict[str, Any]], now: float) -> None:
    keep = [r for r in rows if not (r.get("read_at") and _age_s(r, now) > KEEP_DAYS * 86400)]
    tmp = path.with_name(f".{path.stem}.{os.getpid()}.tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in keep))
    os.replace(tmp, path)


def _iso(now: float) -> str:
    return datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")


def send(sid: str, kind: str, text: str, ref: str | None = None, frm: str | None = None,
         now: float | None = None) -> dict[str, Any]:
    """Append one unread message to ``sid``'s inbox; the row written."""
    now = time.time() if now is None else now
    row = {"id": datetime.fromtimestamp(now).strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(3), "at": _iso(now),
           "from": frm, "kind": kind, "ref": ref, "text": text, "read_at": None}
    with _locked(sid) as path:
        _write(path, _read(path) + [row], now)
    return row


def load(sid: str) -> list[dict[str, Any]]:
    """Every message in ``sid``'s inbox, oldest first ([] when it has none or cannot be read)."""
    try:
        return sorted(_read(inbox_path(sid)), key=lambda r: (str(r.get("at") or ""), str(r["id"])))
    except ValueError:
        return []


def unread(sid: str, kinds: Iterable[str] | None = None) -> list[dict[str, Any]]:
    want = set(kinds) if kinds is not None else None
    return [r for r in load(sid) if not r.get("read_at") and (want is None or r.get("kind") in want)]


def mark_read(sid: str, ids: Iterable[str], now: float | None = None) -> int:
    """Stamp ``read_at`` on each of ``ids`` still unread; how many it stamped."""
    now = time.time() if now is None else now
    wanted = set(ids)
    if not wanted:
        return 0
    with _locked(sid) as path:
        rows = _read(path)
        hit = [r for r in rows if r["id"] in wanted and not r.get("read_at")]
        for r in hit:
            r["read_at"] = _iso(now)
        if hit:
            _write(path, rows, now)
    return len(hit)


def line(row: dict[str, Any]) -> str:
    at = str(row.get("at") or "")[11:16]
    return f"[{at} {row.get('kind')}] {row.get('text')}"


def deliver(sid: str, kinds: Iterable[str] | None = None, header: str = "Inbox (command center)") -> str:
    """The hooks' read: the unread messages as context text (at most ``SHOW_MAX``, newest last, the rest named by a
    ``+N more`` line), then all of them marked read. "" when there is nothing or on any error: a hook never fails
    because of its inbox."""
    try:
        rows = unread(sid, kinds)
        if not rows:
            return ""
        shown = rows[-SHOW_MAX:]
        out = [f"{header}: {len(rows)} unread"]
        if len(rows) > len(shown):
            out.append(f"  +{len(rows) - len(shown)} more: python3 "
                       f"{Path(__file__).resolve().parent / 'command_center.py'} inbox --mine")
        out += ["  " + line(r) for r in shown]
        mark_read(sid, [r["id"] for r in rows])
        return "\n".join(out)
    except Exception:
        return ""
