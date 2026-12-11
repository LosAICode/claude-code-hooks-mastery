"""Prompt command center: the prompts of a project, their status, and the sessions running them.

A prompt is a Markdown file under ``<repo>/<prompts.root>/<module>/``. Its status lives in a small flat
frontmatter block (``key: value`` lines, YAML-compatible); the body is never touched. The session tracker
claims a prompt when a session's first message says to run it, and ``scripts/command_center.py`` renders
the whole picture. Nothing about a particular project lives here: paths come from the tracker config
(``prompts`` block, see ``session_tracker.config.example.json``).

Standard library only (the hooks run with no third-party packages). Functions the hooks call never raise.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

KNOWN_KEYS = (
    "module", "id", "order", "title", "status", "needs_owner", "cost", "depends_on",
    "session_id", "progress", "commits", "commit", "tests", "tests_red", "deployed", "updated", "notes", "todo", "issue", "proof", "after",
    "run_last", "priority",
)
MAX_FRONTMATTER_LINES = 60
_SHA = re.compile(r"\b[0-9a-f]{7,40}\b")
_NEEDS_QUOTE = re.compile(r"""^[\[{"'!&*>|%@#`]|: | #|^$|^\s|\s$""")
# Scalars a YAML reader would turn into a number, bool, null or date: a commit `0123456`, `123e4567`, `no`.
_YAML_TYPED = re.compile(
    r"^(?:[-+]?[\d._]*\d[\d._]*(?:[eE][-+]?\d+)?|0x[0-9a-fA-F_]+|[-+]?\.(?:inf|nan)|\d{4}-\d{2}-\d{2}.*"
    r"|true|false|yes|no|on|off|y|n|null|~)$",
    re.IGNORECASE,
)


# --- frontmatter ----------------------------------------------------------------------------------


def _parse_value(raw: str) -> Any:
    raw = raw.strip()
    if raw.startswith("{") and raw.endswith("}"):  # a one-line JSON mapping (``hold:``), which YAML reads alike
        try:
            value = json.loads(raw)
        except ValueError:
            return raw
        return value if isinstance(value, dict) else raw
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        return [_parse_value(x) for x in inner.split(",")] if inner else []
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        if raw[0] == '"':
            try:
                return json.loads(raw)
            except ValueError:
                pass
        return raw[1:-1]
    return raw


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str, bool]:
    """(meta, body, had_frontmatter). Needs ``---`` on line 1 and a closing ``---`` within 60 lines."""
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return {}, text, False
    lines = text.splitlines(keepends=True)
    for i in range(1, min(len(lines), MAX_FRONTMATTER_LINES + 1)):
        if lines[i].rstrip("\r\n") == "---":
            meta: dict[str, Any] = {}
            for line in lines[1:i]:
                line = line.rstrip("\r\n")
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                key, sep, value = line.partition(":")
                if not sep or not re.fullmatch(r"[A-Za-z_][\w-]*", key.strip()):
                    return {}, text, False
                meta[key.strip()] = _parse_value(value)
            return meta, "".join(lines[i + 1:]), True
    return {}, text, False


def _dump_value(value: Any) -> str:
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_dump_value(v) for v in value) + "]"
    if value is None:
        return ""
    s = str(value)
    return json.dumps(s) if _NEEDS_QUOTE.search(s) or _YAML_TYPED.match(s) else s


def dump_frontmatter(meta: dict[str, Any]) -> str:
    keys = [k for k in KNOWN_KEYS if k in meta] + [k for k in meta if k not in KNOWN_KEYS]
    lines = ["---"] + [f"{k}: {_dump_value(meta[k])}".rstrip() for k in keys] + ["---"]
    return "\n".join(lines) + "\n"


def commits_of(meta: dict[str, Any]) -> list[str]:
    """Every sha a prompt names: its ``commits`` list, then the older single ``commit`` key (kept readable)."""
    shas: list[str] = []
    for key in ("commits", "commit"):
        value = meta.get(key)
        text = " ".join(str(v) for v in value) if isinstance(value, list) else str(value or "")
        shas += _SHA.findall(text)
    return list(dict.fromkeys(shas))


def do_items(body: str) -> int:
    """How many numbered items the body's ``Do`` section lists (the default total of ``set --progress``)."""
    m = re.search(r"^#+\s*Do\b.*$", body, re.MULTILINE | re.IGNORECASE)
    if not m:
        return 0
    section = body[m.end():]
    nxt = re.search(r"^#+\s", section, re.MULTILINE)
    return len(re.findall(r"^\d+\.\s", section[:nxt.start()] if nxt else section, re.MULTILINE))


def _mtime_ns(path: Path) -> int:
    return path.stat().st_mtime_ns


def write_meta(path: Path, updates: dict[str, Any], expect: dict[str, tuple] | None = None) -> dict[str, Any] | None:
    """Merge ``updates`` into the file's frontmatter; the body is kept byte for byte.

    ``expect`` maps a key to the values it must currently have (``None`` = absent). An update whose value is
    None removes that key. Returns the new meta, or None when nothing was written (expectation failed, or
    the file changed underneath).
    """
    path = Path(path)
    raw = path.read_bytes()
    before = _mtime_ns(path)
    head, body = _split_bytes(raw)
    meta, _, _ = parse_frontmatter(head.decode("utf-8", "replace") + ("\n" if head else ""))
    for key, allowed in (expect or {}).items():
        if meta.get(key) not in allowed:
            return None
    for key, value in updates.items():
        if value is None:
            meta.pop(key, None)
        else:
            meta[key] = value
    out = dump_frontmatter(meta).encode("utf-8") + body
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(out)
        try:
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        except OSError:
            pass
        if _mtime_ns(path) != before:
            return None
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return meta


def _split_bytes(raw: bytes) -> tuple[bytes, bytes]:
    """(frontmatter bytes without the closing newline, body bytes). No frontmatter → (b'', raw)."""
    text = raw.decode("utf-8", "replace")
    _, body, had = parse_frontmatter(text)
    if not had:
        return b"", raw
    body_bytes = body.encode("utf-8")
    return raw[: len(raw) - len(body_bytes)], body_bytes


# --- the prompts of a project -----------------------------------------------------------------------

# CC41 Do 2: one status order. ORDER moves forward only (a move back needs --force); SIDE statuses sit beside it
ORDER = ("pending", "running", "on-branch", "on-main", "deployed", "done")
SIDE = ("blocked", "skipped", "superseded")
STATUSES = ORDER + SIDE
MARKS = {"pending": "⚪", "running": "▶", "stalled": "▶?", "on-branch": "◐", "on-main": "🔵", "deployed": "🟡",
         "done": "🟢", "blocked": "🔴", "skipped": "—", "superseded": "—"}
FINISHED = ("done", "deployed")
NOT_COUNTED = ("skipped", "superseded")
CLOSED = tuple(s for s in STATUSES if s in ("done", "skipped", "superseded"))  # nobody runs it again: COMPLETED_FOLDER
TAKEOVER = ("on-branch", "on-main", "deployed")  # CC14: a new session can take these over; the status stays
COMPLETED_FOLDER, PENDING_FOLDER = "Completed", "Pending"
INDEX_NAME = re.compile(r"^(?:[A-Za-z-]+-)?00-README\.md$|^README\.md$", re.IGNORECASE)
_ID = re.compile(r"^[A-Z]{0,2}\d+[a-z]?$")
_TITLE_PREFIX = re.compile(r"^(?:Session prompt\b[^:]*:\s*)?(?:(?:[A-Za-z]+\s+)?[A-Z]{0,2}\d+[a-z]?(?:-\d+)?(?:\s*\([^)]*\))?:\s*)?")
HEAD_BYTES = 4096


