"""The approval page sync (CC61): carries the asks to the owner's page and the owner's answers back.

The page (``docs/pages/cc-approvals.html``, a private claude.ai Artifact with a ``db``) cannot reach this server, and
``claude -p`` is never offered the Artifact tools (CC58). So each sync is one short ``claude --bg`` session on a
small model, with hooks off (``--setting-sources ""``) and ``dontAsk`` so that it can use nothing but
``ArtifactData``, ``Artifact`` (screenshot uploads) and Read/Edit inside the sync folder. Bash and every other tool
are refused. The folder must sit outside ``~/.claude``: Claude Code refuses writes there even with an allow rule.

The tick (``command_center.py conduct``) runs it in three steps:

1. ``ingest``: a finished sync left ``out-<n>.json``, which holds the page's ``answers/*``, ``control/pause`` and
   the uploaded assets. Each answer to an ask that is still open becomes ``prompt_asks.answer`` (so the conductor
   resumes the session in the same tick). A pause newer than the last one applied turns the conductor off. The file
   is renamed ``.done``, so each one is taken in exactly once.
2. (the conductor decides and acts)
3. ``payload`` + ``due``: the board (strip + cards) is rebuilt. The sync pushes when the board changed. While a card
   waits it polls every ``poll_fast_s`` (300) for ``fast_window_s`` (2 h) after the newest card or answer, then
   every ``poll_slow_s`` (1800). It does nothing when idle, and never starts while the last sync still runs (past
   ``timeout_s`` that one is stopped and the next tick starts again).

Pure parts (``redact``, ``cards``, ``board_hash``, ``due``, ``argv``) take plain data. ``ingest`` and ``launch``
take injected callables, so the tests run without ``claude``.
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
}
NAME = "cc-sync"
IMAGE = re.compile(r"(/[\w./-]+\.(?:png|jpe?g|webp|gif))\b", re.IGNORECASE)
BOARD_MAX = 200_000  # one db document holds 256 KiB


def config(conduct: dict[str, Any] | None) -> dict[str, Any]:
    got = (conduct or {}).get("sync")
    got = got if isinstance(got, dict) else {}
    return {**DEFAULTS, **{k: v for k, v in got.items() if not k.startswith("_")}}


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
                    "images": images, "sent": how or None})
    return out, list(dict.fromkeys(uploads))


def fit(board: dict[str, Any]) -> dict[str, Any]:
    """Shrink card texts until the board fits one db document."""
    b = copy.deepcopy(board)
    cap = 20000
    while len(json.dumps(b)) > BOARD_MAX and cap > 500:
        cap //= 2
        for c in b["cards"]:
            if len(c["text"]) > cap:
                c["text"], c["truncated"] = c["text"][:cap], True
    return b


def board_hash(board: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps({k: v for k, v in board.items() if k not in ("pushed_at", "pace")}, sort_keys=True,
                                     default=str).encode()).hexdigest()[:16]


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
            "assets": {}, "last_answer_at": 0.0, **got}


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


def ingest(cfg: dict[str, Any], st: dict[str, Any], now: float, answer: Callable[[str, str, str], Any],
           open_ids: set[str], pause_off: Callable[[], Any]) -> list[str]:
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
    for ask_id, body in (got.get("answers") or {}).items():
        body = body if isinstance(body, dict) else {}
        kind, text = str(body.get("kind") or ""), str(body.get("text") or "")
        if ask_id not in open_ids or kind not in ("approve", "change", "hold"):
            continue
        answer(ask_id, text, kind)
        st["last_answer_at"] = now
        msgs.append(f"answer {ask_id}: {kind}")
    pause = got.get("pause")
    if isinstance(pause, dict) and pause.get("paused") and str(pause.get("at") or "") > str(st.get("pause_applied_at") or ""):
        pause_off()
        st["pause_applied_at"] = str(pause.get("at"))
        msgs.append(f"pause from the page ({pause.get('at')}): conduct OFF")
    for p, a in (got.get("assets") or {}).items():
        if isinstance(a, dict) and str(a.get("url") or "").startswith("/_blob/"):
            st["assets"][p] = {"id": a.get("id"), "url": a["url"]}
    path.replace(path.with_suffix(".done"))
    st["running"] = None
    return msgs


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
    waiting = [c for c in board["cards"] if not c.get("sent")]
    if not waiting:
        return "idle", "nothing waits on the owner and the board is unchanged"
    recent = max([_epoch(c.get("at")) for c in waiting] + [float(st.get("last_answer_at") or 0)])
    every = cfg["poll_fast_s"] if now - recent < cfg["fast_window_s"] else cfg["poll_slow_s"]
    since = now - float(st.get("polled_at") or 0)
    if since >= every:
        return "poll", f"{len(waiting)} card(s) wait; every {every // 60} min"
    return "skip", f"{len(waiting)} card(s) wait; next poll in {(every - since) / 60:.0f} min"


def instructions(url: str, payload: Path, out: Path) -> str:
    return (f"You sync the Artifact {url} and do nothing else. Never publish, edit or republish the page itself.\n"
            f"1) Read {payload}. It is JSON with \"board\" and \"uploads\".\n"
            f"2) For each path in \"uploads\": upload it to that artifact as an asset (Artifact tool: publish with url, "
            f"asset: true, file_path). Note each returned id and url.\n"
            f"3) ArtifactData set the document state/board to the \"board\" object exactly as it is in the file.\n"
            f"4) ArtifactData list the collection answers, and get the document control/pause.\n"
            f"5) Write {out} as JSON: {{\"answers\": {{<doc id>: <doc body>, ...}}, \"pause\": <control/pause body or "
            f"null>, \"assets\": {{<uploaded path>: {{\"id\": <id>, \"url\": <url>}}, ...}}}}.\n"
            f"Then end your turn. If a step fails, still write {out} with what you have and an \"error\" key.")


def argv(cfg: dict[str, Any], claude_bin: str, n: int, text: str) -> list[str]:
    d = "/" + str(cfg["dir"]).rstrip("/")  # absolute-path rules start with //
    return [claude_bin, "--bg", "-n", f"{NAME}-{n}", "--model", cfg["model"], "--setting-sources", "",
            "--permission-mode", "dontAsk", "--allowedTools", f"ArtifactData,Artifact,Read({d}/**),Edit({d}/**)",
            "--", text]


def launch(cfg: dict[str, Any], st: dict[str, Any], board: dict[str, Any], uploads: list[str], h: str, what: str,
           now: float, claude_bin: str, run: Callable[[list[str]], tuple[int, str]]) -> str | None:
    """Write the payload and start the sync session; None when it started, else the failure in words."""
    n = int(st.get("n") or 0) + 1
    Path(cfg["dir"]).mkdir(parents=True, exist_ok=True)
    pp = payload_path(cfg, n)
    pp.write_text(json.dumps({"board": board, "uploads": uploads}, indent=1, default=str) + "\n")
    rc, text = run(argv(cfg, claude_bin, n, instructions(cfg["page_url"], pp, out_path(cfg, n))))
    if rc != 0:
        return f"sync {n} did not start (exit {rc}): {text.strip()[:200]}"
    st.update(n=n, running={"n": n, "at": now, "name": f"{NAME}-{n}"}, hash=h, polled_at=now)
    if what == "push":
        st["pushed_at"] = now
    prune(cfg, n)
    return None


KEEP = 200


def prune(cfg: dict[str, Any], n: int) -> None:
    """Drop this folder's own payload/out files older than the newest ``KEEP`` syncs (never anything else)."""
    for f in Path(cfg["dir"]).iterdir():
        m = re.fullmatch(r"(?:payload|out)-(\d+)\.(?:json|done|bad)", f.name)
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
