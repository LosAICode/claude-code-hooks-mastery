"""CC138: a session's feed, a scrubbed and bounded "what is this session doing" record built from the tail of its
transcript. The PostToolUse and Stop hooks call ``write_for`` (never raises, never prints); ``cc watch`` reads it.

The feed is ``<desk dir>/watch/<first 8 chars of the session id>.json`` (``CC_WATCH_DIR`` overrides the folder):
``now``, ``waits``, ``steps`` (the last 20: ``{at, kind, text[, result]}``), ``ref``, ``model``, ``effort``, ``tty``,
``worktree``, ``sid``, ``written_at``. Only the transcript's last 64 KB is read; a tool's output never reaches the
feed beyond ``ok`` or ``failed: <its first line>``; every text passes ``scrub``.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_UTILS = str(Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "utils")
if _UTILS not in sys.path:
    sys.path.append(_UTILS)

import prompt_asks  # noqa: E402
import session_tracker as st  # noqa: E402
from prompt_sync import redact  # noqa: E402

TAIL_BYTES = 65_536
MAX_STEPS = 20
MAX_LINES = 3
MAX_CHARS = 300
DESK_DIR = "/opt/neurogenserver/var/cc-desk"  # prompt_desk.DEFAULT_DIR (not imported: hooks stay light)
SENSITIVE_FILES = (".env*", "*api_keys*.json", "secrets.json", "credentials.json")

KINDS = {"Edit": "edit", "Write": "edit", "NotebookEdit": "edit", "Read": "read", "Grep": "read", "Glob": "read",
         "Agent": "agent", "Task": "agent", "AskUserQuestion": "ask", "ScheduleWakeup": "wait", "Monitor": "wait"}
_CC_ASK = re.compile(r"\bcommand_center\.py\s+ask\b")


# --- scrub --------------------------------------------------------------------------------------------------------

def _hidden(value: str) -> str:
    return f"<redacted {len(value)} chars>"


def _keep(value: str) -> bool:
    return value.startswith(("[secret]", "<redacted"))


_HEADER = re.compile(r"(?i)\b((?:proxy-)?authorization|set-cookie|cookie)(\s*:\s*)([^\"'\n]+)")
_CURL_COOKIE = re.compile(r"(?<!\S)(-b|--cookie)(\s+|=)(?:(['\"])(.+?)\3|(\S+))")
_ENV_LINE = re.compile(r"(?<![\w-])((?:export\s+)?[A-Z][A-Z0-9_]{2,}=)(['\"]?)([^\s'\"]+)")
_NAMED = re.compile(r"(?i)(\b[\w-]*(?:key|token|passw(?:or)?d|pwd|secret|credential)[\w-]*['\"]?\s*[:=]\s*)(['\"]?)"
                    r"([^\s'\",;]{6,})")
_FLAG = re.compile(r"(?i)(--?[\w-]*(?:key|token|password|secret)[\w-]*)(\s+|=)(['\"]?)([^\s'\"]{6,})")
_OPAQUE = re.compile(r"[A-Za-z0-9+/=_-]{32,}")
_HEX = re.compile(r"[0-9a-f]{7,40}", re.IGNORECASE)


def _opaque(m: re.Match) -> str:
    s = m.group(0)
    runs = re.findall(r"[A-Za-z0-9]+", s)
    longest = max(runs, key=len, default="")
    if len(longest) < 24 or _HEX.fullmatch(longest) or not (re.search(r"\d", s) and re.search(r"[A-Za-z]", s)):
        return s  # a path, a dashed name, a uuid or a git sha: readable
    return _hidden(s)


def _env(m: re.Match) -> str:
    value = m.group(3)
    trivial = len(value) < 8 or value.lower() in ("true", "false") or value.isdigit()
    return m.group(0) if trivial or _keep(value) else m.group(1) + m.group(2) + _hidden(value)


def scrub(text: Any, source_path: str | None = None) -> str:
    """``text`` with secrets removed: ``prompt_sync.redact`` first (its hits read ``[secret]``), then the CC138 rules,
    whose hits read ``<redacted N chars>``. A sensitive ``source_path`` (``.env*``, …) keeps nothing of ``text``."""
    if source_path and sensitive(source_path):
        return ""
    out = redact(str(text or ""))
    out = _HEADER.sub(lambda m: m.group(0) if _keep(m.group(3)) else m.group(1) + m.group(2) + _hidden(m.group(3)),
                      out)
    out = _CURL_COOKIE.sub(lambda m: m.group(1) + m.group(2) + _hidden(m.group(4) or m.group(5))
                           if not _keep(m.group(4) or m.group(5)) else m.group(0), out)
    out = _ENV_LINE.sub(_env, out)
    out = _NAMED.sub(lambda m: m.group(0) if _keep(m.group(3)) else m.group(1) + m.group(2) + _hidden(m.group(3)), out)
    out = _FLAG.sub(lambda m: m.group(0) if _keep(m.group(4))
                    else m.group(1) + m.group(2) + m.group(3) + _hidden(m.group(4)), out)
    return _OPAQUE.sub(_opaque, out)


def sensitive(text: str) -> bool:
    """True when ``text`` (a path, or a command line) names a file like ``.env*`` or ``secrets.json``."""
    for word in re.split(r"[\s'\"=;|&<>()]+", str(text or "")):
        base = word.rstrip("/").rsplit("/", 1)[-1]
        if base and any(fnmatch.fnmatchcase(base, p) for p in SENSITIVE_FILES):
            return True
    return False


# --- steps --------------------------------------------------------------------------------------------------------

def _cap(text: str) -> str:
    lines = [ln[:1000] for ln in str(text or "").strip().splitlines() if ln.strip()][:MAX_LINES]
    return scrub("\n".join(lines))[:MAX_CHARS]


def _first_line(content: Any) -> str:
    if isinstance(content, list):
        content = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    for line in str(content or "").splitlines():
        if line.strip():
            return line.strip()[:1000]
    return ""


def _step(name: str, given: dict[str, Any]) -> tuple[str, str, bool]:
    """(kind, text, sensitive) of one tool call; a sensitive call's text is its description or path only."""
    kind = KINDS.get(name, "run")
    if name == "Bash":
        desc, cmd = str(given.get("description") or ""), _first_line(given.get("command"))
        if _CC_ASK.search(str(given.get("command") or "")):
            kind = "ask"
        if sensitive(str(given.get("command") or "")):
            return kind, desc, True
        return kind, "\n".join(x for x in (desc, cmd) if x), False
    if kind in ("edit", "read"):
        where = str(given.get("file_path") or given.get("notebook_path") or "")
        if name in ("Grep", "Glob"):
            where = " ".join(str(given.get(k) or "") for k in ("pattern", "path") if given.get(k))
        hidden = sensitive(str(given.get("file_path") or given.get("notebook_path") or given.get("path") or ""))
        if hidden and name in ("Grep", "Glob"):
            where = str(given.get("path") or "")
        return kind, where, hidden
    if kind == "agent":
        return kind, str(given.get("description") or ""), False
    if name == "AskUserQuestion":
        qs = given.get("questions")
        first = qs[0].get("question") if isinstance(qs, list) and qs and isinstance(qs[0], dict) else ""
        return kind, str(first or st.tool_summary(name, given)), False
    return kind, st.tool_summary(name, given), False