class Prompt:
    __slots__ = ("path", "rel", "module", "id", "order", "title", "meta", "status", "has_frontmatter", "legacy")

    def __init__(self, **kw: Any) -> None:
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    @property
    def name(self) -> str:
        return self.path.name

    def __repr__(self) -> str:
        return f"Prompt({self.module}/{self.id or '?'} {self.name} {self.status})"


def prompts_cfg(cfg: dict[str, Any]) -> dict[str, Any] | None:
    spec = cfg.get("prompts") if isinstance(cfg, dict) else None
    if not isinstance(spec, dict) or not spec.get("repo") or not spec.get("root"):
        return None
    return spec


def _alias(token: str, aliases: dict[str, str]) -> str | None:
    for key in (token, token.lower()):
        if key in aliases:
            return str(aliases[key])
    for key, value in aliases.items():
        if key.lower() == token.lower():
            return str(value)
    return None


def infer_module_and_id(name: str, folder_module: str | None, aliases: dict[str, str]) -> tuple[str, str | None]:
    """From ``Funnels-B12-3-Title.md``: ('funnels', 'B12-3'); ``01-Sock-…``: (alias(Sock), '01'); ``F3-…``: (alias(F3), 'F3')."""
    stem = re.sub(r"\.md$", "", name, flags=re.IGNORECASE)
    tokens = [t for t in re.split(r"[-\s]+", stem) if t]
    module: str | None = folder_module
    pos = 0
    if tokens and not module:
        two = "-".join(tokens[:2])
        if _alias(two, aliases):
            module, pos = _alias(two, aliases), 2
        elif _alias(tokens[0], aliases):
            module, pos = _alias(tokens[0], aliases), 1 if not _ID.match(tokens[0]) else 0
        elif _ID.match(tokens[0]) and len(tokens) > 1:  # `01-Sock-…`: the id first, then the module
            two = "-".join(tokens[1:3])
            module = _alias(two, aliases) or _alias(tokens[1], aliases) or tokens[1].lower()
            return module, tokens[0]
        else:
            module, pos = tokens[0].lower(), 1
    elif tokens and module and _alias(tokens[0], aliases) == module:
        pos = 0 if _ID.match(tokens[0]) else 1
    elif tokens and module and tokens[0].lower() == module.lower():
        pos = 1
    ident = None
    if pos < len(tokens) and _ID.match(tokens[pos]):
        ident = tokens[pos]
        if pos + 1 < len(tokens) and re.fullmatch(r"\d+", tokens[pos + 1]):
            ident += "-" + tokens[pos + 1]
    return (module or "misc"), ident


FRONTMATTER_MAX_BYTES = 64 * 1024


def _read_head(path: Path) -> str:
    """The first ``HEAD_BYTES`` of a prompt, read on to the frontmatter's closing ``---`` when it ends later (CC41:
    live 11-14, L33's and CRM2's notes pushed it past byte 4096; the head parsed as no frontmatter, so the prompt read
    as ``pending`` and ``set`` rebuilt ``stages`` and ``commits`` from nothing). Capped at ``FRONTMATTER_MAX_BYTES``."""
    with open(path, "rb") as f:
        raw = f.read(HEAD_BYTES)
        if raw.startswith(b"---") and len(raw) == HEAD_BYTES and not re.search(rb"\n---\r?\n", raw[3:]):
            raw += f.read(FRONTMATTER_MAX_BYTES - HEAD_BYTES)
    return raw.decode("utf-8", "replace")


def _title(body: str) -> str:
    for line in body.splitlines():
        if line.startswith("# "):
            return _TITLE_PREFIX.sub("", line[2:].strip(), count=1)
    return ""


def load_prompt(path: Path, rel: str, module: str | None, legacy: bool, aliases: dict[str, str]) -> Prompt:
    meta, body, had = parse_frontmatter(_read_head(path))
    mod, ident = infer_module_and_id(path.name, module, aliases)
    mod = str(meta.get("module") or mod)
    ident = str(meta.get("id") or ident or "") or None
    status = str(meta.get("status") or "pending")
    if status not in STATUSES:
        status = "pending"
    if path.parent.name.lower() == COMPLETED_FOLDER.lower() and status not in CLOSED:
        status = "done"  # filed under Completed/: done, whatever an older frontmatter says
    return Prompt(path=path, rel=rel, module=mod, id=ident, order=str(meta.get("order") or ident or ""), legacy=legacy,
                  title=str(meta.get("title") or _title(body)), meta=meta, status=status, has_frontmatter=had)


_DATE_SUFFIX = re.compile(r"(?:-sent)?\s*-\s*\d{1,2}-\d{2}(?:-\d{2})?$", re.IGNORECASE)


def _twin_key(name: str) -> str:
    """One key for the same prompt saved twice: case folded, a trailing `-10-28` / `-Sent-10-28-26` dropped."""
    stem = re.sub(r"\.md$", "", name, flags=re.IGNORECASE).strip().lower()
    return _DATE_SUFFIX.sub("", stem).strip(" -")


def scan(cfg: dict[str, Any], references: list[str] | None = None) -> list[Prompt]:
    """Every prompt under the root's module folders (one level of sub-folders too) plus the legacy globs.

    The same prompt saved twice (a legacy copy, a `Funnels/` twin of `funnels/`, a `-10-28` dated copy) counts once:
    the copy with frontmatter wins, then a root copy over a legacy one, then the lower-case folder, then the shallower.
    A file with ``kind: reference`` (the owner's audit report) is no prompt: skipped, its path added to ``references``.
    """
    spec = prompts_cfg(cfg)
    if not spec:
        return []
    repo = Path(str(spec["repo"]))
    aliases = dict(spec.get("module_aliases") or {})
    seen: dict[str, tuple[tuple, Prompt]] = {}

    def add(path: Path, module: str | None, legacy: bool, depth: int = 0, top: str | None = None) -> None:
        if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".md":
            return
        if INDEX_NAME.match(path.name) or path.name.startswith("_"):
            return
        try:
            prompt = load_prompt(path, str(path.relative_to(repo)), module, legacy, aliases)
        except OSError:
            return
        if str(prompt.meta.get("kind") or "").lower() == "reference":
            if references is not None:
                references.append(prompt.rel)
            return
        folder = top or path.parent.name
        rank = (prompt.has_frontmatter, not legacy, folder == folder.lower(), -depth)
        key = _twin_key(path.name)
        if key not in seen or rank > seen[key][0]:
            seen[key] = (rank, prompt)

    def module_of(folder: Path) -> str:
        return _alias(folder.name, aliases) or folder.name.lower()

    root = repo / str(spec["root"])
    if root.is_dir():
        for folder in sorted(root.iterdir()):
            if folder.is_dir() and not folder.name.startswith("_") and not folder.is_symlink():
                for path in sorted(folder.iterdir()):
                    if path.is_dir():
                        # Only Pending/ and Completed/ hold prompts; docs/ and any other folder never do (owner 2026-12-08).
                        if path.name in (PENDING_FOLDER, COMPLETED_FOLDER) and not path.is_symlink():
                            for sub in sorted(path.iterdir()):
                                add(sub, module_of(folder), False, depth=1, top=folder.name)
                    else:
                        add(path, module_of(folder), False, top=folder.name)
    for pattern in spec.get("legacy_globs") or []:
        for folder in sorted(repo.glob(str(pattern))):
            if folder.is_dir():
                for path in sorted(folder.iterdir()):
                    add(path, None, True)
    return sorted((v[1] for v in seen.values()), key=lambda p: (p.module, _order_key(p.order), p.name))


