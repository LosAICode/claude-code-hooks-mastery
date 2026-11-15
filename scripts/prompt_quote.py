"""Owner quotes, checked (CC42 Do 4). ``deploy-run --owner-ok``, ``hold``/``unhold --owner``, ``requests --close
--owner``, ``proofs --legacy --close --owner-ok`` and ``park --archive --owner`` quote the owner's words in THIS
session. Before CC42 any non-empty text passed; now the words must appear in one of the owner's own messages in the
calling session's transcript (Claude Code's ``<session>.jsonl``).

Counted: ``type: user`` lines typed by the owner (``origin.kind == "human"``, or no ``origin`` on older lines), with
``<system-reminder>`` blocks cut out. Not counted: tool results, meta lines (hook feedback, caveats), compaction
summaries, task notifications, peer (teammate) messages. Both sides are compared case-folded, curly quotes made
straight and whitespace collapsed; the quote must start and end on a word boundary ("go" is not in "good").

No calling session (cron, the deploy windows under the standing OK) or no transcript for it: ``unchecked`` and the
caller goes on as before, saying so.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "utils"))

OK, REFUSED, UNCHECKED = "ok", "refused", "unchecked"
QUOTE_POLL_S = 2.0
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_INJECTED = ("Another Claude session sent a message", "<teammate-message", "<task-notification", "<system-reminder",
             "<local-command-", "Stop hook feedback", "This session is being continued")
_TRANSLATE = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u00a0": " "})


def normalise(text: str) -> str:
    return " ".join(str(text).translate(_TRANSLATE).casefold().split())


def _quote_core(quote: str) -> str:
    q = normalise(quote)
    while len(q) >= 2 and q[0] == q[-1] and q[0] in "\"'`":
        q = q[1:-1].strip()
    return q


def projects_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECTS_DIR") or Path.home() / ".claude" / "projects")


def transcript_of(sid: str) -> Path | None:
    """The session's transcript: the path its tracker file recorded from the hook payload, else
    ``<projects>/*/<sid>.jsonl``. None when neither exists."""
    from session_tracker import load_session

    try:
        rec = load_session(sid) or {}
    except Exception:
        rec = {}
    path = rec.get("transcript_path")
    if path and Path(path).is_file():
        return Path(path)
    try:
        return next((p for p in projects_dir().glob(f"*/{sid}.jsonl") if p.is_file()), None)
    except OSError:
        return None


def _text_of(content: Any) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        return "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return None


def owner_messages(lines: Iterable[str]) -> Iterator[str]:
    """The text of each message the owner typed, ``<system-reminder>`` blocks removed."""
    for line in lines:
        if '"user"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("type") != "user" or d.get("isMeta") or d.get("isCompactSummary"):
            continue
        origin = d.get("origin")
        kind = origin.get("kind") if isinstance(origin, dict) else None
        if origin is not None and kind != "human":
            continue
        text = _text_of((d.get("message") or {}).get("content"))
        if text is None:
            continue
        if kind is None and text.lstrip().startswith(_INJECTED):
            continue
        yield _REMINDER.sub(" ", text)


def said_in(path: Path, quote: str) -> bool:
    """The quote, whole words at both ends ("go" is not in "good"), in one of the owner's messages."""
    q = _quote_core(quote)
    if not q:
        return False
    pattern = re.compile(r"(?<!\w)" + re.escape(q) + r"(?!\w)")
    try:
        with open(path, errors="replace") as f:
            return any(pattern.search(normalise(t)) for t in owner_messages(f))
    except OSError:
        return False


def owner_said(quote: str, sids: Iterable[str] | None = None) -> tuple[str, str]:
    """(``ok`` | ``refused`` | ``unchecked``, a line to print). ``sids``: the calling session(s); default the
    sessions this process runs under (``prompt_ready.own_session_ids``)."""
    if sids is None:
        import prompt_ready as pr

        sids = pr.own_session_ids()
    sids = sorted({str(s) for s in sids if s})
    if not sids:
        return UNCHECKED, "owner quote not checked: no calling session (cron or a deploy window: standing-OK path)"
    paths = [(sid, transcript_of(sid)) for sid in sids]
    found = [(sid, p) for sid, p in paths if p is not None]
    if not found:
        return UNCHECKED, (f"owner quote not checked: no transcript for session {', '.join(s[:8] for s in sids)} "
                           "(standing-OK path)")
    for sid, path in found:
        if said_in(path, quote):
            return OK, f"owner quote found in session {sid[:8]}'s own messages"
    return REFUSED, (f"refused: {json.dumps(quote)} is not in this session's own messages (session "
                     f"{', '.join(s[:8] for s, _ in found)}). Quote the owner's words exactly as the owner typed them "
                     "here; a peer's message, a tool result or a summary is not the owner's OK.")


def check(quote: str, what: str, wait_s: float = 0.0, sleep: Any = None) -> bool:
    """Print the verdict for ``what`` (the command) and return whether it may go on. ``wait_s``: keep looking that
    long before refusing (``deploy_launch.sh``: Claude Code writes the owner's ``/deploy`` line to the transcript only
    after the skill's launcher has run, ~30 s later)."""
    import time

    sleep = sleep or time.sleep
    verdict, line = owner_said(quote)
    if verdict == REFUSED and wait_s > 0:
        print(f"{what}: waiting up to {int(wait_s)} s for the owner's words to reach this session's transcript",
              flush=True)
        waited = 0.0
        while verdict == REFUSED and waited < wait_s:
            sleep(QUOTE_POLL_S)
            waited += QUOTE_POLL_S
            verdict, line = owner_said(quote)
    if verdict == REFUSED:
        print(f"{what}: {line}", file=sys.stderr)
        return False
    if verdict == UNCHECKED:
        print(line, file=sys.stderr)
    return True