def _tail_rows(path: str | None, tail_bytes: int) -> list[dict[str, Any]]:
    if not path:
        return []
    try:
        with open(os.path.expanduser(str(path)), "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - tail_bytes))
            raw = fh.read(tail_bytes)
    except OSError:
        return []
    if size > tail_bytes:
        raw = raw.split(b"\n", 1)[-1]
    rows = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and not row.get("isSidechain") and isinstance(row.get("message"), dict):
            rows.append(row)
    return rows


def _steps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        content = row["message"].get("content")
        if not isinstance(content, list):
            continue
        for b in (b for b in content if isinstance(b, dict)):
            if row.get("type") == "assistant" and b.get("type") == "text" and str(b.get("text") or "").strip():
                steps.append({"at": str(row.get("timestamp") or ""), "kind": "say", "text": _cap(b["text"])})
            elif row.get("type") == "assistant" and b.get("type") == "tool_use":
                given = b.get("input") if isinstance(b.get("input"), dict) else {}
                kind, text, hidden = _step(str(b.get("name") or ""), given)
                step = {"at": str(row.get("timestamp") or ""), "kind": kind, "text": _cap(text)}
                steps.append(step)
                by_id[str(b.get("id") or "")] = {"step": step, "hidden": hidden}
            elif row.get("type") == "user" and b.get("type") == "tool_result" and b.get("tool_use_id") in by_id:
                hit = by_id[b["tool_use_id"]]
                if not b.get("is_error"):
                    hit["step"]["result"] = "ok"
                elif hit["hidden"]:
                    hit["step"]["result"] = "failed"
                else:
                    first = scrub(_first_line(b.get("content")))
                    hit["step"]["result"] = (f"failed: {first}" if first else "failed")[:MAX_CHARS]
    return steps[-MAX_STEPS:]


def steps_from(path: str | None, tail_bytes: int = TAIL_BYTES) -> list[dict[str, Any]]:
    """The last 20 steps of the transcript at ``path``, read from its last ``tail_bytes`` only."""
    return _steps(_tail_rows(path, tail_bytes))


# --- the feed -----------------------------------------------------------------------------------------------------

def waits_of(session: dict[str, Any] | None, ref: str) -> str:
    """What a session waits on: ``permission: <reason>``, ``owner ask <id>`` (an open ask of this session or of its
    prompt ``ref``), ``idle since <time>``, else ``nothing``."""
    s = session or {}
    if s.get("state") == "waiting_on_owner":
        return "permission: " + scrub(s.get("waiting_reason") or "waiting").splitlines()[0][:MAX_CHARS]
    sid = str(s.get("session_id") or "")
    try:
        asks = prompt_asks.open_asks()
    except Exception as e:
        st.log_error("session_feed", e)
        asks = []
    for a in asks:
        if (sid and a.get("session_id") == sid) or (ref and a.get("prompt") == ref):
            return f"owner ask {a.get('id')}"
    if s.get("state") == "idle":
        return f"idle since {s.get('last_seen') or '?'}"
    return "nothing"


def _ref(session: dict[str, Any], cfg: dict[str, Any]) -> str:
    rel, repo = session.get("prompt_file"), (cfg.get("prompts") or {}).get("repo")
    if not rel or not repo:
        return ""
    try:
        with open(Path(str(repo)) / str(rel), errors="replace") as fh:
            head = fh.read(4096)
    except OSError:
        return ""
    m = re.match(r"---\r?\n(.*?)\r?\n---", head, re.S)
    meta = dict(re.findall(r"(?m)^(module|id):\s*['\"]?([^'\"\n]+?)['\"]?\s*$", m.group(1))) if m else {}
    return f"{meta['module']}/{meta['id']}" if meta.get("module") and meta.get("id") else ""


def _tty() -> str:
    """The controlling tty of the ``claude`` process this hook runs under, else ""."""
    try:
        pid = os.getppid()
        for _ in range(10):
            if pid <= 1:
                return ""
            if Path(f"/proc/{pid}/comm").read_text().strip() == "claude":
                tty = os.readlink(f"/proc/{pid}/fd/0")
                return tty if tty.startswith("/dev/") and ("pts" in tty or "tty" in tty) else ""
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return ""


def build(payload: dict[str, Any]) -> dict[str, Any]:
    sid = str(payload.get("session_id") or "")
    session = (st.load_session(sid) if sid else None) or {}
    cfg = st.load_config()
    rows = _tail_rows(payload.get("transcript_path") or session.get("transcript_path"), TAIL_BYTES)
    steps = _steps(rows)
    newest = next((r for r in reversed(rows) if r.get("type") == "assistant"), {})
    ref = _ref(session, cfg)
    now = f"{steps[-1]['kind']}: {steps[-1]['text'].splitlines()[0] if steps[-1]['text'] else ''}" if steps else ""
    return {"now": scrub(now).strip(), "waits": waits_of(session, ref), "steps": steps, "ref": ref,
            "model": str(newest.get("message", {}).get("model") or ""), "effort": str(newest.get("effort") or ""),
            "tty": _tty(), "worktree": str(session.get("worktree") or ""), "sid": sid, "written_at": st.now_iso()}


def feed_dir() -> Path:
    """``CC_WATCH_DIR``, else ``<prompts.conduct.desk.dir>/watch`` from the tracker config."""
    if os.environ.get("CC_WATCH_DIR"):
        return Path(os.environ["CC_WATCH_DIR"])
    desk = (((st.load_config().get("prompts") or {}).get("conduct") or {}).get("desk") or {})
    return Path(os.path.expanduser(str(desk.get("dir") or DESK_DIR))) / "watch"


def _name(sid: str) -> str:
    return re.sub(r"[^\w-]", "_", sid[:8])


def write_for(payload: dict[str, Any]) -> None:
    """The hooks' one call: write this session's feed. Never raises, never prints."""
    try:
        doc = build(payload)
        if not doc["sid"]:
            return None
        d = feed_dir()
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".feed.", suffix=".tmp")  # mkstemp: mode 0600
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(doc, f)
            os.replace(tmp, d / f"{_name(doc['sid'])}.json")
        except BaseException:
            os.unlink(tmp)
            raise
    except Exception as e:
        st.log_error("session_feed", e)
    return None


def read(sid8: str) -> dict[str, Any] | None:
    if not re.fullmatch(r"[\w-]{1,8}", str(sid8 or "")):
        return None
    try:
        doc = json.loads((feed_dir() / f"{sid8}.json").read_text())
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def prune(now: float | None = None, keep_s: int = 86_400, dry: bool = False) -> list[str]:
    """Remove feed files not written for ``keep_s`` (``dry``: only name them); their names. Never raises."""
    now = time.time() if now is None else now
    gone = []
    try:
        for p in sorted(feed_dir().glob("*.json")):
            try:
                if p.stat().st_mtime < now - keep_s:
                    if not dry:
                        p.unlink()
                    gone.append(p.name)
            except OSError:
                continue
    except OSError:
        pass
    return gone