def _order_key(order: str | None) -> tuple:
    parts = re.findall(r"\d+|[A-Za-z]+", order or "")
    return tuple((0, int(x)) if x.isdigit() else (1, x.lower()) for x in parts) or ((2, ""),)


# --- which prompt does a message name? ---------------------------------------------------------------

_PATH_TOKEN = re.compile(r"(?:~|\.{0,2}/|\b)[\w.~/-]*/[\w.-]+\.md\b")


def module_folder(spec: dict[str, Any], module: str) -> Path | None:
    """The existing folder under the root for a module key (``Agents/`` for ``agents``, an alias folder), or None.

    Several twins: the capitalized one wins (the owner names folders; tools follow).
    """
    spec = _spec(spec)
    root = Path(str(spec["repo"])) / str(spec["root"])
    aliases = dict(spec.get("module_aliases") or {})
    if not root.is_dir():
        return None
    hits = [f for f in sorted(root.iterdir()) if f.is_dir() and not f.is_symlink() and not f.name.startswith("_")
            and (_alias(f.name, aliases) or f.name.lower()) == module]
    return min(hits, key=lambda f: f.name == f.name.lower()) if hits else None


def status_folder(status: str) -> str:
    return COMPLETED_FOLDER if status in CLOSED else PENDING_FOLDER


def record_move(spec: dict[str, Any], old: str, new: str) -> str:
    """Add ``old → new`` to ``_moved.json`` and repoint every entry that led to ``old`` (lookups stay one hop).

    Returns the map's repo-relative path.
    """
    spec = _spec(spec)
    rel = str(Path(str(spec["root"])) / "_moved.json")
    path = Path(str(spec["repo"])) / rel
    # CC41 Do 6: read, merge and replace under the map's own lock (two `set … done` at once kept only one entry)
    with _PromptLock(_lock_dir(spec), MOVED_LOCK_KEY):
        data = moved_map(spec)
        data = {k: (new if v == old else v) for k, v in data.items()}
        data[old] = new
        data = {k: v for k, v in data.items() if k != v and k != new}
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(dict(sorted(data.items())), indent=1, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    return rel


MOVED_LOCK_KEY = "\0_moved.json"  # the lock name of _moved.json itself (no prompt rel can be it)


def place(spec: dict[str, Any], rel: str, status: str) -> tuple[str, list[str]]:
    """File a prompt under ``<module folder>/Completed/`` or ``/Pending/`` by status (``git mv`` when tracked).

    Returns (its path now, the repo-relative paths a commit must name). Module READMEs, files outside the
    root's module folders and files already in place are left alone: (rel, []). Raises OSError when the
    target exists. CC41 Do 6: under the prompt's lock (``set_status(place_it=True)`` moves it inside its own).
    """
    spec = _spec(spec)
    with _PromptLock(_lock_dir(spec), rel):
        return _place(spec, rel, status)


def _place(spec: dict[str, Any], rel: str, status: str) -> tuple[str, list[str]]:
    import subprocess

    repo = Path(str(spec["repo"]))
    root = repo / str(spec["root"])
    path = repo / rel
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return rel, []
    if len(parts) < 2 or parts[0].startswith("_") or INDEX_NAME.match(path.name) or not path.is_file():
        return rel, []
    target = root / parts[0] / status_folder(status) / path.name
    if target == path:
        return rel, []
    if target.exists():
        raise OSError(f"{target.relative_to(repo)} already exists; not moving {rel}")
    target.parent.mkdir(parents=True, exist_ok=True)
    new = str(target.relative_to(repo))
    tracked = False
    try:
        tracked = subprocess.run(["git", "-C", str(repo), "mv", "--", rel, new], capture_output=True,
                                 timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        pass
    if not tracked:
        os.replace(path, target)
    moved_rel = record_move(spec, rel, new)
    return new, ([rel] if tracked else []) + [new, moved_rel]


def moved_map(spec: dict[str, Any]) -> dict[str, str]:
    try:
        with open(Path(str(spec["repo"])) / str(spec["root"]) / "_moved.json") as f:
            data = json.load(f)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_WRAP = re.compile(r"(?<=[\w./-])\n[ \t]*(?=[\w.-]*\.md\b)")
_PREFIX_TOKEN = re.compile(r"[\w.~/-]*/[\w.-]+|[\w-]+\.md\b")
PREFIX_MIN = 20


def unwrap(text: str) -> str:
    """A path a terminal wrapped (``…-Attach⏎  ments.md``, session 33a7199c, 10-31) joined back into one token."""
    return _WRAP.sub("", text or "")


def resolve_prompt(text: str, cfg: dict[str, Any], index: list[Prompt]) -> str | None:
    """The repo-relative path of the prompt a message names: a path token, a moved old path, or a bare file name.

    Failing that, the same with a wrapped path joined back, then a token that is a unique prefix (≥ 20 characters)
    of one prompt's file name."""
    spec = prompts_cfg(cfg)
    if not spec or not text:
        return None
    found = _resolve_exact(text, spec, index)
    joined = unwrap(text)
    if found:
        return found
    if joined != text:
        found = _resolve_exact(joined, spec, index)
        if found:
            return found
    stems = {re.sub(r"\.md$", "", p.name, flags=re.IGNORECASE): p.rel for p in index}
    for m in _PREFIX_TOKEN.finditer(joined):
        token = re.sub(r"\.md$", "", os.path.basename(m.group(0)), flags=re.IGNORECASE)
        if len(token) < PREFIX_MIN:
            continue
        hits = {rel for stem, rel in stems.items() if stem.startswith(token)}
        if len(hits) == 1:
            return hits.pop()
    return None


_MD_TOKEN = re.compile(r"[^\s`'\"()\[\]<>]+\.md\b", re.IGNORECASE)


def resolve_prompts(text: str, cfg: dict[str, Any], index: list[Prompt]) -> list[str]:
    """Every distinct prompt a message names, in order (CC34: a message naming two or more claims none). Each ``.md``
    token resolves as ``resolve_prompt`` resolves a path; with none, ``resolve_prompt``'s answer (or nothing)."""
    spec = prompts_cfg(cfg)
    if not spec or not text:
        return []
    found: list[str] = []
    for source in (text, unwrap(text)):
        for m in _MD_TOKEN.finditer(source):
            rel = _resolve_exact(m.group(0), spec, index)
            if rel and rel not in found:
                found.append(rel)
        if found:
            return found
    one = resolve_prompt(text, cfg, index)
    return [one] if one else []


def _resolve_exact(text: str, spec: dict[str, Any], index: list[Prompt]) -> str | None:
    repo = os.path.normpath(str(spec["repo"]))
    by_rel = {p.rel: p for p in index}
    by_name = {p.name: p for p in index}
    moved = None
    for m in _PATH_TOKEN.finditer(text):
        token = m.group(0)
        if os.path.isabs(token):
            token = os.path.normpath(token)
            if not token.startswith(repo + os.sep):
                continue
            token = os.path.relpath(token, repo)
        token = token.lstrip("./")
        if token in by_rel:
            return token
        if moved is None:
            moved = moved_map(spec)
        if token in moved and moved[token] in by_rel:
            return moved[token]
        base = os.path.basename(token)
        if base in by_name:
            return by_name[base].rel
    best = max((n for n in by_name if n in text), key=len, default=None)
    return by_name[best].rel if best else None


CLAIM_WINDOW = 6  # a claim verb this early says "run it": `analyze and execute X`, `Run plan and execute X`
_QUESTION_WORDS = {"why", "what", "when", "where", "who", "how", "did", "does", "do", "is", "was", "should"}
_NEGATIONS = {"not", "don't", "dont", "never", "without"}
_BARE_PATH = re.compile(r"[`'\"]*[^\s`'\"]+\.md[`'\"]*", re.IGNORECASE)


def claims_prompt(text: str, verbs: list[str]) -> bool:
    """True when the message says to run its prompt, not just mention it.

    A claim verb (``run``, ``execute``, …) among the first six words, or a message that is only a prompt path
    (backticks allowed). A question (``why is X stalled``) or a negation before the verb never claims.
    """
    head = unwrap((text or "").strip()[:400])
    if not head or head.startswith("<"):
        return False
    if _BARE_PATH.fullmatch(head):
        return True
    words = [w.strip("`'\"*_:.,;!?()").lower() for w in head.split()[:CLAIM_WINDOW]]
    if not words or words[0] in _QUESTION_WORDS:
        return False
    wanted = {str(v).lower() for v in verbs}
    for i, w in enumerate(words):
        if w in wanted:
            return not _NEGATIONS.intersection(words[:i])
    return False


# --- sessions × prompts ------------------------------------------------------------------------------

STALE_AFTER_S = 2 * 3600


def _now_iso() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_iso(value: Any) -> float | None:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(value)).timestamp() if value else None
    except ValueError:
        return None


def load_sessions(directory: Path, max_age_s: float | None = None, keep: set[str] | None = None,
                  now: float | None = None) -> list[dict[str, Any]]:
    """Every tracker file in the directory (the tracker's ``<session_id>.json`` files). CC43: with ``max_age_s``, a
    file not written for that long is skipped unopened unless its session id (the file name) is in ``keep``."""
    sessions = []
    cutoff = None if max_age_s is None else (time.time() if now is None else now) - max_age_s
    for path in sorted(Path(directory).glob("*.json")):
        if cutoff is not None and path.stem not in (keep or ()):
            try:
                if path.stat().st_mtime < cutoff:
                    continue
            except OSError:
                continue
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("session_id"):
            sessions.append(data)
    return sessions


def sessions_dir() -> Path:
    """Claude Code's own session files (``<pid>.json``: pid, sessionId, name)."""
    return Path(os.environ.get("CLAUDE_SESSIONS_DIR") or Path.home() / ".claude" / "sessions")


def pid_alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError, OverflowError):
        return False
    return True


