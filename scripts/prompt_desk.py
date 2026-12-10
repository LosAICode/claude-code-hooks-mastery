"""The desk's files (CC72): the board out and the owner's presses in, for the ``/master-admin/cc`` page.

The page (a NeuroGenServer master-admin route, CC73-CC75) and the conductor tick exchange files only, in one folder
(``prompts.conduct.desk.dir``, default ``/opt/neurogenserver/var/cc-desk``):

- ``board.json``: written by every tick that got its inputs, sync on or off (``write_board``: a temp file in the same
  folder, then ``os.replace``; mode 0600). Every string in it passes ``prompt_sync.redact``.
- ``inbox/<id>.json``: one file per press, ``{v: 1, id, kind, ref | ask_id | sid, answer_kind, text, at, by}``, at most
  16 KB. A name ending ``.tmp`` is a write in progress and is not read. ``take_in`` applies each file, oldest ``at``
  first, through the functions ``prompt_sync.ingest`` uses (``apply_answers``, ``apply_pause``,
  ``apply_queue_op``), then renames it ``.done``: taken in exactly once. A malformed file becomes ``.bad`` and is never
  applied. A file whose apply raised stays, and its result row names why (the next tick tries it again).
- ``results.json``: the last ``RESULTS_CAP`` presses, ``{id, kind, at, applied_at, ok, text}``; the board carries them.
  CC115: a press ``take_in``'s ``route`` gives to the laptop is not applied here: it goes to ``outbox/laptop/``
  (``desk_bridge.outbox_put``) and its row adds ``routed: "laptop"``.

Kinds: ``answer`` (``ask_id``, ``answer_kind`` approve|change|hold, ``text``), ``start`` / ``cancel`` / ``remove``
(``ref``), ``queue`` (``text`` close|open), ``pause`` / ``resume`` (``prompts.conduct.enabled``), ``auto_start`` and
``auto_approve`` (``text`` on|off), ``stop`` (``sid``) and ``message`` (``sid``, ``text``; CC89), ``sid`` a full session
id; CC78: ``accept`` / ``drop`` (``ref``) and ``merge`` (``ref``, ``into``); CC75: ``decision`` (``ref`` and one of
``text`` or ``answers`` ``{"<part n>": words}``: CC71's ``write_needs_answer``), ``adopt`` (``ref``: CC70's
``adopt_queue``) and ``deploy_request`` (``text`` optional: one owner note, ``prompt_requests.desk_ask``); CC142:
``setting`` (``key`` one of ``SETTING_KEYS``, ``value`` true|false). These four refuse any field outside their own. No kind restarts a unit or spends credits. The only command a kind runs itself is ``stop``'s: one ``claude stop <short
id>``, for a background session this tick listed.
Inbox presses never read or move the Artifact's ``start_applied_at`` mark: they are ordered by their own ``at``.
CC140: ``command_center.py conduct --presses-only`` (the fast lane, ``cc-desk-presses.path``) calls ``take_in`` too, under
the tick's lock and with the tick's callbacks, within seconds of a press; the 2-minute tick stays the fallback.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import prompt_sync as ps

DEFAULT_DIR = "/opt/neurogenserver/var/cc-desk"
MAX_BYTES = 16 * 1024
RESULTS_CAP = 50
KEEP_DAYS = 14
KEEP_CAP = 500
TEXT_CAP = 4000
FILE_MAX = 700_000  # CC87: board.json's size, in bytes
ROWS_KEPT = 200
KINDS = ("answer", "start", "cancel", "remove", "queue", "pause", "resume", "auto_start", "auto_approve", "stop",
         "message", "accept", "drop", "merge",  # CC78: these three answer a prompt a session filed
         "decision", "adopt", "deploy_request",  # CC75
         "setting")  # CC142
BASE_FIELDS = frozenset(("v", "id", "kind", "at", "by"))
NEW_FIELDS = {"decision": frozenset(("ref", "text", "answers")), "adopt": frozenset(("ref",)),
              "deploy_request": frozenset(("text",)),  # CC75: any other field makes the file .bad
              "setting": frozenset(("key", "value"))}  # CC142: likewise
# CC142: the conductor switches a ``setting`` press may write (``prompts.conduct.<key>``), each true or false
SETTING_KEYS = ("auto_start", "auto_approve_plans", "enabled", "auto_approve_holds.migration",
                "auto_approve_holds.restart_deploy", "auto_approve_holds.paid")
PART = re.compile(r"^[1-9][0-9]{0,2}$")
SID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def config(conduct: dict[str, Any] | None) -> dict[str, Any]:
    """``prompts.conduct.desk``: ``{"enabled": bool, "dir": str}``; unset = off."""
    got = (conduct or {}).get("desk")
    got = got if isinstance(got, dict) else {}
    return {"enabled": bool(got.get("enabled")), "dir": os.path.expanduser(str(got.get("dir") or DEFAULT_DIR))}


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def redacted(doc: Any) -> Any:
    """``doc`` with every string value passed through ``prompt_sync.redact``."""
    if isinstance(doc, str):
        return ps.redact(doc)
    if isinstance(doc, dict):
        return {k: redacted(v) for k, v in doc.items()}
    if isinstance(doc, (list, tuple)):
        return [redacted(v) for v in doc]
    return doc


def _atomic(path: Path, doc: Any) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")  # mkstemp: mode 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc, indent=1, default=str) + "\n")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_board(directory: str | Path, doc: dict[str, Any]) -> Path:
    """Write ``board.json`` atomically, every string redacted; creates the folder and ``inbox/``."""
    d = Path(directory)
    (d / "inbox").mkdir(mode=0o700, parents=True, exist_ok=True)
    path = d / "board.json"
    _atomic(path, redacted(doc))
    return path


def load_results(directory: str | Path) -> list[dict[str, Any]]:
    try:
        got = json.loads((Path(directory) / "results.json").read_text())
    except (OSError, ValueError):
        return []
    return [r for r in got if isinstance(r, dict)] if isinstance(got, list) else []


def _row(fid: str, kind: Any, at: Any, now: float, ok: bool, text: str) -> dict[str, Any]:
    return {"id": ps.redact(str(fid))[:80], "kind": ps.redact(str(kind or "?"))[:20], "at": ps.redact(str(at or ""))[:40],
            "applied_at": _iso(now), "ok": ok, "text": ps.redact(text)[:300]}


def check(got: Any, stem: str, known_ref: Callable[[str], bool]) -> str | None:
    """Why the press ``got`` (from ``<stem>.json``) is malformed, or None."""
    if not isinstance(got, dict):
        return "not an object"
    if got.get("v") != 1:
        return "v must be 1"
    if not (isinstance(got.get("id"), str) and ID.match(got["id"]) and got["id"] == stem):
        return "id must match the file name"
    kind = got.get("kind")
    if kind not in KINDS:
        return "unknown kind"
    if not (isinstance(got.get("at"), str) and ps._epoch(got["at"]) > 0):
        return "at must be an ISO time"
    for k in ("text", "by"):
        if got.get(k) is not None and not isinstance(got[k], str):
            return f"{k} must be text"
    if len(str(got.get("text") or "")) > TEXT_CAP:
        return "text too long"
    if kind in NEW_FIELDS:
        extra = sorted(set(got) - BASE_FIELDS - NEW_FIELDS[kind])
        if extra:
            return f"unknown field {extra[0][:40]}"
        return _check_new(kind, got, known_ref)
    if kind == "answer":
        if not (isinstance(got.get("ask_id"), str) and got["ask_id"]):
            return "missing ask_id"
        if got.get("answer_kind") not in ps.ANSWER_KINDS:
            return "answer_kind must be approve, change or hold"
    elif kind in ("start", "cancel", "remove", "accept", "drop", "merge"):
        for k in ("ref", "into") if kind == "merge" else ("ref",):
            if not (isinstance(got.get(k), str) and got[k]):
                return f"missing {k}"
            if not known_ref(got[k]):
                return f"{k} names no prompt"
    elif kind == "queue" and got.get("text") not in ("close", "open"):
        return "queue text must be close or open"
    elif kind in ("auto_approve", "auto_start") and got.get("text") not in ("on", "off"):
        return f"{kind} text must be on or off"
    elif kind in ("stop", "message"):
        if not (isinstance(got.get("sid"), str) and SID.fullmatch(got["sid"])):
            return "sid must be a full session id"
        if kind == "message" and not str(got.get("text") or "").strip():
            return "missing text"
    return None


def _check_new(kind: str, got: dict[str, Any], known_ref: Callable[[str], bool]) -> str | None:
    """CC75: ``decision`` (``ref``, one of ``text`` or ``answers`` {part number: words}), ``adopt`` (``ref``),
    ``deploy_request`` (``text`` optional); CC142: ``setting`` (``key`` in ``SETTING_KEYS``, ``value`` true|false)."""
    if kind == "deploy_request":
        return None
    if kind == "setting":
        if got.get("key") not in SETTING_KEYS:
            return "setting key is not allowed"
        return None if isinstance(got.get("value"), bool) else "setting value must be true or false"
    if not (isinstance(got.get("ref"), str) and got["ref"]):
        return "missing ref"
    if not known_ref(got["ref"]):
        return "ref names no prompt"
    if kind == "adopt":
        return None
    text, answers = got.get("text"), got.get("answers")
    if (text is None) == (answers is None):
        return "a decision carries text or answers, one of them"
    if text is not None:
        return None if text.strip() else "missing text"
    if not (isinstance(answers, dict) and answers):
        return "answers must be {part number: words}"
    for n, w in answers.items():
        if not PART.match(str(n)):
            return "an answer names a part by its number"
        if not (isinstance(w, str) and w.strip()):
            return f"answer {n} is empty"
        if len(w) > TEXT_CAP:
            return f"answer {n} too long"
    return None


def _park(path: Path, suffix: str, now: float) -> None:
    """Rename ``<id>.json`` to ``<id><suffix>`` (a unique name if one is there already); stamped now for the prune."""
    dest = path.with_suffix(suffix)
    if dest.exists():
        dest = path.with_name(f"{path.stem}.{int(now)}{suffix}")
    os.replace(path, dest)
    with contextlib.suppress(OSError):
        os.utime(dest, (now, now))


def apply(got: dict[str, Any], open_ids: set[str], answer: Callable[[str, str, str], Any],
          pause_off: Callable[[], Any], queue_op: Callable[[str, str], str],
          auto_approve: Callable[[bool], Any] | None = None, resume_on: Callable[[], Any] | None = None,
          auto_start: Callable[[bool], Any] | None = None, stop: Callable[[str], tuple[bool, str]] | None = None,
          message: Callable[[str, str], tuple[bool, str]] | None = None,
          filed: Callable[[str, str, str | None], tuple[bool, str]] | None = None,
          decision: Callable[[str, str | dict[str, str]], tuple[bool, str]] | None = None,
          adopt: Callable[[str], tuple[bool, str]] | None = None,
          deploy_request: Callable[[str], tuple[bool, str]] | None = None,
          setting: Callable[[str, bool], tuple[bool, str]] | None = None) -> tuple[bool, str]:
    """One valid press through ``prompt_sync``'s shared functions; ``(ok, text)``. Anything else raised propagates.
    CC77: ``auto_approve`` is the same setter ``cc conduct auto-approve on|off`` calls;
    CC84: ``resume_on`` is ``cc conduct on``'s and ``auto_start`` ``cc conduct auto-start on|off``'s;
    CC89: ``stop`` and ``message`` are ``command_center.desk_stop`` and ``desk_message``;
    CC78: ``filed(kind, ref, into)`` calls what ``cc accept|drop|merge`` call;
    CC75: ``decision(ref, text | {part: words})`` is CC71's ``write_needs_answer``, ``adopt(ref)`` CC70's
    ``adopt_queue`` and ``deploy_request(text)`` writes the owner's note (``prompt_requests.desk_ask``);
    CC142: ``setting(key, value)`` is ``command_center.set_conduct_setting``, for a key in ``SETTING_KEYS`` only."""
    kind = got["kind"]
    if kind == "setting":
        if got.get("key") not in SETTING_KEYS or not isinstance(got.get("value"), bool):  # the check's, again
            return False, "setting: key is not allowed"
        return setting(got["key"], got["value"]) if setting else (False, "setting: not available here")
    if kind == "decision":
        words = got["answers"] if got.get("answers") is not None else got["text"]
        return decision(got["ref"], words) if decision else (False, "decision: not available here")
    if kind == "adopt":
        return adopt(got["ref"]) if adopt else (False, "adopt: not available here")
    if kind == "deploy_request":
        return deploy_request(got.get("text") or "") if deploy_request else (False, "deploy request: not available here")
    if kind in ("accept", "drop", "merge"):
        return filed(kind, got["ref"], got.get("into")) if filed else (False, f"{kind}: not available here")
    if kind == "stop":
        return stop(got["sid"]) if stop else (False, "stop: not available here")
    if kind == "message":
        return message(got["sid"], got["text"]) if message else (False, "message: not available here")
    if kind == "auto_approve":
        if auto_approve is None:
            return False, "auto-approve: not available here"
        auto_approve(got["text"] == "on")
        return True, f"auto-approve plans: {got['text'].upper()}"
    if kind == "auto_start":
        if auto_start is None:
            return False, "auto start: not available here"
        auto_start(got["text"] == "on")
        return True, f"auto start: {got['text'].upper()}"
    if kind == "resume":
        if resume_on is None:
            return False, "resume: not available here"
        resume_on()
        return True, "resume: conduct ON"
    if kind == "answer":
        rows: list[Any] = []

        def keep(i: str, t: str, k: str) -> Any:
            rows.append(answer(i, t, k))
            return rows[-1]

        ((aid, akind, applied),) = ps.apply_answers({got["ask_id"]: {"kind": got["answer_kind"], "text": got.get("text")}},
                                                    open_ids, keep)
        if not applied:
            return False, f"answer {aid}: no longer open"
        row = rows[0] if rows and isinstance(rows[0], dict) else {}
        if row.get("answer_kind") not in (None, akind):  # CC123: a Retry on a finished prompt closed the card instead
            return True, f"answer {aid}: closed: {row.get('answer')}"
        return True, f"answer {aid}: {akind}"
    if kind == "pause":
        return True, f"pause: {ps.apply_pause(pause_off)}"
    op, ref = (got["text"], ps.QUEUE_DOC) if kind == "queue" else (kind, got["ref"])
    ok, line = ps.apply_queue_op(op, ref, queue_op)
    return ok, f"{op}: {line}"


def take_in(directory: str | Path, now: float, open_ids: set[str], answer: Callable[[str, str, str], Any],
            pause_off: Callable[[], Any], queue_op: Callable[[str, str], str],
            known_ref: Callable[[str], bool], auto_approve: Callable[[bool], Any] | None = None,
            resume_on: Callable[[], Any] | None = None, auto_start: Callable[[bool], Any] | None = None,
            stop: Callable[[str], tuple[bool, str]] | None = None,
            message: Callable[[str, str], tuple[bool, str]] | None = None,
            filed: Callable[[str, str, str | None], tuple[bool, str]] | None = None,
            decision: Callable[[str, str | dict[str, str]], tuple[bool, str]] | None = None,
            adopt: Callable[[str], tuple[bool, str]] | None = None,
            deploy_request: Callable[[str], tuple[bool, str]] | None = None,
            route: Callable[[dict[str, Any]], str | None] | None = None,
            setting: Callable[[str, bool], tuple[bool, str]] | None = None) -> dict[str, int]:
    """Apply every press in ``inbox/``, oldest ``at`` first; results go to ``results.json``. The counts:
    ``{"taken", "bad", "failed", "left"}`` (``left`` = still in the inbox after this tick). CC115: ``route(press)``
    names the host an ``answer``, ``stop``, ``message``, ``start`` or ``adopt`` press is for (None: this server's);
    such a press goes to that host's outbox, unapplied (a routed ``start``/``adopt`` ref need not be a server prompt)."""
    import desk_bridge

    d = Path(directory)
    inbox = d / "inbox"
    rows = load_results(d)
    counts = {"taken": 0, "bad": 0, "failed": 0, "left": 0}
    good: list[tuple[float, str, Path, dict[str, Any]]] = []
    for path in sorted(inbox.glob("*.json")) if inbox.is_dir() else []:
        try:
            st = path.lstat()
        except OSError:
            continue
        why = None
        if not path.is_file() or path.is_symlink():
            why = "not a regular file"
        elif st.st_size > MAX_BYTES:
            why = f"over {MAX_BYTES // 1024} KB"
        got: Any = None
        if why is None:
            try:
                got = json.loads(path.read_text())
            except (OSError, ValueError, UnicodeDecodeError):
                why = "not JSON"
        host = route(got) if route and why is None and isinstance(got, dict) and got.get("kind") in \
            desk_bridge.ROUTED else None
        why = why or check(got, path.stem, (lambda _: True) if host and got["kind"] in ("start", "adopt") else known_ref)
        if why is None and (inbox / f"{path.stem}.done").exists():
            why = "id already taken in"
        if why:
            _park(path, ".bad", now)
            rows.append(_row(path.stem, got.get("kind") if isinstance(got, dict) else None,
                             got.get("at") if isinstance(got, dict) else None, now, False, f"malformed: {why}"))
            counts["bad"] += 1
            continue
        good.append((ps._epoch(got["at"]), got["id"], path, got, host))
    for _, fid, path, got, host in sorted(good, key=lambda g: (g[0], g[1])):
        if host:  # CC115: the laptop applies it; nothing here runs
            desk_bridge.outbox_put(d, got)
            _park(path, ".done", now)
            rows = [r for r in rows if r.get("id") != fid]
            rows.append({**_row(fid, got["kind"], got["at"], now, True, f"routed to the {host}"), "routed": host})
            counts["taken"] += 1
            continue
        try:
            ok, text = apply(got, open_ids, answer, pause_off, queue_op, auto_approve, resume_on, auto_start,
                             stop, message, filed, decision, adopt, deploy_request, setting)
        except Exception as e:  # noqa: BLE001 - the file stays; the next tick tries again
            rows = [r for r in rows if r.get("id") != fid]  # one row per waiting press, not one per tick
            rows.append(_row(fid, got["kind"], got["at"], now, False, f"not applied, kept: {type(e).__name__}: {e}"))
            counts["failed"] += 1
            continue
        if got["kind"] == "answer" and ok:
            open_ids.discard(got["ask_id"])  # a second press on the same ask is "no longer open"
        _park(path, ".done", now)
        rows = [r for r in rows if r.get("id") != fid]
        rows.append(_row(fid, got["kind"], got["at"], now, ok, text))
        counts["taken"] += 1
    counts["left"] = len(list(inbox.glob("*.json"))) if inbox.is_dir() else 0
    if counts["taken"] or counts["bad"] or counts["failed"]:
        _atomic(d / "results.json", rows[-RESULTS_CAP:])
    prune(inbox, now)
    return counts


def prune(inbox: Path, now: float) -> int:
    """Remove ``.done`` / ``.bad`` files older than ``KEEP_DAYS``, and all but the newest ``KEEP_CAP``; how many."""
    if not inbox.is_dir():
        return 0
    old = now - KEEP_DAYS * 86400
    files = []
    for p in list(inbox.glob("*.done")) + list(inbox.glob("*.bad")):
        with contextlib.suppress(OSError):
            files.append((p.lstat().st_mtime, p))
    files.sort(key=lambda f: f[0], reverse=True)
    gone = 0
    for i, (mtime, p) in enumerate(files):
        if mtime < old or i >= KEEP_CAP:
            with contextlib.suppress(OSError):
                p.unlink()
                gone += 1
    return gone


def conductor(board: dict[str, Any], auto_start: bool, stops: list[str],
              settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """CC84: the page's top line, from ``board["conduct"]``, the ``auto_start`` key and the tick's stops. The stops keep
    their numbers here: this file is never hashed, while ``board["stops"]`` is (a billed sync). CC142: ``settings``
    (``settings_block``) adds its ``settings``, ``readonly`` and ``holds_24h``; ``readonly``'s ``cap`` and ``cap_mode``
    are this block's (the cap in use: auto mode moves it), the config's only when the board lacks them."""
    k = board["conduct"]
    if settings:
        settings = {**settings, "readonly": {**settings["readonly"],
                                             **({"cap": k["cap"]} if k.get("cap") is not None else {}),
                                             **({"cap_mode": k["mode"]} if k.get("mode") else {})}}
    return {"enabled": k["on"], "auto_start": auto_start, "cap_mode": k["mode"], "stops": list(stops),
            **{x: k[x] for x in ("auto_approve_plans", "cap", "working", "cap_max", "mem_gb")},
            **({"builder_host": k["builder_host"]} if "builder_host" in k else {}),  # CC115: shown when not server
            **({x: settings[x] for x in ("settings", "readonly", "holds_24h")} if settings else {})}


def settings_block(cfg: dict[str, Any], holds_24h: dict[str, int]) -> dict[str, Any]:
    """CC142: the Settings tab's part of the conductor block, from ``prompt_conduct.config`` and ``holds_24h``: the
    switches a ``setting`` press writes, what the page shows read-only, and each hold's count over 24 hours."""
    import prompt_conduct as pcd

    holds = cfg.get("auto_approve_holds") or {}
    return {"settings": {"enabled": bool(cfg.get("enabled")), "auto_start": bool(cfg.get("auto_start")),
                         "auto_approve_plans": bool(cfg.get("auto_approve_plans")),
                         "auto_approve_holds": {h: bool(holds.get(h, True)) for h in pcd.HOLDS}},
            "readonly": {**{x: str(cfg.get(x) or "") for x in ("plan_model", "build_model", "build_effort",
                                                                 "cap_mode")}, "cap": int(cfg.get("cap") or 0)},
            "holds_24h": {h: int(holds_24h.get(h, 0)) for h in pcd.HOLDS}}


def doc(now: float, board: dict[str, Any] | None, extras: dict[str, Any], results: list[dict[str, Any]],
        conductor: dict[str, Any] | None = None, sessions: dict[str, Any] | None = None,
        needs_all: list[dict[str, Any]] | None = None, done_recent: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The ``board.json`` document. CC87: ``sessions`` is beside ``board``, not in it: it moves every turn, and
    ``board`` is hashed for the billed sync. CC99: so are ``needs_all`` and ``done_recent``. CC126: so are
    ``rank_needs``' blocks (only with ``needs_all``: without it the page draws its old list)."""
    ranked = rank_needs(board or {}, needs_all) if needs_all is not None else {"needs_all": None}
    return fit_questions(fit_sessions({
        "v": 1, "written_at": _iso(now), "conductor": conductor, "sessions": sessions, "board": board,
        **ranked, "done_recent": done_recent,
        **{k: extras.get(k) for k in ("modules", "proofs_owed", "last_deploy", "deploy_ready", "deploy_asked")},
        "results": results[-RESULTS_CAP:]}))


NOW_CAP = 7  # CC126: the most the Now tab shows before its groups
GROUP_OF = {"decision": "decision", "escalated": "decision", "ready": "decision", "waiting": "waiting",
            "blocked": "blocked", "held": "blocked", "filed": "filed"}  # any other needs kind: the owner's hands
GROUPS = ("decision", "hands", "waiting", "stalled", "blocked")
WINDOW = 1000  # holding the next deploy window outranks any count of prompts


def _card_group(c: dict[str, Any]) -> str:
    if c.get("kind") == "hand":
        return "waiting"  # a session waiting in a terminal
    if c.get("kind") == "question" and str(c.get("text") or "").startswith("stalled:"):
        return "stalled"  # the conductor's own card (prompt_conduct.CONDUCTOR_TEXT), not a decision
    return "decision"  # plan, cost, question, review


def _unblocks(it: dict[str, Any]) -> tuple[int, str]:
    """``(rank, unblocks)``: the prompts it frees (``blocks``, or ``held_refs`` when longer), +``WINDOW`` when it
    holds the next deploy window; ``unblocks`` names the first three."""
    held = [str(r) if str(r).rsplit("/", 1)[-1].isdigit() else str(r).rsplit("/", 1)[-1]
            for r in it.get("held_refs") or []]  # INT4, but comms/14
    n = max(int(it.get("blocks") or 0), len(held))
    window = it.get("blocks_window") or ("holds the next deploy" if it.get("kind") == "deploy" else "")
    words = ""
    if n:
        verb = "ships" if it.get("kind") == "restart plan" else "unblocks"
        words = f"{verb} {n}: " + ", ".join(held[:3]) + (" …" if n > 3 else "")
    return n + (WINDOW if window else 0), "; ".join(w for w in (window, words) if w)


def rank_needs(board: dict[str, Any], needs_all: list[dict[str, Any]]) -> dict[str, Any]:
    """CC126 (owner 12-08: "focus on the blockers"): every ``needs_all`` row gains ``rank``, ``group`` and
    ``unblocks``; ``needs_cards`` gives the same for each open ask card (by id); ``needs_now`` lists the ``NOW_CAP``
    highest ranks (``{src: need|card, id, group, rank, unblocks}``; oldest first on a tie, a ``dup`` or ``filed`` row
    never, a stalled card only when nothing else waits); ``needs_counts`` counts each of ``GROUPS``."""
    rows = []
    for r in needs_all:
        rank, words = _unblocks(r)
        rows.append({**r, "rank": rank, "group": GROUP_OF.get(str(r.get("kind")), "hands"), "unblocks": words})
    cards = {}
    for c in board.get("cards") or []:
        if not c.get("sent") and c.get("id"):
            rank, words = _unblocks(c)
            cards[str(c["id"])] = {"group": _card_group(c), "rank": rank, "unblocks": words, "at": c.get("at") or ""}
    pool = [{"src": "need", "id": str(r.get("id") or ""), "group": r["group"], "rank": r["rank"],
             "unblocks": r["unblocks"], "at": r.get("at") or ""} for r in rows if not r.get("dup") and r["group"] != "filed"]
    pool += [{"src": "card", "id": k, **v} for k, v in cards.items()]
    pool.sort(key=lambda p: (-p["rank"], p["at"] == "", p["at"]))
    counts = dict.fromkeys(GROUPS, 0)
    for p in pool:
        counts[p["group"]] += 1
    top = [p for p in pool if p["group"] != "stalled"] or pool
    return {"needs_all": rows, "needs_now": [{k: v for k, v in p.items() if k != "at"} for p in top[:NOW_CAP]],
            "needs_counts": counts, "needs_cards": {k: {x: v[x] for x in ("group", "rank", "unblocks")}
                                                    for k, v in cards.items()}}


def fit_questions(doc: dict[str, Any]) -> dict[str, Any]:
    """CC99: still over ``FILE_MAX`` after ``fit_sessions``: leave out the oldest ``done_recent`` rows
    (``done_recent_cut`` says how many), then shorten each ``needs_all`` text (``cut``: the characters it lost)."""
    done, rows = doc.get("done_recent") or [], doc.get("needs_all") or []
    keep = len(done)
    while keep and _size(doc) >= FILE_MAX:
        keep //= 2
        doc = {**doc, "done_recent": done[:keep], "done_recent_cut": len(done) - keep}
    cap = 8000
    while rows and cap >= 250 and _size(doc) >= FILE_MAX:
        cap //= 2
        doc = {**doc, "needs_all": [
            {**r, "text": r["text"][:cap], "cut": len(r["text"]) - cap,
             "parts": [{**p, "text": p["text"][:cap]} for p in r["parts"]]} if len(r["text"]) > cap else r for r in rows]}
    return doc


def _size(doc: Any) -> int:
    """The bytes ``_atomic`` writes for ``doc``, redacted (json escapes non-ASCII, so characters are bytes)."""
    return len(json.dumps(redacted(doc), indent=1, default=str)) + 1


def fit_sessions(doc: dict[str, Any]) -> dict[str, Any]:
    """CC87: keep the file under ``FILE_MAX`` (the page refuses one over 1 MB): shorten every ``last_text`` (its end
    stays: the question is there), then ``why`` and ``title``; only then, past ``ROWS_KEPT`` rows, leave out the last
    rows and say how many (``rows_cut``; ``counts`` stay true)."""
    s = doc.get("sessions")
    if not s or _size(doc) < FILE_MAX:
        return doc
    for field, cap in (("last_text", 300), ("last_text", 150), ("last_text", 0), ("why", 60), ("title", 60)):
        rows = [{**r, field: r[field][max(0, len(r[field]) - cap):] if field == "last_text" else r[field][:cap]}
                for r in s["rows"]]
        doc = {**doc, "sessions": {**s, "rows": rows}}
        s = doc["sessions"]
        if _size(doc) < FILE_MAX:
            return doc
    if len(s["rows"]) > ROWS_KEPT:
        doc = {**doc, "sessions": {**s, "rows": s["rows"][:ROWS_KEPT], "rows_cut": len(s["rows"]) - ROWS_KEPT}}
    return doc
