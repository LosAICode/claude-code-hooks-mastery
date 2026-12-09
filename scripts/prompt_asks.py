"""What background sessions need from the owner: ``<tracker>/asks.jsonl``, one ask per line (CC59).

A session the coordinator launched (``CC_CONDUCTOR=1``) cannot stop at a dialog. It records a plan to approve, a
question, a cost to OK or finished work to sign off (``command_center.py ask``), then ends its turn; the coordinator
page answers it (CC60/CC61). The owner decided sign-off comes before shipping, so ``prompt_ready`` WAITs while a
prompt main would ship has a review not yet approved (``review_pending``).

Asks are keyed by the prompt (``module/ID``), not by the session: approving a plan resumes into a copy with a new
session id (CC58). No command answers an ask for the owner: a page answer is not an owner quote, and no session
clears its own review gate. ``answer`` is the page's (and the tests') helper. One exception, CC123: the conductor's
tick and the owner's ``cc asks --close-finished`` close (``hold``, applied) the cards the conductor filed itself and
the plan cards of a prompt already done, deployed, superseded or skipped (``prompt_conduct.closable``). That is
housekeeping, never a session answering its own ask, and it never closes a review, a cost or a session's question.

Row: ``id, at, prompt, session_id, kind, text, file, cost_credits, answer, answer_kind, answered_at, applied_at``.
CC131: kind ``stalled`` is the conductor's card for a session that stalled a second time (the first one it resumes
itself); it carries ``cause`` and ``commit`` and is answered Adopt (``approve``) or Stop (``hold``).
Every write takes the store's lock (fcntl) and rewrites it atomically (tmp + replace). A reader never raises: an
unreadable store is empty, a torn line is skipped. Nothing is pruned.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

KINDS = ("plan", "question", "cost", "review", "stalled")
ANSWER_KINDS = ("approve", "change", "hold")


def store_path() -> Path:
    return Path(os.environ.get("SESSION_TRACKER_DIR") or Path.home() / ".claude" / "session-tracker") / "asks.jsonl"


@contextmanager
def _locked() -> Iterator[Path]:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name("asks.lock"), "a") as fh:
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


def _write(path: Path, rows: list[dict[str, Any]]) -> None:
    tmp = path.with_name(f".asks.{os.getpid()}.{secrets.token_hex(2)}.tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in rows))
    os.replace(tmp, path)


def _iso(now: float) -> str:
    return datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")


def add(prompt: str, session_id: str | None, kind: str, text: str | None = None, file: str | None = None,
        cost: float | None = None, now: float | None = None, cause: str | None = None,
        commit: str | None = None) -> dict[str, Any]:
    """Append one open ask; the row written. ``cause``/``commit``: a ``stalled`` card's (CC131)."""
    if kind not in KINDS:
        raise ValueError(f"ask kind must be one of {', '.join(KINDS)}: {kind!r}")
    now = time.time() if now is None else now
    row = {"id": datetime.fromtimestamp(now).strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(3), "at": _iso(now),
           "prompt": prompt, "session_id": session_id, "kind": kind, "text": text, "file": file,
           "cost_credits": cost, "answer": None, "answer_kind": None, "answered_at": None, "applied_at": None}
    row.update({k: v for k, v in (("cause", cause), ("commit", commit)) if v is not None})
    with _locked() as path:
        _write(path, _read(path) + [row])
    return row


def load() -> list[dict[str, Any]]:
    """Every ask, oldest first, in written order within a second ([] when there are none or the store cannot be
    read)."""
    return sorted(_read(store_path()), key=lambda r: str(r.get("at") or ""))


def open_asks() -> list[dict[str, Any]]:
    return [r for r in load() if not r.get("answer_kind")]


def answer(ask_id: str, text: str, answer_kind: str, now: float | None = None) -> dict[str, Any]:
    """Record the owner's answer on ``ask_id`` (the page's helper; the only command that calls it is CC123's close of
    a finished prompt's leftover cards); the row as written."""
    if answer_kind not in ANSWER_KINDS:
        raise ValueError(f"answer kind must be one of {', '.join(ANSWER_KINDS)}: {answer_kind!r}")
    now = time.time() if now is None else now
    with _locked() as path:
        rows = _read(path)
        hit = [r for r in rows if r["id"] == ask_id]
        if not hit:
            raise LookupError(f"no ask {ask_id}")
        hit[0].update({"answer": text, "answer_kind": answer_kind, "answered_at": _iso(now)})
        _write(path, rows)
    return hit[0]


def mark_applied(ask_id: str, now: float | None = None) -> bool:
    """CC60: the conductor resumed the session with this ask's answer. Check-and-set under the lock: True the first
    time, False when it was already applied (or there is no such ask), so an answer is applied exactly once."""
    now = time.time() if now is None else now
    with _locked() as path:
        rows = _read(path)
        hit = [r for r in rows if r["id"] == ask_id]
        if not hit or hit[0].get("applied_at"):
            return False
        hit[0]["applied_at"] = _iso(now)
        _write(path, rows)
    return True


def set_cause(ask_id: str, cause: str) -> None:
    """CC91: put why the session stalled in an open "stalled: …" ask, once; an answered ask is left as it was."""
    with _locked() as path:
        rows = _read(path)
        hit = [r for r in rows if r["id"] == ask_id and not r.get("answer_kind") and not r.get("cause")]
        if hit:
            rest = str(hit[0].get("text") or "").removeprefix("stalled: ")
            hit[0].update(cause=cause, text=f"stalled: {cause}; {rest}")
            _write(path, rows)


def review_pending(prompts: Iterable[str]) -> dict[str, dict[str, Any]]:
    """{prompt: its newest review ask} for each of ``prompts`` whose newest review is not approved (unanswered, or
    answered ``change``/``hold``: a re-ask is a newer row and replaces it)."""
    want = set(prompts)
    newest: dict[str, dict[str, Any]] = {}
    for r in load():
        if r.get("kind") == "review" and r.get("prompt") in want:
            newest[str(r["prompt"])] = r
    return {p: r for p, r in newest.items() if r.get("answer_kind") != "approve"}