def proc_start(pid: Any) -> str | None:
    """CC42 Do 2: the process's start time (``/proc/<pid>/stat`` field 22, clock ticks since boot), as Claude Code
    writes it to ``procStart``; None when it cannot be read."""
    try:
        stat = Path(f"/proc/{int(pid)}/stat").read_text()
        return stat.rsplit(")", 1)[1].split()[19]
    except (OSError, ValueError, TypeError, IndexError, OverflowError):
        return None


def record_alive(d: dict[str, Any]) -> bool:
    """A session file's process is running and is that session's own: the pid answers signal 0 and, when both the
    file's ``procStart`` and ``/proc`` can be read, the start times match (a reused pid is a different process)."""
    pid = d.get("pid")
    if not pid_alive(pid):
        return False
    want, got = d.get("procStart"), proc_start(pid)
    return want in (None, "") or got is None or str(want) == got


def _pid_domain() -> str | None:
    """This box's pid namespace as Claude Code writes ``pidDomain`` (``linux:<machine-id>:pid:[<inode>]``)."""
    try:
        return f"linux:{Path('/etc/machine-id').read_text().strip()}:{os.readlink('/proc/self/ns/pid')}"
    except OSError:
        return None


def _foreign(d: dict[str, Any], ours: str | None) -> bool:
    """A session file from another pid namespace: its pid says nothing here (``is_live`` falls back to last_seen)."""
    theirs = d.get("pidDomain")
    return bool(theirs and ours and str(theirs) != ours)


def claude_sessions(with_dead: bool = False) -> list[dict[str, Any]]:
    """Every Claude Code session file whose process is alive (CC42: and is the same process, by ``procStart``):
    ``{"sessionId", "pid", "name"?}``. ``with_dead``: every file, each with ``_alive`` set (one scan for both)."""
    out: list[dict[str, Any]] = []
    try:
        files = list(sessions_dir().glob("*.json"))
    except OSError:
        return out
    ours = _pid_domain() if files else None
    for f in files:
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not d.get("sessionId") or _foreign(d, ours):
            continue
        ok = record_alive(d)
        if with_dead:
            out.append({**d, "_alive": ok})
        elif ok:
            out.append(d)
    return out


def states_of(records: list[dict[str, Any]]) -> dict[str, bool]:
    """{session id: alive} from ``claude_sessions(with_dead=True)``; a session with any live file is alive."""
    out: dict[str, bool] = {}
    for d in records:
        sid = str(d["sessionId"])
        out[sid] = out.get(sid, False) or bool(d.get("_alive"))
    return out


def process_states() -> dict[str, bool]:
    """CC42 Do 2: {session id: its process is alive} for every session with a session file. False: a file exists but
    its process ended or the pid was reused. A session with no file is not a key (``is_live`` then uses last_seen)."""
    return states_of(claude_sessions(with_dead=True))


def alive_session_ids() -> dict[str, bool]:
    """CC26 Do 3: the sessions whose process is alive, whatever their tracker file last saw. CC42: the full
    ``process_states`` map (``sid in`` it no longer means alive: use ``is_live``)."""
    return process_states()


def _alive_map(alive: Any) -> dict[str, bool]:
    if alive is None:
        return process_states()
    if isinstance(alive, dict):
        return alive
    return {str(sid): True for sid in alive}  # a plain set: its members are alive, the rest have no record


def is_live(s: dict[str, Any], now: float, alive: Any = None, stale_after: float = STALE_AFTER_S) -> bool:
    """CC42 Do 2, the one liveness rule (/cc, /sessions, holders): not ended, and its process alive (pid and
    ``procStart`` match), or no session file for it and seen within ``stale_after``. A session whose file names a dead
    or reused pid is not live, however recently it was seen."""
    if s.get("state") == "ended":
        return False
    state = _alive_map(alive).get(str(s.get("session_id")))
    if state is not None:
        return state
    return now - (_parse_iso(s.get("last_seen")) or 0) <= stale_after


