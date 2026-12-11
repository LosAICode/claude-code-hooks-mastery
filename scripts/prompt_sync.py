"""The approval page sync (CC61): carries the asks to the owner's page and the owner's answers back.

The page (``docs/pages/cc-approvals.html``, a private claude.ai Artifact with a ``db``) cannot reach this server, and
``claude -p`` is never offered the Artifact tools (CC58). So each sync is one short ``claude --bg`` session on a
small model, with hooks off (``--setting-sources ""``) and ``dontAsk`` so that it can use nothing but
the claude-artifacts asset and db tools (``ARTIFACT_TOOLS``) and Read/Edit inside the sync folder. Bash and every other tool
are refused. The folder must sit outside ``~/.claude``: Claude Code refuses writes there even with an allow rule.

The tick (``command_center.py conduct``) runs it in three steps:

1. ``ingest``: a finished sync left ``out-<n>.json``, which holds the page's ``answers/*``, ``control/pause`` and the
   uploaded assets. Each answer to an ask that is still open becomes ``prompt_asks.answer`` (so the conductor resumes
   the session in the same tick). A pause newer than the last one applied turns the conductor off. The file is
   renamed ``.done``, so each one is taken in exactly once. CC82: an out file with ``board_set: false`` (or none and
   an ``error`` naming the board) clears the saved hash, so the next tick pushes again. CC64: each ``starts/<id>``
   doc (``{ref, at}``, one per Start pressed on the page) newer than ``start_applied_at`` puts its prompt in the
   conductor's queue. CC66: a doc carries ``op``: ``start`` (the default), ``cancel`` or ``remove`` (take the ref
   out; the last one out CLOSES the queue, ``only = ["none"]``, never opens it), and ``starts/_queue`` ``{ref:
   "_queue", at, op: close|open}``. A press rewrites its ref's doc, and ingest folds each ref to its newest ``at``,
   so Start then Cancel before a sync is never queued. One ordered stream: every op shares the ``start_applied_at``
   mark, applied oldest first.
2. (the conductor decides and acts)
3. ``payload`` + ``due``: the board (strip + cards) is rebuilt. The sync pushes when the board changed. While a card
   waits it polls every ``poll_fast_s`` (300) for ``fast_window_s`` (2 h) after the newest card or answer, then
   every ``poll_slow_s`` (1800). CC64: with no card waiting it still polls every ``poll_slow_s`` while the conductor
   is on and the page offers Start candidates, so a Start press is read within 30 min. It does nothing when idle,
   and never starts while the last sync still runs (past ``timeout_s`` that one is stopped and the next tick starts
   again).

CC63: the board also carries one read-only card per hand session waiting on the owner (``hand_cards``): a session
started by hand in a terminal asks there, not with ``cc ask``, and a lost terminal hid it. Each card says where to
answer it: the terminal it still runs in, or ``/resume <sid>`` (to paste into Claude Code) once its process is gone.
A session whose terminal hung up (SessionEnd ran with reason "other") while it still holds an open prompt is shown
too (owner 11-28).

CC71: the page answers a ``decision`` row too. Each answer is a ``needs/<id>`` doc ``{ref, text, at}``; ingest folds
each ref to its newest doc and hands each one newer than ``needs_applied_at`` to ``needs_answer(ref, "answered:
<words>")`` (the tick writes it with ``set``), oldest first, once. Each Needs-you row says where it is answered
(``answer_where``: here, artifact, elsewhere), with its https ``links`` and, for a plain "yes: …" ask, ``quick``
replies.

Pure parts (``redact``, ``cards``, ``hand_cards``, ``board_hash``, ``due``, ``argv``) take plain data. ``ingest`` and
``launch`` take injected callables, so the tests run without ``claude``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "page_url": None,
    "model": "claude-haiku-5-5",
    "dir": "/var/lib/neurogen-ops/cc-sync",
    "poll_fast_s": 300,
    "poll_slow_s": 1800,
    "fast_window_s": 7200,
    "timeout_s": 600,
    "text_cap": 20000,
    "sent_hours": 24,  # an answered card stays "sent" this long while the conductor has not applied it
    "hand_wait_min": 30,  # CC63: a hand session's turn-end wait shows after this long (a dialog wait at once)
}
NAME = "cc-sync"
IMAGE = re.compile(r"(/[\w./-]+\.(?:png|jpe?g|webp|gif))\b", re.IGNORECASE)
BOARD_MAX = 200_000  # one db document holds 256 KiB
TAIL_BYTES = 262_144  # CC63: a transcript is read from its last 256 KB only
INPUT_WAIT = re.compile(r"waiting for your input", re.IGNORECASE)  # the Notification a turn end sends
HUNG_UP = "other"  # SessionEnd's reason when the terminal went away (each SSH drop of 11-27 19:33-19:52 ended so)
ORDER = {"permission": 0, "lost": 1, "input": 2}
NORMAL_ENDS = ("prompt_input_exit", "clear", "logout")  # CC71: SessionEnd reasons of a deliberate close
PROMPT_PATH = re.compile(r"[\w./-]*Documentation/Prompts/[\w./-]+\.md")  # CC71: a task that is a prompt's path
WORKING_MOVES = ("state", "tty", "since", "what")  # CC69: a Working-now row's fields that move every turn


def config(conduct: dict[str, Any] | None) -> dict[str, Any]:
    got = (conduct or {}).get("sync")
    got = got if isinstance(got, dict) else {}
    out = {**DEFAULTS, **{k: v for k, v in got.items() if not k.startswith("_")}}
    out["dir"] = os.path.expanduser(str(out["dir"]))  # CC62 (CT TW5): the Read/Edit rules need an absolute path
    return out


# --- redaction --------------------------------------------------------------------------------------------------

_SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}|\bwhsec_[A-Za-z0-9]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
]
_ASSIGN = re.compile(r"(?i)\b([A-Z0-9_]*(?:password|passwd|secret|token|api[_-]?key|auth[_-]?key)[A-Z0-9_]*\s*[:=]\s*)"
                     r"(['\"]?)[^\s'\"]{6,}\2")
_URL_CREDS = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s:/@]+:[^\s@/]+@")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b")
_EMAIL_OK = ("@neurogen.invalid", "@example.com", "@example.org", "@noreply.anthropic.com")


def redact(text: str) -> str:
    """``text`` with anything secret-looking or customer-identifying replaced (the page is private, but a card is
    never the place for a key or a customer's address)."""
    out = str(text or "")
    for rx in _SECRETS:
        out = rx.sub("[secret]", out)
    out = _ASSIGN.sub(lambda m: m.group(1) + "[secret]", out)
    out = _URL_CREDS.sub(lambda m: m.group(1) + "[secret]@", out)
    return _EMAIL.sub(lambda m: m.group(0) if m.group(0).lower().endswith(_EMAIL_OK) else "[email]", out)


# --- the board ----------------------------------------------------------------------------------------------------

def _epoch(iso: Any) -> float:
    try:
        return datetime.fromisoformat(str(iso)).timestamp()
    except ValueError:
        return 0.0


def _read(path: str | None, cap: int) -> tuple[str, bool]:
    if not path:
        return "", False
    try:
        text = Path(os.path.expanduser(path)).read_text(errors="replace")
    except OSError:
        return f"(the file {path} cannot be read)", False
    return (text[:cap], True) if len(text) > cap else (text, False)


def cards(asks: list[dict[str, Any]], titles: dict[str, str], blocks: dict[str, str], assets: dict[str, Any],
          now: float, cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """(cards, screenshot paths to upload): every open ask, plus answered ones the conductor has not applied yet
    (shown as sent for ``sent_hours``). Text is the ask's text or its file, capped and redacted."""
    out, uploads = [], []
    for a in asks:
        how = a.get("answer_kind")
        if how and (a.get("applied_at") or now - _epoch(a.get("answered_at")) > cfg["sent_hours"] * 3600):
            continue
        body, cut = _read(a.get("file"), cfg["text_cap"]) if a.get("file") else (str(a.get("text") or ""), False)
        if a.get("file") and a.get("text"):
            body = str(a["text"]) + "\n\n" + body
        images = []
        for p in list(dict.fromkeys(IMAGE.findall(body)))[:6] if a.get("kind") == "review" else []:
            if p in assets:
                images.append(assets[p]["url"] if isinstance(assets[p], dict) else str(assets[p]))
            elif os.path.isfile(p):
                uploads.append(p)
        ref = str(a.get("prompt") or "")
        out.append({"id": a["id"], "ref": ref, "title": titles.get(ref, ""), "kind": a.get("kind"), "at": a.get("at"),
                    "cost": a.get("cost_credits"), "text": redact(body), "truncated": cut,
                    "file": a.get("file"), "blocks_window": blocks.get(ref) if a.get("kind") == "review" else None,
                    "images": images, "sent": how or None,
                    **{k: redact(str(a[k])) for k in ("cause", "commit") if a.get(k)}})  # CC131: a stalled card
    return out, list(dict.fromkeys(uploads))


# --- hand sessions (CC63) -----------------------------------------------------------------------------------------

def last_text(path: str | None, tail: int = TAIL_BYTES) -> str:
    """The last assistant text in a transcript, read from its last ``tail`` bytes only (never the whole file; the cut
    first line is dropped). Sidechain (subagent) entries and tool calls are skipped; "" when there is none."""
    return tail_activity(path, tail).get("last_text", "")


def tail_activity(path: str | None, tail: int = TAIL_BYTES) -> dict[str, str]:
    """CC87: what a transcript's last ``tail`` bytes say the session did last: ``last_text`` (as ``last_text``),
    ``last_tool`` (``session_tracker.tool_summary``: a command's description, never the command), ``last_seen``,
    ``branch``, ``cwd`` and (CC133) the last main assistant line's ``model`` and ``effort`` ("" when unknown); {} when
    it cannot be read. A conductor session has no tracker record: this is its only
    activity."""
    from session_tracker import tool_summary

    if not path:
        return {}
    try:
        with open(os.path.expanduser(path), "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - tail))
            raw = fh.read()
    except OSError:
        return {}
    if size > tail:
        raw = raw.split(b"\n", 1)[-1]
    out = dict.fromkeys(("last_text", "last_tool", "last_seen", "branch", "cwd", "model", "effort"), "")
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("isSidechain"):
            continue
        for k, v in (("last_seen", row.get("timestamp")), ("branch", row.get("gitBranch")), ("cwd", row.get("cwd"))):
            out[k] = str(v or out[k])
        message = row.get("message") if isinstance(row.get("message"), dict) else {}
        if row.get("type") == "assistant" and message.get("model") and message.get("model") != "<synthetic>":
            out["model"], out["effort"] = str(message["model"]), str(row.get("effort") or "")  # CC133
        content = message.get("content") if row.get("type") == "assistant" else None
        if isinstance(content, list):
            blocks = [b for b in content if isinstance(b, dict)]
            text = "\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")
            out["last_text"] = text.strip() or out["last_text"]
            for b in blocks:
                if b.get("type") == "tool_use":
                    given = b.get("input")
                    out["last_tool"] = tool_summary(str(b.get("name") or ""), given if isinstance(given, dict) else {})
    at = _epoch(out["last_seen"].replace("Z", "+00:00"))
    out["last_seen"] = datetime.fromtimestamp(at).astimezone().isoformat(timespec="seconds") if at else ""
    return out


def hand_cards(sessions: list[dict[str, Any]], live: dict[str, dict[str, Any]], conductor_sids: set[str],
               read_tail: Callable[[str | None], str], now: float, cfg: dict[str, Any],
               refs: dict[str, tuple[str, str]] | None = None, holders: dict[str, tuple[str, str]] | None = None,
               background: dict[str, str] | None = None,
               unfinished: set[str] | None = None) -> list[dict[str, Any]]:
    """One read-only card per hand session waiting on the owner: dialog waits, then lost ones, then turn-end waits,
    each oldest first. A tracker ``waiting_on_owner`` session with a dialog wait (a permission prompt, a question)
    shows at once; a turn-end wait ("waiting for your input") only past ``hand_wait_min``. A **lost** session ended
    because its terminal hung up (reason "other": SessionEnd runs on an SSH drop and clears the wait) and is still the
    holder of an open prompt (``holders``: {sid: (ref, title)}, the prompt the card names); it drops off once another
    session takes the prompt, it is finished, or the session runs again. Left out: the conductor's sessions (current
    and retired ids: their asks are cards already) and ``cc-sync-*`` ones. ``live``: {sid: {tty, name}} for the
    sessions whose process runs; a gone one gets ``/resume <sid>`` instead, for the owner to paste into the Claude Code
    session they are in (owner 11-28), with ``cwd``, the folder it started in. ``refs``: {prompt file name: (ref,
    title)}. The text is the session's last assistant text, redacted and capped at ``text_cap`` from its end. No
    field changes while the wait lasts (the page computes the age), so a waiting card does not push the board again
    each tick. CC69: a turn end while the session's own background work runs (``background``: {sid: what}) waits on
    that work, not on the owner: no card until it ends. CC71: a holder is lost only while its prompt is mid-stage
    (``unfinished``: the holder sids whose prompt is still running; None = every holder), never after a normal end
    (``NORMAL_ENDS``): CRM25b's session ended with "other" after its handoff. A session that names its prompt only by
    path (its task) gets that prompt's ref; such a card is dropped when another card already names that ref (one row
    per prompt)."""
    out = []
    for s in sessions:
        sid, run = str(s.get("session_id") or ""), live.get(str(s.get("session_id") or ""))
        hung = (s.get("state") == "ended" and s.get("end_reason") not in NORMAL_ENDS and sid in (holders or {})
                and run is None and (unfinished is None or sid in unfinished))
        if (not sid or (s.get("state") != "waiting_on_owner" and not hung) or sid in conductor_sids
                or str((run or {}).get("name") or "").startswith(NAME + "-")):
            continue
        reason = "The terminal hung up" if hung else " ".join(str(s.get("waiting_reason") or "").split())
        wait = "lost" if hung else "input" if not reason or INPUT_WAIT.search(reason) else "permission"
        if wait == "input" and (now - _epoch(s.get("waiting_since")) < cfg["hand_wait_min"] * 60
                                or sid in (background or {})):
            continue
        text = redact(read_tail(s.get("transcript_path")) or "")  # redacted before the cut: no half secret survives
        cut = len(text) > cfg["text_cap"]
        ref, title = (holders or {})[sid] if hung else session_ref(s, refs, holders)
        by_path = not hung and ref != "" and os.path.basename(str(s.get("prompt_file") or "")) not in (refs or {}) \
            and sid not in (holders or {})
        cwd = str(s.get("cwd") or "")
        out.append({"id": f"hand-{sid}", "kind": "hand", "wait": wait, "ref": ref, "title": title,
                    "at": s.get("last_seen") if hung else s.get("waiting_since"), "sid": sid,
                    "name": str((run or {}).get("name") or sid.split("-")[0]),
                    "task": redact(str(s.get("task") or ""))[:200], "reason": redact(reason)[:200],
                    "text": text[-cfg["text_cap"]:] if cut else text, "truncated": cut, "running": run is not None,
                    "tty": (run or {}).get("tty") or None, "cwd": cwd,
                    "resume": None if run is not None else f"/resume {sid}",
                    "adopt": None if run is not None else f"/cc adopt {sid[:8]}", "_by_path": by_path})  # CC65
    named = {c["ref"].lower() for c in out if c["ref"] and not c["_by_path"]}
    one, seen = [], set()
    for c in sorted(out, key=lambda c: (ORDER[c["wait"]], _epoch(c["at"]))):
        if c.pop("_by_path") and (c["ref"].lower() in named or c["ref"].lower() in seen):
            continue
        seen.add(c["ref"].lower())
        one.append(c)
    return one


def session_ref(s: dict[str, Any], refs: dict[str, tuple[str, str]] | None,
                holders: dict[str, tuple[str, str]] | None) -> tuple[str, str]:
    """CC71: (ref, title) of a tracker session: by its ``prompt_file``'s name, else a prompt path in its ``task`` (L10
    showed twice, once titled with its path), else the prompt it holds; ("", "") when none."""
    names = [os.path.basename(str(s.get("prompt_file") or ""))]
    names += [os.path.basename(m) for m in PROMPT_PATH.findall(str(s.get("task") or ""))]
    for name in names:
        if name and name in (refs or {}):
            return (refs or {})[name]
    return (holders or {}).get(str(s.get("session_id") or ""), ("", ""))


# --- CC71: where a Needs-you row is answered -------------------------------------------------------------------------

_LINK = re.compile(r"https://[^\s<>\"'`]+")
_HANDS = re.compile(r"with !|\btyped? (?:it |them )?(?:with |into )|into the vault|in the vault", re.IGNORECASE)
LINKS_CAP = 3
NEEDS_TEXT_CAP = 1000  # CC99: an answer's words (300 cut them)


def links(text: str) -> list[str]:
    """The https URLs in ``text`` (trailing punctuation dropped), each once, at most ``LINKS_CAP``."""
    out = []
    for m in _LINK.findall(str(text or "")):
        u = m.rstrip(".,;:)]}!?")
        if u not in out:
            out.append(u)
    return out[:LINKS_CAP]


def quick(text: str) -> list[str]:
    """Quick replies for a plain yes/no ask ("yes: …"); [] for anything else (the text box only)."""
    return ["yes", "not now"] if re.match(r"yes:\s", str(text or ""), re.IGNORECASE) else []


def answer_where(kind: str, text: str, urls: list[str]) -> str:
    """here (a decision answered on the page), artifact (its text names a claude.ai artifact to answer in) or
    elsewhere (a terminal, a key typed with ``!``, every non-decision row)."""
    if any(u.startswith("https://claude.ai/") and "/artifact/" in u for u in urls):
        return "artifact"
    if kind != "decision" or _HANDS.search(str(text or "")):
        return "elsewhere"
    return "here"


# CC99: "(1) " at the text's start or after punctuation; "item (2) of the plan" and "M13(1)" are words, not parts
_PART = re.compile(r"(?:^|(?<=[:;,.?!)—])\s+(?:(?:and|or)\s+)?)\((\d{1,2})\)\s+")
_SUGGEST = re.compile(r"\bSuggest:\s*(.+?)(?=\s\(|;|$)")


def split_parts(text: str) -> tuple[str, list[tuple[int, str]]]:
    """CC99: a ``needs_owner`` text as (the words before the first part, [(number, text)]). Numbers must rise but may
    start anywhere, so a text with answered parts taken out still splits. ([], whole text as lead) without numbers."""
    text = " ".join(str(text or "").split())
    marks: list[re.Match[str]] = []
    for m in _PART.finditer(text):
        if not marks or int(m.group(1)) > int(marks[-1].group(1)):
            marks.append(m)
    if not marks:
        return text, []
    ends = [m.start() for m in marks[1:]] + [len(text)]
    return text[:marks[0].start()], [(int(m.group(1)), text[m.end():e].strip(" ;,")) for m, e in zip(marks, ends)]


def question_parts(kind: str, text: str) -> list[dict[str, Any]]:
    """CC99: each question in ``text``: ``{n, text, how, quick, recommend}``. ``how`` is ``answer_where`` for the part
    with the lead before it: here, artifact, or hands (its "elsewhere"). ``recommend`` is what the text itself says
    after ``Suggest:``, "" when it says nothing. A text without numbers is part 1; an empty one has no parts."""
    lead, parts = split_parts(text)
    if not parts:
        lead, parts = "", [(1, lead)] if lead else []
    out = []
    for n, t in parts:
        whole = f"{lead} {t}".strip()
        how, rec = answer_where(kind, whole, links(whole)), _SUGGEST.search(t)
        out.append({"n": n, "text": t, "how": "hands" if how == "elsewhere" else how, "quick": quick(t),
                    "recommend": rec.group(1).strip(" .,") if rec else ""})
    return out


def needs_words(text: Any) -> str:
    """An answer's words on one line, capped: what follows "answered: " in the frontmatter."""
    return " ".join(str(text or "").split())[:NEEDS_TEXT_CAP]


def fit(board: dict[str, Any]) -> dict[str, Any]:
    """Shrink card texts until the board fits one db document."""
    b = copy.deepcopy(board)
    cap = 20000
    while len(json.dumps(b)) > BOARD_MAX and cap > 500:
        cap //= 2
        for c in b["cards"]:
            if len(c["text"]) > cap:  # a hand card keeps its end: the question is there
                c["text"], c["truncated"] = (c["text"][-cap:] if c.get("kind") == "hand" else c["text"][:cap]), True
        for p in b.get("plans_approved") or []:  # CC77: 20 kept plans shrink like the cards
            if len(p.get("text") or "") > cap:
                p["text"], p["truncated"] = p["text"][:cap], True
    return b


def board_hash(board: dict[str, Any]) -> str:
    """The board without its push time and pace; CC67: without each Needs-you item's ``at`` too (derived from an age, it
    must never relaunch a billed sync by itself). CC68: without auto mode's memory-derived ``conduct.cap`` and
    ``conduct.mem_gb`` (they move with MemAvailable; a real start still changes ``working``). CC69: without each
    Working-now row's ``state``, ``tty``, ``since`` and ``what`` (a hand session flips working/waiting every turn; a
    session start or end, or a stage change, still pushes)."""
    b = {k: v for k, v in board.items() if k not in ("pushed_at", "pace")}
    if isinstance(b.get("conduct"), dict):  # mem_gb in every mode; cap only in auto (fixed: the config's number)
        drop = ("cap", "mem_gb") if b["conduct"].get("mode") == "auto" else ("mem_gb",)
        b["conduct"] = {k: v for k, v in b["conduct"].items() if k not in drop}
    if "needs" in b:
        b["needs"] = [{k: v for k, v in it.items() if k != "at"} for it in b["needs"]]
    if "working" in b:
        b["working"] = [{k: v for k, v in it.items() if k not in WORKING_MOVES} for it in b["working"]]
    return hashlib.sha256(json.dumps(b, sort_keys=True, default=str).encode()).hexdigest()[:16]


# --- state --------------------------------------------------------------------------------------------------------

def state_path(cfg: dict[str, Any]) -> Path:
    return Path(cfg["dir"]) / "sync.json"


def load_state(cfg: dict[str, Any]) -> dict[str, Any]:
    try:
        got = json.loads(state_path(cfg).read_text())
    except (OSError, ValueError):
        got = {}
    got = got if isinstance(got, dict) else {}
    return {"n": 0, "hash": None, "pushed_at": 0.0, "polled_at": 0.0, "running": None, "pause_applied_at": None,
            "start_applied_at": None, "needs_applied_at": None, "assets": {}, "last_answer_at": 0.0, **got}


def save_state(cfg: dict[str, Any], st: dict[str, Any]) -> None:
    path = state_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".sync.{os.getpid()}.{secrets.token_hex(2)}.tmp")
    tmp.write_text(json.dumps(st, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


# --- ingest -------------------------------------------------------------------------------------------------------

def out_path(cfg: dict[str, Any], n: int) -> Path:
    return Path(cfg["dir"]) / f"out-{n}.json"


def payload_path(cfg: dict[str, Any], n: int) -> Path:
    return Path(cfg["dir"]) / f"payload-{n}.json"


def board_path(cfg: dict[str, Any], n: int) -> Path:
    """CC82: the board alone; CC71b: uploaded as an asset by this path (it has no Bash to cut it out)."""
    return Path(cfg["dir"]) / f"board-{n}.json"


QUEUE_OPS = ("start", "cancel", "remove", "close", "open", "adopt")  # CC66; CC70: adopt <ref>
QUEUE_DOC = "_queue"  # CC66: the starts/_queue doc closes or opens the whole queue
ANSWER_KINDS = ("approve", "change", "hold")


# CC72: the applying half of ``ingest``, shared with the desk's inbox (``prompt_desk.take_in``); never copied.

def apply_answers(answers: Any, open_ids: set[str], answer: Callable[[str, str, str], Any]) -> list[tuple[str, str, bool]]:
    """Answer each open ask; ``(ask_id, kind, applied)`` per answer of a known kind (an ask no longer open is not
    applied). Bodies of an unknown kind are left out."""
    out = []
    for ask_id, body in (answers or {}).items():
        body = body if isinstance(body, dict) else {}
        kind, text = str(body.get("kind") or ""), str(body.get("text") or "")
        if kind not in ANSWER_KINDS:
            continue
        if ask_id not in open_ids:
            out.append((ask_id, kind, False))
            continue
        answer(ask_id, text, kind)
        out.append((ask_id, kind, True))
    return out


def apply_pause(pause_off: Callable[[], Any]) -> str:
    """Pause all: the conductor's switch goes off."""
    pause_off()
    return "conduct OFF"


def queue_op_ok(op: str, ref: str) -> bool:
    """A known op, and close/open name the whole queue while the others name a prompt."""
    return op in QUEUE_OPS and (ref == QUEUE_DOC) == (op in ("close", "open"))


def apply_queue_op(op: str, ref: str, queue_op: Callable[[str, str], str]) -> tuple[bool, str]:
    """One queue press through ``queue_op``; ``(applied, line)``. A refusal (unknown or closed prompt) is a line."""
    try:
        return True, queue_op(op, ref)
    except (LookupError, ValueError) as e:
        return False, f"{redact(ref)[:80]} not applied: {e}"


def ingest(cfg: dict[str, Any], st: dict[str, Any], now: float, answer: Callable[[str, str, str], Any],
           open_ids: set[str], pause_off: Callable[[], Any],
           queue_op: Callable[[str, str], str] | None = None,
           needs_answer: Callable[[str, str], str] | None = None) -> list[str]:
    """Take in the running sync's out file, if it is there; what happened, in words (``st`` is updated)."""
    run = st.get("running")
    if not run:
        return []
    path = out_path(cfg, int(run["n"]))
    if not path.exists():
        return []
    msgs = []
    try:
        got = json.loads(path.read_text())
        if not isinstance(got, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as e:
        path.replace(path.with_suffix(".bad"))
        st["running"] = None
        return [f"sync {run['n']}: out file unreadable ({type(e).__name__}), kept as {path.with_suffix('.bad').name}"]
    for ask_id, kind, applied in apply_answers(got.get("answers"), open_ids, answer):
        if applied:
            st["last_answer_at"] = now
            msgs.append(f"answer {ask_id}: {kind}")
    pause = got.get("pause")
    if isinstance(pause, dict) and pause.get("paused") and str(pause.get("at") or "") > str(st.get("pause_applied_at") or ""):
        line = apply_pause(pause_off)
        st["pause_applied_at"] = str(pause.get("at"))
        msgs.append(f"pause from the page ({pause.get('at')}): {line}")
    starts = got.get("starts") if isinstance(got.get("starts"), dict) else {}
    done = str(st.get("start_applied_at") or "")
    newest: dict[str, tuple[str, str]] = {}  # CC66: ref -> (at, op), the newest press wins
    for b in starts.values():
        if not (isinstance(b, dict) and isinstance(b.get("ref"), str) and b.get("at")):
            continue
        op = str(b.get("op") or "start")
        if not queue_op_ok(op, b["ref"]):
            continue
        if str(b["at"]) > newest.get(b["ref"], ("", ""))[0]:
            newest[b["ref"]] = (str(b["at"]), op)
    for at, op, ref in sorted((at, op, ref) for ref, (at, op) in newest.items() if at > done) if queue_op else []:
        msgs.append(f"{op} from the page ({at}): {apply_queue_op(op, ref, queue_op)[1]}")
        st["start_applied_at"] = at
    needs = got.get("needs") if isinstance(got.get("needs"), dict) else {}
    done_n = str(st.get("needs_applied_at") or "")
    latest: dict[str, tuple[str, str]] = {}  # CC71: ref -> (at, words), the newest answer wins
    for b in needs.values():
        if not (isinstance(b, dict) and isinstance(b.get("ref"), str) and b["ref"] and b.get("at")):
            continue
        if needs_words(b.get("text")) and str(b["at"]) > latest.get(b["ref"], ("", ""))[0]:
            latest[b["ref"]] = (str(b["at"]), needs_words(b.get("text")))
    for at, words, ref in sorted((at, w, ref) for ref, (at, w) in latest.items() if at > done_n) if needs_answer else []:
        try:
            line = needs_answer(ref, "answered: " + words)
        except (LookupError, ValueError) as e:
            line = f"{redact(ref)[:80]} not applied: {e}"
        msgs.append(f"answer from the page ({at}): {line}")
        st["needs_applied_at"] = at
    for p, a in (got.get("assets") or {}).items():
        if isinstance(a, dict) and str(a.get("url") or "").startswith("/_blob/"):
            st["assets"][p] = {"id": a.get("id"), "url": a["url"]}
    error = str(got.get("error") or "")
    if got.get("board_set") is False or ("board_set" not in got and "board" in error.lower()):
        st["hash"] = None  # CC82: due() pushes again next tick
        st["board_error"] = {"n": int(run["n"]), "error": redact(error)[:120]}
        msgs.append(f"sync {run['n']}: board not set: {st['board_error']['error']}: pushed again next tick")
    else:
        st["board_error"] = None
        ba = got.get("board_asset")
        if got.get("board_set") is True and isinstance(ba, dict) and str(ba.get("url") or "").startswith("/_blob/"):
            st["board_asset"] = {"id": ba.get("id"), "url": ba["url"]}  # CC71b: the next push deletes it
    path.replace(path.with_suffix(".done"))
    st["running"] = None
    return msgs


def timed_out(st: dict[str, Any]) -> str:
    """CC83: the running sync never wrote its out file: forget it and clear the hash, so ``due`` pushes its board
    again next tick (like CC82's ``board_set: false``); the message, in words. The caller stops the session."""
    n = int((st.get("running") or {}).get("n") or 0)
    st["hash"] = None
    st["board_error"] = {"n": n, "error": "timed out"}
    st["running"] = None
    return f"sync {n}: timed out: pushed again next tick"


# --- due + launch -------------------------------------------------------------------------------------------------

def due(st: dict[str, Any], h: str, board: dict[str, Any], now: float, cfg: dict[str, Any]) -> tuple[str, str]:
    """(push | poll | wait | timeout | idle | skip, why)."""
    run = st.get("running")
    if run:
        age = now - float(run.get("at") or 0)
        if age > cfg["timeout_s"]:
            return "timeout", f"sync {run['n']} still running after {age / 60:.0f} min: stopped, retried next tick"
        return "wait", f"sync {run['n']} running ({age:.0f} s)"
    if h != st.get("hash"):
        return "push", "the board changed"
    waiting = [c for c in board["cards"] if not c.get("sent") and c.get("kind") != "hand"]  # CC63: nothing to poll for
    if not waiting:
        since = now - float(st.get("polled_at") or 0)
        answerable = any(n.get("answer") in ("here", "artifact") for n in board.get("needs") or [])  # CC71
        if (board.get("start") or answerable) and (board.get("conduct") or {}).get("on"):  # CC64: a Start press too
            if since >= cfg["poll_slow_s"]:
                return "poll", f"no card waits; Start on the page is read every {cfg['poll_slow_s'] // 60} min"
            left = (cfg["poll_slow_s"] - since) / 60
            return "skip", f"no card waits; next read of the page's Start in {left:.0f} min"
        return "idle", "no card waits for an answer and the board is unchanged"
    recent = max([_epoch(c.get("at")) for c in waiting] + [float(st.get("last_answer_at") or 0)])
    every = cfg["poll_fast_s"] if now - recent < cfg["fast_window_s"] else cfg["poll_slow_s"]
    since = now - float(st.get("polled_at") or 0)
    if since >= every:
        return "poll", f"{len(waiting)} card(s) wait; every {every // 60} min"
    return "skip", f"{len(waiting)} card(s) wait; next poll in {(every - since) / 60:.0f} min"


def instructions(url: str, payload: Path, board: Path, out: Path, prev_board_asset: str | None = None) -> str:
    """CC71b: the db write takes inline data only (no file_path) since 2026-12-01, so the board goes up as an asset by
    its path (its bytes never pass through the model) and ``state/board`` holds a small pointer to it."""
    drop = (f"Then, only if that set succeeded, delete_asset the previous board asset, id {prev_board_asset} "
            f"(no other asset). " if prev_board_asset else "")
    return (f"You sync the Artifact {url} and do nothing else. Never publish, edit or republish the page itself.\n"
            f"1) Read {payload}. Use its \"uploads\" list.\n"
            f"2) For each path in \"uploads\": upload it to that artifact with upload_asset (its path, its file "
            f"name). Note each returned id and url.\n"
            f"3) upload_asset {board} to that artifact (name board.json); note its opaque_id and url. Then db_get "
            f"state/board for its version; then db_write op set, path state/board, data {{\"asset_url\": <that url>, "
            f"\"asset_id\": <that id>, \"n\": {board.stem.rsplit('-', 1)[-1]}}}, ifVersion that version (none if the "
            f"get found no document). Never put the board itself in the data. {drop}"
            f"If the set failed, delete_asset the board asset you just uploaded.\n"
            f"4) db_list the collection answers, the collection starts (every doc, _queue too) and the "
            f"collection needs, "
            f"and db_get the document "
            f"control/pause.\n"
            f"5) Write {out} as JSON: {{\"answers\": {{<doc id>: <doc body>, ...}}, \"starts\": {{<doc id>: <doc body>, "
            f"...}}, \"needs\": {{<doc id>: <doc body>, ...}}, \"pause\": <control/pause body or null>, "
            f"\"assets\": {{<uploaded path>: {{\"id\": <id>, \"url\": <url>}}, ...}}, "
            f"\"board_set\": <true if the step 3 set succeeded, else false>, "
            f"\"board_asset\": {{\"id\": <the step 3 board asset id>, \"url\": <its url>}}}}.\n"
            f"Then end your turn. If a step fails, still write {out} with what you have and an \"error\" key.")


# CC71b: the claude-artifacts tools the sync calls by name (ArtifactData/Artifact kept for older clients)
ARTIFACT_TOOLS = ",".join(f"mcp__claude-artifacts__{t}" for t in ("upload_asset", "delete_asset", "db_get", "db_list",
                                                                  "db_write"))


def argv(cfg: dict[str, Any], claude_bin: str, n: int, text: str) -> list[str]:
    d = "/" + str(cfg["dir"]).rstrip("/")  # absolute-path rules start with //
    return [claude_bin, "--bg", "-n", f"{NAME}-{n}", "--model", cfg["model"], "--setting-sources", "",
            "--permission-mode", "dontAsk", "--allowedTools",
            f"ArtifactData,Artifact,{ARTIFACT_TOOLS},Read({d}/**),Edit({d}/**)",
            "--", text]


def launch(cfg: dict[str, Any], st: dict[str, Any], board: dict[str, Any], uploads: list[str], h: str, what: str,
           now: float, claude_bin: str, run: Callable[[list[str]], tuple[int, str]]) -> str | None:
    """Write the payload and start the sync session; None when it started, else the failure in words."""
    n = int(st.get("n") or 0) + 1
    Path(cfg["dir"]).mkdir(parents=True, exist_ok=True)
    pp = payload_path(cfg, n)
    pp.write_text(json.dumps({"board": board, "uploads": uploads}, indent=1, default=str) + "\n")
    bp = board_path(cfg, n)
    bp.write_text(json.dumps(board, default=str) + "\n")
    prev = (st.get("board_asset") or {}).get("id")
    rc, text = run(argv(cfg, claude_bin, n, instructions(cfg["page_url"], pp, bp, out_path(cfg, n), prev)))
    if rc != 0:
        return f"sync {n} did not start (exit {rc}): {text.strip()[:200]}"
    st.update(n=n, running={"n": n, "at": now, "name": f"{NAME}-{n}"}, hash=h, polled_at=now)
    if what == "push":
        st["pushed_at"] = now
    prune(cfg, n)
    return None


KEEP = 200


def prune(cfg: dict[str, Any], n: int) -> None:
    """Drop this folder's own payload/board/out files older than the newest ``KEEP`` syncs (never anything else)."""
    for f in Path(cfg["dir"]).iterdir():
        m = re.fullmatch(r"(?:payload|board|out)-(\d+)\.(?:json|done|bad)", f.name)
        if m and int(m.group(1)) <= n - KEEP:
            f.unlink(missing_ok=True)


def sweep(agents: list[dict[str, Any]], running: dict[str, Any] | None) -> list[str]:
    """Short ids (what ``claude stop`` accepts) of sync sessions to stop: every live ``cc-sync-*`` one that is not
    the running sync, and the running one too once it is past its turn (its out file was taken in, or it timed out:
    ``running`` is None)."""
    keep = (running or {}).get("name")
    return [str(a.get("id") or str(a["sessionId"]).split("-")[0]) for a in agents
            if str(a.get("name") or "").startswith(NAME + "-") and a.get("pid") and a.get("sessionId")
            and a.get("name") != keep and a.get("status") != "busy"]
