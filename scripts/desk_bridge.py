"""CC115 (2026-12-06): the server half of the desk bridge for the laptop. The laptop sits behind NAT, so it starts every
exchange: each laptop tick sends a snapshot through the gateway (``cc_remote.py snapshot``), the server tick merges it
into ``board.json`` with ``host: "laptop"``, and presses aimed at the laptop wait in the desk's outbox until the laptop
takes them (``cc_remote.py outbox-take``).

The snapshot the laptop sends (JSON on stdin, at most ``host.snapshot_max_bytes``, default 256 KiB)::

    {"sent_at": "<laptop ISO time>",
     "sessions": [<a board.json sessions row: sid, sid_full, origin, ref, title, group, why, stage, tty, process,
                   mem_mb, started, last_seen, last_tool, last_text, cwd, branch, last_commit>],
     "working":  [<a Working now row: origin, ref, title, stage, state, tty, since, sid, what, task>],
     "asks":     [<an asks.jsonl row: id, at, prompt, session_id, kind, text, file, cost_credits, answer, answer_kind,
                   answered_at, applied_at> + "plan_text": the plan file's text (≤ 8000 characters)],
     "conductor": {..., "parked": [refs the laptop parked], "adoptable": [refs it can adopt]},
     "usage": {...}, "results": [<the laptop's press results>]}

``store`` keeps it as ``<tracker>/hosts/laptop-snapshot.json`` with the server's ``received_at``: sessions whose id is
not a full session id or is a server session's are dropped, at most ``ASKS_MAX`` asks, every string redacted and cut.
It also rewrites ``hosts/laptop.json`` (CC111's heartbeat), so a snapshot alone keeps the laptop's sessions live.

An outbox item is one JSON file ``<desk dir>/outbox/laptop/<uuid>.json``: a desk press as the page wrote it, or an
inbox line ``{kind: "inbox", sid, inbox_kind, text, ref}``. ``outbox_take`` renames each to ``.sent`` before it
returns them, so a reply lost on the way is sent again with ``--resend``; the next plain take deletes them.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import prompt_sync as ps

HOST = "laptop"
ASKS_MAX = 20
PLAN_MAX = 8000
STR_MAX = 2000
LIST_MAX = 200
OFFLINE_S = 600
ROUTED = ("answer", "stop", "message", "start", "adopt")
# What the laptop may add to board.json (the page drops a file over 1 MiB; the server's own part is ~550 KB): at most
# these rows, the newest kept, each group within its bytes as board.json encodes them (``_size``)
CARDS_MAX, CARDS_BYTES = ASKS_MAX, 64 * 1024
SESSIONS_MAX, SESSIONS_BYTES = 40, 96 * 1024
WORKING_MAX, WORKING_BYTES = 20, 32 * 1024
LAPTOP_MAX = CARDS_BYTES + SESSIONS_BYTES + WORKING_BYTES
SESSION_CAPS = {"title": 120, "why": 160, "last_tool": 120, "last_text": 600, "last_commit": 160, "cwd": 300,
                "branch": 120}  # command_center.desk_session_rows' caps; last_text keeps its end
WORKING_CAPS = {"title": 120, "what": 160, "task": 120}
FIELD_CAP = 80  # any other text field of a laptop row
SID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HB_FIELDS = ("prompt", "cwd", "branch", "last_tool", "last_seen")  # cc_remote.SESSION_FIELDS
SESSION_STR = ("origin", "ref", "title", "why", "stage", "started", "last_seen", "last_tool", "last_text", "cwd",
               "branch", "last_commit")
WORKING_STR = ("origin", "ref", "title", "stage", "state", "since", "what")
GROUPS = ("working", "waits_for_you", "stalled", "idle", "parked")  # command_center.SESSION_GROUPS
ASK_FIELDS = ("id", "at", "prompt", "session_id", "kind", "text", "file", "cost_credits", "answer", "answer_kind",
              "answered_at", "applied_at")


def snapshot_path() -> Path:
    from session_tracker import tracker_dir

    return tracker_dir() / "hosts" / "laptop-snapshot.json"


def desk_dir() -> str | None:
    """The desk folder (``prompts.conduct.desk.dir``), where the outbox lives; None while the desk is off."""
    import prompt_desk as pdesk
    from session_tracker import load_config

    got = pdesk.config(((load_config().get("prompts") or {}).get("conduct")))
    return got["dir"] if got["enabled"] else None


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def _clean(x: Any, cap: int = STR_MAX) -> Any:
    """``x`` with every string redacted and cut to ``cap``, lists to ``LIST_MAX``; anything not JSON-plain as text."""
    if isinstance(x, str):
        return ps.redact(x)[:cap]
    if isinstance(x, bool) or x is None or isinstance(x, (int, float)):
        return x
    if isinstance(x, dict):
        return {str(k)[:60]: _clean(v, cap) for k, v in list(x.items())[:LIST_MAX]}
    if isinstance(x, list):
        return [_clean(v, cap) for v in x[:LIST_MAX]]
    return ps.redact(str(x))[:cap]


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(doc, indent=1) + "\n")
    os.replace(tmp, path)


def _sid(row: dict[str, Any]) -> str:
    return str(row.get("sid_full") or row.get("sid") or "")


def store(raw: bytes, now: float) -> dict[str, Any]:
    """Keep one snapshot (``raw``: the laptop's JSON) with the server's ``received_at``; also the heartbeat. The stored
    document. ValueError: not a JSON object."""
    from session_tracker import tracker_dir

    try:
        got = json.loads(raw or b"null")
    except ValueError:
        raise ValueError("not JSON") from None
    if not isinstance(got, dict):
        raise ValueError('want {"sessions": [...], "asks": [...], ...}')
    server_own = {p.stem for p in tracker_dir().glob("*.json")}  # a server session's id is never the laptop's
    lists = {k: [r for r in got.get(k) or [] if isinstance(r, dict)] if isinstance(got.get(k), list) else []
             for k in ("sessions", "working", "asks", "results")}
    sessions = [{**_clean(s), "sid_full": _sid(s), "sid": _sid(s)[:8]} for s in lists["sessions"]
                if SID.fullmatch(_sid(s)) and _sid(s) not in server_own]
    asks = [{**{k: _clean(a.get(k)) for k in ASK_FIELDS}, "plan_text": _clean(str(a.get("plan_text") or ""), PLAN_MAX)}
            for a in lists["asks"] if isinstance(a.get("id"), str) and a["id"]][:ASKS_MAX]
    cond = got.get("conductor") if isinstance(got.get("conductor"), dict) else {}
    snap = {"received_at": _iso(now), "sent_at": str(got.get("sent_at") or "")[:40], "sessions": sessions,
            "working": _clean(lists["working"]), "asks": asks,
            "conductor": {**_clean(cond), **{k: [str(r)[:80] for r in cond.get(k) or [] if isinstance(r, str)]
                                             [:LIST_MAX] if isinstance(cond.get(k), list) else []
                                             for k in ("parked", "adoptable")}},
            "usage": _clean(got.get("usage")) if isinstance(got.get("usage"), dict) else {},
            "results": _clean(lists["results"])}
    _write(snapshot_path(), snap)
    _write(tracker_dir() / "hosts" / "laptop.json", {
        "received_at": snap["received_at"], "sent_at": snap["sent_at"],
        "sessions": [{"sid": s["sid_full"], **{k: str(s.get(k) or (s.get("ref") if k == "prompt" else "") or "")[:300]
                                               for k in HB_FIELDS}} for s in sessions]})
    return snap


def load() -> dict[str, Any] | None:
    """The stored snapshot, or None (none yet, or unreadable)."""
    try:
        got = json.loads(snapshot_path().read_text())
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def offline_since(snap: dict[str, Any], now: float, after_s: float = OFFLINE_S) -> str | None:
    """The snapshot's ``received_at`` once it is ``after_s`` old (the laptop went quiet then), else None."""
    got = ps._epoch(snap.get("received_at"))
    return str(snap["received_at"]) if got and now - got >= after_s else None


def _rows(snap: dict[str, Any] | None, key: str) -> list[dict[str, Any]]:
    got = (snap or {}).get(key)
    return [r for r in got if isinstance(r, dict)] if isinstance(got, list) else []


def _size(x: Any) -> int:
    """The bytes ``x`` takes in board.json (``prompt_desk._atomic``: json, indent 1, non-ASCII escaped)."""
    return len(json.dumps(x, indent=1, default=str))


def _keep(rows: list[dict[str, Any]], when: str, n: int, budget: int) -> list[dict[str, Any]]:
    """The newest (by ``when``) of ``rows`` while at most ``n`` and ``budget`` bytes; in their own order."""
    kept, used = set(), 0
    for i in sorted(range(len(rows)), key=lambda i: str(rows[i].get(when) or ""), reverse=True)[:n]:
        size = _size(rows[i]) + 2
        if used + size > budget:
            break
        kept.add(i)
        used += size
    return [r for i, r in enumerate(rows) if i in kept]


def _text(row: dict[str, Any], key: str, caps: dict[str, int]) -> str:
    got = str(row.get(key) or "")
    cap = caps.get(key, FIELD_CAP)
    return got[max(0, len(got) - cap):] if key == "last_text" else got[:cap]


def session_rows(snap: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The laptop's sessions as ``board.json`` session rows (``command_center.desk_session_rows``' keys and caps), the
    newest ``SESSIONS_MAX`` within ``SESSIONS_BYTES``."""
    out = []
    for s in _rows(snap, "sessions"):
        sid = _sid(s)
        if not SID.fullmatch(sid):
            continue
        mem = s.get("mem_mb")
        out.append({**{k: _text(s, k, SESSION_CAPS) for k in SESSION_STR}, "sid": sid[:8], "sid_full": sid,
                    "group": s.get("group") if s.get("group") in GROUPS else "idle",
                    "tty": str(s["tty"]) if s.get("tty") else None, "process": bool(s.get("process")),
                    "mem_mb": mem if isinstance(mem, int) and not isinstance(mem, bool) else None, "host": HOST})
    return _keep(out, "last_seen", SESSIONS_MAX, SESSIONS_BYTES)


def working_rows(snap: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The laptop's Working now rows (``command_center.working_rows``' keys), the newest ``WORKING_MAX`` within
    ``WORKING_BYTES``."""
    return _keep([{**{k: _text(w, k, WORKING_CAPS) for k in WORKING_STR}, "sid": str(w.get("sid") or "")[:8],
                   "tty": str(w["tty"])[:FIELD_CAP] if w.get("tty") else None,
                   **({"task": _text(w, "task", WORKING_CAPS)} if w.get("task") else {}), "host": HOST}
                  for w in _rows(snap, "working")], "since", WORKING_MAX, WORKING_BYTES)


def cards(snap: dict[str, Any] | None, server_ask_ids: set[str]) -> list[dict[str, Any]]:
    """The laptop's open asks as ask cards (``prompt_sync.cards``' shape), the plan text from the snapshot; an id the
    server has too stays the server's. Each text at most ``PLAN_MAX`` characters; the newest ``CARDS_MAX`` within
    ``CARDS_BYTES``."""
    out = []
    for a in _rows(snap, "asks"):
        aid = str(a.get("id") or "")
        if not aid or aid in server_ask_ids or a.get("applied_at"):
            continue
        body = "\n\n".join(x for x in (str(a.get("text") or ""), str(a.get("plan_text") or "")) if x)
        cost = a.get("cost_credits")
        out.append({"id": aid[:FIELD_CAP], "ref": str(a.get("prompt") or "")[:FIELD_CAP], "title": "",
                    "kind": str(a.get("kind") or "")[:20], "at": str(a.get("at") or "")[:40],
                    "cost": cost if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
                    "text": body[:PLAN_MAX], "truncated": len(body) > PLAN_MAX,
                    "file": None, "blocks_window": None, "images": [],
                    "sent": str(a["answer_kind"])[:20] if a.get("answer_kind") else None,
                    "blocks": 0, "held_refs": [], "host": HOST})
    return _keep(out, "at", CARDS_MAX, CARDS_BYTES)


def results(rows: list[dict[str, Any]], snap: dict[str, Any] | None) -> list[dict[str, Any]]:
    """``results.json``'s rows with the laptop's word on each press routed to it: a ``routed`` row whose id the snapshot's
    ``results`` carry shows the laptop's ``ok``, ``text`` and ``applied_at``. Any other row stays as it is."""
    got = {str(r.get("id")): r for r in _rows(snap, "results") if r.get("id")}
    out = []
    for r in rows:
        lap = got.get(str(r.get("id"))) if r.get("routed") else None
        out.append(r if lap is None else {
            **r, "ok": lap.get("ok") is True, "text": ps.redact(str(lap.get("text") or ""))[:300],
            **({"applied_at": str(lap["applied_at"])[:40]} if lap.get("applied_at") else {})})
    return out


def owner(press: Any, snap: dict[str, Any] | None) -> str | None:
    """``"laptop"`` when the press is aimed at the laptop: an ``answer`` to one of its asks, a ``stop``/``message`` to one
    of its sessions, a ``start``/``adopt`` of a ref its conductor parked or can adopt; else None (the server's)."""
    if not snap or not isinstance(press, dict) or press.get("kind") not in ROUTED:
        return None
    kind = press["kind"]
    key = press.get("ask_id" if kind == "answer" else "sid" if kind in ("stop", "message") else "ref")
    if not (isinstance(key, str) and key):
        return None
    if kind == "answer":
        hit = key in {a.get("id") for a in _rows(snap, "asks")}
    elif kind in ("stop", "message"):
        hit = key in {_sid(s) for s in _rows(snap, "sessions")}
    else:
        cond = snap.get("conductor") if isinstance(snap.get("conductor"), dict) else {}
        refs = cond.get("parked" if kind == "start" else "adoptable")
        hit = isinstance(refs, list) and key in refs
    return HOST if hit else None


def laptop_sids(snap: dict[str, Any] | None = None) -> set[str]:
    """The laptop's session ids: the snapshot's and the newest heartbeat's (``notify`` routes their inbox lines)."""
    import prompt_center as pc

    snap = load() if snap is None else snap
    hb = pc.laptop_heartbeat() or {}
    return ({_sid(s) for s in _rows(snap, "sessions")} | {str(s.get("sid")) for s in _rows(hb, "sessions")}) - {""}


def _outbox(directory: str | Path) -> Path:
    return Path(directory) / "outbox" / HOST


def outbox_put(directory: str | Path, item: dict[str, Any]) -> Path:
    """One item for the laptop: ``<desk dir>/outbox/laptop/<uuid>.json`` (mode 0600, tmp + replace)."""
    path = _outbox(directory) / f"{uuid.uuid4().hex}.json"
    _write(path, item)
    return path


def outbox_take(directory: str | Path, resend: bool = False) -> list[dict[str, Any]]:
    """The laptop's items, oldest first. A plain take deletes the last take's ``.sent`` files and renames each waiting
    ``.json`` to ``.sent``; ``resend`` returns the current ``.sent`` ones again and changes nothing."""
    d = _outbox(directory)
    if not d.is_dir():
        return []
    if not resend:
        for p in d.glob("*.sent"):
            with contextlib.suppress(OSError):
                p.unlink()
        for p in d.glob("*.json"):
            with contextlib.suppress(OSError):
                os.replace(p, p.with_suffix(".sent"))
    out = []
    for p in sorted(d.glob("*.sent"), key=lambda q: (q.stat().st_mtime_ns, q.name)):
        with contextlib.suppress(OSError, ValueError):
            out.append(json.loads(p.read_text()))
    return out