def session_display_state(s: dict[str, Any], now: float, stale_after: float = STALE_AFTER_S,
                          alive: Any = None) -> str:
    state = str(s.get("state") or "?")
    if state != "ended" and not is_live(s, now, alive, stale_after):
        return "stale?"
    return "WAITING ON YOU" if state == "waiting_on_owner" else state


def live_session_ids(sessions: list[dict[str, Any]], now: float, stale_after: float = STALE_AFTER_S,
                     alive: Any = None) -> set[str]:
    """The live sessions by ``is_live`` (CC26 Do 3: a session waiting on the owner past 2 h is live while its process
    is; CC42: a dead or reused pid is not, even inside 2 h)."""
    alive = _alive_map(alive)
    return {str(s["session_id"]) for s in sessions if is_live(s, now, alive, stale_after)} | laptop_live_sids(now)


# --- laptop sessions (CC111): live by the server-stamped heartbeat ---------------------------------------------------

LAPTOP_LIVE_S = 600


def _tracker_base() -> Path:
    return Path(os.environ.get("SESSION_TRACKER_DIR") or str(Path.home() / ".claude" / "session-tracker"))


def laptop_heartbeat_path() -> Path:
    return _tracker_base() / "hosts" / "laptop.json"


def laptop_heartbeat() -> dict[str, Any] | None:
    """The newest laptop heartbeat the gateway stored (``received_at`` is server time), or None."""
    try:
        got = json.loads(laptop_heartbeat_path().read_text())
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def laptop_live_s() -> float:
    """``host.laptop_live_s`` from the tracker config (a positive number), else 600."""
    path = os.environ.get("SESSION_TRACKER_CONFIG") or str(_tracker_base() / "config.json")
    try:
        got = (json.loads(Path(path).read_text()).get("host") or {}).get("laptop_live_s")
    except (OSError, ValueError, AttributeError):
        got = None
    ok = isinstance(got, (int, float)) and not isinstance(got, bool) and got > 0
    return float(got) if ok else float(LAPTOP_LIVE_S)


def laptop_live_sids(now: float, hb: dict[str, Any] | None = None) -> set[str]:
    """The laptop sessions the newest heartbeat lists while it is at most ``laptop_live_s`` old; else none."""
    hb = laptop_heartbeat() if hb is None else hb
    got = _parse_iso((hb or {}).get("received_at"))
    if hb is None or got is None or now - got > laptop_live_s():
        return set()
    return {str(s.get("sid")) for s in hb.get("sessions") or [] if isinstance(s, dict) and s.get("sid")}


def laptop_session(meta: dict[str, Any]) -> str | None:
    """CC111: the laptop session a ``host: laptop`` running prompt belongs to. It stays held when the laptop goes
    offline: only ``--force`` (or CC117's adopt) takes it over, never a missing heartbeat."""
    sid = str(meta.get("session_id") or "")
    if str(meta.get("host") or "") != "laptop" or str(meta.get("status") or "") != "running" or not sid:
        return None
    return sid


def laptop_session_refusal(ref: str, meta: dict[str, Any], now: float) -> str:
    """CC111: what a claim, run or set of a laptop session's prompt is told, live or offline."""
    sid = laptop_session(meta) or str(meta.get("session_id") or "")
    hb = laptop_heartbeat()
    if sid in laptop_live_sids(now, hb or {}):
        state = "laptop live"
    elif hb and hb.get("received_at"):
        state = f"laptop offline since {hb['received_at']}"
    else:
        state = "no laptop heartbeat yet"
    return f'{ref} is held by laptop session {sid[:8]} ({state}); claim {ref} --force "<why>" takes it over'


def deploy_coordinator(spec: Any) -> dict[str, Any]:
    """CC42 Do 3: ``prompts.deploy_coordinator``, read the one way the restart gate and ``cc_holder`` share.

    ``{"mode": "command-center"}``: the gate is on and no session is exempt (restarts go through ``deploy-run``).
    ``{"session": "<id or 8+ char prefix>"}``: the gate is on; that session is exempt and holds /cc while live.
    A plain string (before CC42: a session name): ``cc_holder`` matches it by name; the gate stays off.
    Missing or anything else: off."""
    coord = spec.get("deploy_coordinator") if isinstance(spec, dict) else None
    if isinstance(coord, str) and coord.strip():
        return {"mode": "off", "session": None, "name": coord.strip()}
    if isinstance(coord, dict):
        sid = str(coord.get("session") or "").strip()
        if len(sid) >= 8:
            return {"mode": "session", "session": sid, "name": None}
        if str(coord.get("mode") or "").strip().lower() == "command-center":
            return {"mode": "command-center", "session": None, "name": None}
    return {"mode": "off", "session": None, "name": None}


def join(prompts: list[Prompt], sessions: list[dict[str, Any]], cfg: dict[str, Any], now: float,
         stale_after: float = STALE_AFTER_S, alive: Any = None) -> dict[str, list[dict[str, Any]]]:
    """{prompt rel: [run, …]} newest first. A session matches by ``prompt_file``, else by a ``task`` that says to run
    its prompt (a mention, ``look at X``, is no run: the view shows it unclaimed, CC8)."""
    runs: dict[str, list[dict[str, Any]]] = {}
    spec = prompts_cfg(cfg) or {}
    verbs = list(spec.get("claim_verbs") or ["run", "execute", "start"])
    by_rel = {p.rel for p in prompts}
    by_sid: dict[str, list[str]] = {}  # CC33: a session can hold 2+ prompts (live 11-13: HF20 and HF22, f01dc120)
    for p in prompts:
        if p.status == "running" and p.meta.get("session_id"):
            by_sid.setdefault(str(p.meta.get("session_id")), []).append(p.rel)
    alive = _alive_map(alive)  # CC43: the view passes the map it scanned once

    def run_of(s: dict[str, Any], sid: str) -> dict[str, Any]:
        seen = _parse_iso(s.get("last_seen")) or now
        return {"sid": sid, "sid8": sid[:8], "state": session_display_state(s, now, stale_after, alive),
                "age_s": max(0, int(now - seen)), "live": sid in live_session_ids([s], now, stale_after, alive),
                "branch": s.get("branch"), "worktree": s.get("worktree"), "last_commit": s.get("last_commit")}

    for s in sorted(sessions, key=lambda s: _parse_iso(s.get("last_seen")) or 0, reverse=True):
        sid = str(s["session_id"])
        rel = s.get("prompt_file")
        if not rel or rel not in by_rel:
            task = str(s.get("task") or "")
            rel = resolve_prompt(task, cfg, prompts) if claims_prompt(task, verbs) else None
        if rel and rel not in (s.get("released_prompts") or []):  # set back to pending/blocked by hand
            runs.setdefault(rel, []).append(run_of(s, sid))
        for own in by_sid.get(sid, []):  # the prompt's frontmatter names this session (claimed later or by hand)
            if own != rel:
                runs.setdefault(own, []).append(run_of(s, sid))
    _add_laptop_runs(prompts, runs, now)
    return runs


def _add_laptop_runs(prompts: list[Prompt], runs: dict[str, list[dict[str, Any]]], now: float) -> None:
    """CC121: a laptop session has no server tracker file, so a ``host: laptop`` running prompt whose session the
    fresh heartbeat lists gets a live run from that heartbeat; stale or absent, none (it reads ``stalled``). The
    worktree stays None: the heartbeat's ``cwd`` is a laptop path."""
    held = [(p, sid) for p in prompts if (sid := laptop_session(p.meta))]
    if not held:
        return
    hb = laptop_heartbeat()
    live = laptop_live_sids(now, hb or {})
    if not live:
        return
    got = _parse_iso((hb or {}).get("received_at")) or now
    entries = {str(e.get("sid")): e for e in (hb or {}).get("sessions") or [] if isinstance(e, dict)}
    for p, sid in held:
        if sid not in live or any(r.get("sid") == sid for r in runs.get(p.rel, [])):
            continue
        e = entries.get(sid) or {}
        runs.setdefault(p.rel, []).insert(0, {
            "sid": sid, "sid8": sid[:8], "state": "laptop", "age_s": max(0, int(now - got)), "live": True,
            "branch": e.get("branch") or None, "worktree": None, "last_commit": None})


_NAMED_PAREN = re.compile(r"\(\s*((?:[A-Za-z][\w-]*\s+)?)([A-Za-z][\w-]*\d[\w-]*)\s*,\s*#\d+\s*\)")
_NAMED_REF = re.compile(r"(?<![\w/.-])([a-z][a-z0-9-]*)/([A-Za-z][\w-]*\d[\w-]*)\b")


def prompt_named_in(subject: str, prompts: list[Prompt]) -> Prompt | None:
    """CC33 Do 4: the one prompt a commit subject names, as ``(Ops HF17, #1040)``, ``(HF17, #1040)`` or ``ops/HF17``;
    None when it names none, or more than one prompt fits (live 11-13: the HF17 merge was credited to HF14, the prompt
    the committing session held)."""
    def fits(word: str, ident: str) -> list[Prompt]:
        got = [p for p in prompts if str(p.id or "").lower() == ident.lower()]
        if word:
            w = word.strip().lower()
            got = [p for p in got if p.module == w or p.module.startswith(w + "-")
                   or f"/{w}/" in p.rel.lower() or os.path.basename(p.rel).lower().startswith(w + "-")]
        return got

    hits = {p.rel: p for m in _NAMED_PAREN.finditer(subject or "") for p in fits(m.group(1), m.group(2))}
    hits.update({p.rel: p for m in _NAMED_REF.finditer(subject or "") for p in fits(m.group(1), m.group(2))})
    return next(iter(hits.values())) if len(hits) == 1 else None


def effective_status(p: Prompt, runs: list[dict[str, Any]]) -> str:
    """The status written, except a ``running`` prompt no live session holds reads ``stalled``. CC41 Do 7: a live
    session never changes it (it was: pending/blocked + live → running); ``status_label`` adds the marker."""
    if p.status == "running":
        return "running" if any(r.get("live") for r in runs) else "stalled"
    return p.status


def work_status(p: Prompt, runs: list[dict[str, Any]]) -> str:
    """Who works on it, for planning only (next, top, overlap, the queue's running count): a pending or blocked prompt a
    live session works on counts as ``running`` there, so it is never offered to another session. Never shown as its
    status, never read by a guard (CC41 Do 7: that is ``effective_status``)."""
    status = effective_status(p, runs)
    return "running" if status in ("pending", "blocked") and any(r.get("live") for r in runs) else status


def status_label(p: Prompt, runs: list[dict[str, Any]], live: set[str] | None = None, short: bool = False) -> str:
    """The status as shown: ``effective_status`` plus `` · session live`` when a live session works on (or, by its
    ``session_id``, holds) a prompt that is not ``running`` (CC41 Do 7: ``deployed · session live``, never
    ``running``)."""
    status = effective_status(p, runs)
    holder = str(p.meta.get("session_id") or "")
    on_it = any(r.get("live") for r in runs) or bool(live and holder and holder in live)
    label = status + (" · live" if short else " · session live") if status != "running" and on_it else status
    branch = laptop_hold(p.meta) if status == "pending" else None  # CC108
    return f"{label} · laptop: {branch}" if branch else label


def is_backward(old: str, new: str) -> bool:
    """CC41 Do 2 (was CC34's list): a move back along ``ORDER`` undoes work, so it needs ``--force``; ``running →
    pending`` (giving a claim back) does not (owner 11-14). Sideways moves to blocked/skipped/superseded keep CC34's
    rules: out of superseded is always backward, and out of skipped back to running or pending."""
    if old == new:
        return False
    if old == "superseded":
        return True
    if old == "skipped":
        return new in ("running", "pending")
    if old in ORDER and new in ORDER:
        return ORDER.index(new) < ORDER.index(old) and (old, new) != ("running", "pending")
    return False


def live_holder(meta: dict[str, Any], live: set[str], me: str | None) -> str | None:
    """CC41 Do 3: the live session other than ``me`` that holds a prompt (its ``session_id``), else None. The one
    liveness test the holder check uses: ``live`` is ``view.live``, CC42's ``is_live`` rule."""
    sid = str(meta.get("session_id") or "")
    if not sid or sid == (me or ""):
        return None
    return sid if sid in live or laptop_session(meta) else None  # CC111: a laptop session holds while offline too


def laptop_hold(meta: dict[str, Any]) -> str | None:
    """CC108: the branch of a laptop hold (``holder: laptop`` on a pending prompt, set by ``claim --laptop``), else
    None. It has no session, so ``live_holder`` never sees it: every holder check asks this too."""
    if str(meta.get("holder") or "") != "laptop" or str(meta.get("status") or "pending") != "pending":
        return None
    return str(meta.get("branch") or "") or "?"


def laptop_refusal(ref: str, branch: str) -> str:
    """CC108: what a claim, run or set of a laptop-held prompt is told (``--force`` does not override it)."""
    return f"{ref} is held for laptop work on {branch}; adopt-branch {ref} takes it over"


# --- dependencies and project order (CC48) ------------------------------------------------------------


def dep_key(module: str, ref: Any) -> tuple[str, str]:
    """A ``depends_on``/``after`` ref as (module, id lower): ``crm/CRM6`` names another module's prompt, a bare
    ``CRM6`` one of the prompt's own module."""
    ref = str(ref).strip()
    if "/" in ref:
        mod, _, ident = ref.partition("/")
        return mod.strip().lower(), ident.strip().lower()
    return module, ref.lower()


def prompt_key(p: Prompt) -> tuple[str, str]:
    return p.module, (p.id or "").lower()


def dep_refs(p: Prompt, after: list[str] | None = None) -> list[str]:
    """The prompt's ``depends_on`` refs, then ``after`` (the caller's, from the body hints), once each."""
    deps = p.meta.get("depends_on") or []
    deps = deps if isinstance(deps, list) else [deps]
    return list(dict.fromkeys(str(d).strip() for d in [*deps, *(after or [])] if str(d).strip()))


def unmet_deps(module: str, refs: list[str], finished: set[tuple[str, str]],
               known: set[tuple[str, str]]) -> tuple[list[str], list[str]]:
    """(refs not finished yet, refs that name no prompt). A ref that names no prompt never clears (CC48 Do 2:
    ``waits on crm/CRM99 (no such prompt)``, never a silent pass)."""
    waits, missing = [], []
    for ref in refs:
        key = dep_key(module, ref)
        if key in finished:
            continue
        (waits if key in known else missing).append(ref)
    return waits, missing


def waits_text(waits: list[str], missing: list[str]) -> str:
    """``waits on A, B (not done); waits on crm/CRM99 (no such prompt)``; "" when nothing is unmet."""
    parts = ([f"waits on {', '.join(waits)} (not done)"] if waits else []) + (
        [f"waits on {', '.join(missing)} (no such prompt)"] if missing else [])
    return "; ".join(parts)


def project_holds(prompts: list[Prompt], status: dict[str, str], rules: Any, after_of: Any = None) -> dict[str, Any]:
    """CC48 Do 3: the prompts the tracker's ``prompts.project_order`` rules hold back, and each rule's state.

    A rule ``{first: crm, then: engine, only: [EC2, ...], until: [CRM12, ...]}`` holds the open ``then`` prompts named
    in ``only`` (the whole module when omitted) until every ``until`` prompt of ``first`` (every prompt of it when
    omitted) is finished (done or deployed, as for ``depends_on``). Deadlock guard: a prompt an open ``until`` prompt
    waits on, directly or through others, in any module, is never held (``not held: crm needs it (CRM16)``).
    ``status``: rel -> status; ``after_of(p)``: the prompt's ``after`` refs (default: its ``after`` key).
    Returns ``{"held": {rel: why}, "exempt": {rel: why}, "rules": [state per rule]}``."""
    out: dict[str, Any] = {"held": {}, "exempt": {}, "rules": []}
    if not isinstance(rules, list):
        return out
    live = [p for p in prompts if not p.legacy and p.has_frontmatter and p.id]
    by_key = {prompt_key(p): p for p in live}
    finished = {k for k, p in by_key.items() if status.get(p.rel, p.status) in FINISHED}

    def after(p: Prompt) -> list[str]:
        if after_of is not None:
            return list(after_of(p))
        a = p.meta.get("after") or []
        return [str(x) for x in (a if isinstance(a, list) else [a])]

    for rule in rules:
        if not isinstance(rule, dict) or not rule.get("first") or not rule.get("then"):
            continue
        first, then = str(rule["first"]).lower(), str(rule["then"]).lower()
        until_ids = [str(x).strip().lower() for x in rule.get("until") or [] if str(x).strip()]
        until = ([(first, i) for i in dict.fromkeys(until_ids)] if until_ids else
                 [prompt_key(p) for p in live if p.module == first and p.status not in NOT_COUNTED])
        missing = [k[1].upper() for k in until if k not in by_key]
        open_keys = [k for k in until if k not in finished]
        open_ids = [by_key[k].id if k in by_key else k[1].upper() for k in open_keys]
        needed: dict[tuple[str, str], str] = {}  # what the open until prompts wait on: key -> the until prompt
        stack = [(k, by_key[k].id or k[1]) for k in open_keys if k in by_key]
        while stack:
            k, root = stack.pop()
            p = by_key.get(k)
            if p is None:
                continue
            for ref in dep_refs(p, after(p)):
                d = dep_key(p.module, ref)
                if d not in needed and d not in finished and d not in until:
                    needed[d] = root
                    stack.append((d, root))
        only = [str(x).strip().lower() for x in rule.get("only") or [] if str(x).strip()]
        why = f"held: {first} first ({len(open_keys)} of {len(until)} open)" + (
            f" (no such prompt: {', '.join(missing)})" if missing else "")
        held, exempt = [], []
        for p in live if open_keys else []:
            if p.module != then or (only and (p.id or "").lower() not in only):
                continue
            if status.get(p.rel, p.status) not in ("pending", "blocked"):  # a started one is not held back
                continue
            k = prompt_key(p)
            if k in needed:
                out["exempt"].setdefault(p.rel, f"not held: {first} needs it ({needed[k]})")
                exempt.append(p.id)
            else:
                out["held"].setdefault(p.rel, why)
                held.append(p.id)
        out["rules"].append({"first": first, "then": then, "only": [x.upper() for x in only], "open": len(open_keys),
                             "total": len(until), "open_ids": open_ids, "missing": missing, "held": held,
                             "exempt": exempt, "why": why})
    return out


def progress(prompts: list[Prompt], runs: dict[str, list[dict[str, Any]]], rules: Any = None) -> list[dict[str, Any]]:
    """One summary per module, sorted by module name. CC48: ``next`` resolves ``<module>/<ID>`` deps across modules
    and skips a prompt the ``project_order`` ``rules`` hold back."""
    mods: dict[str, dict[str, Any]] = {}
    for p in prompts:
        m = mods.setdefault(p.module, {"module": p.module, "total": 0, "finished": 0, "counts": {},
                                       "running": [], "stalled": [], "blocked": [], "active": [], "next": None,
                                       "prompts": []})
        status = effective_status(p, runs.get(p.rel, []))
        m["prompts"].append((p, status))
        m["counts"][status] = m["counts"].get(status, 0) + 1
        if status not in NOT_COUNTED:
            m["total"] += 1
        if status in FINISHED:
            m["finished"] += 1
        if status == "running":
            live = [r for r in runs.get(p.rel, []) if r.get("live")]
            m["running"].append((p, live[0] if live else None))
        elif status == "stalled":
            m["stalled"].append(p)
        elif status == "blocked":
            m["blocked"].append(p)
        if status not in ("running", "stalled"):  # a live session on an on-branch / on-main / … prompt (CC8: A06)
            live = [r for r in runs.get(p.rel, []) if r.get("live")]
            if live:
                m["active"].append((p, live[0]))
    status = {p.rel: s for m in mods.values() for p, s in m["prompts"]}
    finished = {prompt_key(p) for p in prompts if p.id and status[p.rel] in FINISHED}
    held = project_holds(prompts, status, rules)["held"] if rules else {}
    for m in mods.values():
        for p, s in sorted(m["prompts"], key=lambda ps: (_order_key(ps[0].order), ps[0].name)):
            if s != "pending" or p.rel in held or laptop_hold(p.meta):  # CC108: the laptop's
                continue
            if all(dep_key(p.module, d) in finished for d in dep_refs(p)) and not any(
                    r.get("live") for r in runs.get(p.rel, [])):  # CC41: a live session works on it already
                m["next"] = p
                break
    return [mods[k] for k in sorted(mods)]


# --- status changes ----------------------------------------------------------------------------------


class _PromptLock:
    def __init__(self, lock_dir: Path, rel: str) -> None:
        import hashlib

        lock_dir.mkdir(parents=True, exist_ok=True)
        self.path = lock_dir / f"prompt-{hashlib.sha1(rel.encode()).hexdigest()[:12]}.lock"
        self.fd = -1

    def __enter__(self) -> _PromptLock:
        import fcntl

        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: object) -> None:
        os.close(self.fd)


def _spec(cfg_or_spec: dict[str, Any]) -> dict[str, Any]:
    """Accept the whole tracker config or just its ``prompts`` block."""
    spec = prompts_cfg(cfg_or_spec) or cfg_or_spec
    if not spec.get("repo"):
        raise ValueError("prompts config needs 'repo' and 'root'")
    return spec


def _lock_dir(spec: dict[str, Any]) -> Path:
    base = os.environ.get("SESSION_TRACKER_DIR") or str(Path.home() / ".claude" / "session-tracker")
    return Path(str(spec.get("lock_dir") or base)) / ".locks"


def mark_running(spec: dict[str, Any], rel: str, sid: str, live_sids: set[str],
                 extra: dict[str, Any] | None = None, laptop_ok: bool = False) -> str | None:
    """Claim a prompt for a session. Returns the previous status, or None when it was not claimable.

    Claimable: ``pending``, ``blocked``, no frontmatter, or ``running`` for a session that is no longer live.
    A prompt never moves backwards from on-branch/on-main/deployed/done/skipped/superseded. CC108: a laptop-held one
    only with ``laptop_ok`` (``adopt-branch``); CC111: so is another laptop session's running one (a forced claim).
    """
    spec = _spec(spec)
    path = Path(str(spec["repo"])) / rel
    with _PromptLock(_lock_dir(spec), rel):
        meta, _, _ = parse_frontmatter(_read_head(path))
        prev = str(meta.get("status") or "pending")
        if prev == "running" and str(meta.get("session_id") or "") in live_sids:
            return None
        if laptop_hold(meta) and not laptop_ok:
            return None
        if laptop_session(meta) not in (None, sid) and not laptop_ok:  # CC111: a forced claim only
            return None
        if prev not in ("pending", "blocked", "running"):
            return None
        new = write_meta(path, {"status": "running", "session_id": sid, "updated": _now_iso(), **(extra or {})},
                         expect={"status": (None, "", prev)})
    return prev if new is not None else None


def set_laptop_hold(spec: dict[str, Any], rel: str, branch: str | None) -> dict[str, Any] | None:
    """CC108: write a laptop hold (``holder: laptop``, ``branch``; the prompt must be pending and not held) or, with
    ``branch`` None, remove one (both keys). The new meta, or None when the prompt changed underneath."""
    spec = _spec(spec)
    path = Path(str(spec["repo"])) / rel
    with _PromptLock(_lock_dir(spec), rel):
        if branch:
            return write_meta(path, {"holder": "laptop", "branch": branch, "updated": _now_iso()},
                              expect={"status": (None, "", "pending"), "holder": (None, "")})
        return write_meta(path, {"holder": None, "branch": None, "updated": _now_iso()},
                          expect={"holder": ("laptop",)})


def take_over(spec: dict[str, Any], rel: str, sid: str, live_sids: set[str],
              extra: dict[str, Any] | None = None) -> str | None:
    """Hand an on-branch/on-main/deployed prompt to a new session (CC14): ``session_id`` becomes ``sid``, the old one
    goes into ``previous_sessions``, the status stays. None when the status is not one of ``TAKEOVER`` or its
    session is still live (it hands over itself, or is gone first)."""
    spec = _spec(spec)
    path = Path(str(spec["repo"])) / rel
    with _PromptLock(_lock_dir(spec), rel):
        meta, _, _ = parse_frontmatter(_read_head(path))
        prev = str(meta.get("status") or "")
        old = str(meta.get("session_id") or "")
        if prev not in TAKEOVER or (old and old != sid and old in live_sids):
            return None
        before = meta.get("previous_sessions")
        hist = [str(x) for x in before] if isinstance(before, list) else ([str(before)] if before else [])
        if old and old != sid and old not in hist:
            hist.append(old)
        new = write_meta(path, {"session_id": sid, "previous_sessions": hist or None, "updated": _now_iso(),
                                **(extra or {})},
                         expect={"status": (prev,), "session_id": (meta.get("session_id"),)})
    return prev if new is not None else None


def set_status(spec: dict[str, Any], rel: str, status: str, clear: list[str] | tuple[str, ...] = (),
               expect: dict[str, tuple] | None = None, place_it: bool = False, **fields: Any) -> dict[str, Any]:
    """Write ``status`` and the given fields (None = leave alone); ``clear`` names keys to remove.

    ``commit`` appends to the ``commits`` list (the older ``commit`` key is folded in and dropped).
    ``expect`` (as in ``write_meta``) makes the write conditional, for callers that decided on an older read.
    ``place_it`` (CC41 Do 6) also files it under Pending/ or Completed/ inside the same lock; the meta then carries
    the result under the key ``_placed``: (its path now, the paths a commit must name).
    """
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}; one of {', '.join(STATUSES)}")
    if {"status", "updated"} & set(clear):
        raise ValueError("--clear can't remove status or updated")
    commit = fields.pop("commit", None)
    now = _now_iso()
    updates: dict[str, Any] = {"status": status, "updated": now, "todo": None}  # setting a status confirms it
    updates.update({k: v for k, v in fields.items() if v is not None})
    updates.update({k: None for k in clear})
    spec = _spec(spec)
    path = Path(str(spec["repo"])) / rel
    with _PromptLock(_lock_dir(spec), rel):
        old, _, _ = parse_frontmatter(_read_head(path))
        stages = old.get("stages") if isinstance(old.get("stages"), dict) else {}
        # CC26 Do 5: when each stage was reached; CC35: a re-set of the same status keeps that time (a re-run is a no-op)
        same = str(old.get("status") or "") == status and stages.get(status)
        updates["stages"] = {**stages, status: stages[status] if same else now}
        if commit:
            new = commits_of({"commit": commit}) or [str(commit)]
            updates["commits"] = list(dict.fromkeys(commits_of(old) + new))
            updates["commit"] = None
        meta = write_meta(path, updates, expect=expect)
        if meta is not None and place_it:
            meta["_placed"] = _place(spec, rel, status)
    if meta is None:
        raise OSError(f"{rel} changed while writing (or no longer {expect}); not written")
    return meta


def add_commits(spec: dict[str, Any], rel: str, shas: list[str]) -> list[str]:
    """Append ``shas`` (9 characters) to a prompt's ``commits`` list; status and ``updated`` stay as they are.

    The session tracker calls it with the commits a claimed session made. A prompt filed elsewhere since the claim
    is found through ``_moved.json``. Returns the shas added (none already listed, by prefix either way).
    """
    spec = _spec(spec)
    repo = Path(str(spec["repo"]))
    if not (repo / rel).exists():
        rel = moved_map(spec).get(rel, rel)
    path = repo / rel
    with _PromptLock(_lock_dir(spec), rel):
        meta, _, _ = parse_frontmatter(_read_head(path))
        have = commits_of(meta)
        new = [s[:9] for s in shas if not any(h.startswith(s[:9]) or s.startswith(h) for h in have)]
        new = list(dict.fromkeys(new))
        if not new:
            return []
        if write_meta(path, {"commits": have + new, "commit": None}) is None:
            raise OSError(f"{rel} changed while writing; commits not added")
    return new


def commit_prompt_files(spec: dict[str, Any], rels: list[str], message: str, attempts: int = 3) -> str | None:
    """``git commit -m <message> -- <rels>`` in the prompts repo (a pathspec commit, never ``add -A``).

    Retries on a busy index. Returns the new commit's sha, or None when nothing was committed.
    """
    import subprocess
    import time

    repo = str(_spec(spec)["repo"])
    for i in range(attempts):
        try:
            p = subprocess.run(["git", "-C", repo, "commit", "-q", "-m", message, "--", *rels],
                               capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return None
        if p.returncode == 0:
            out = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
            return out.stdout.strip() or None
        if "index.lock" in (p.stderr or "") and i + 1 < attempts:
            time.sleep(0.5 * (i + 1))
            continue
        return None
    return None
