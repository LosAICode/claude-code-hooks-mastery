#!/usr/bin/env python3
"""CC118 (2026-12-06): the server side of the laptop's memory sync, behind the CC111 gateway's ``memory-pull`` and
``memory-ingest`` (``scripts/cc_remote.py``). The server's memory folder stays the master copy; the laptop pushes what
its sessions wrote (``scripts/memory_sync.py``), then mirrors this folder.

``memory-ingest`` takes one file, ``{name, base, content_b64, index_line}``, under ``<tracker>/memory-ingest.lock``:

    no server file, no base            new: written (temp → link), its index line added at the top of "## Current work"
    server bytes equal the content     same: nothing written
    server sha equals base             replaced (temp → os.replace, refused if the file moved since the read)
    anything else                      conflict: the laptop copy is kept as <stem>.laptop-<YYYYMMDD-HHMM>.md, the
                                       server file is untouched, one owner-inbox line (a retry reuses the copy)

``MEMORY.md``, ``memory_index_more.md`` and ``memory_index_archive.md`` are never sent whole: ``memory-ingest --index``
takes the laptop's added and removed ``MEMORY.md`` lines. An added line whose file has no line yet is added; a reworded
line (its file already has one) and every removed line are reported (reply + owner inbox), never applied. Every index
write is read → temp → os.replace (``memory_trim._atomic_write``; ``open(p, 'w')`` truncated it on 11-19), retried 3
times when a server session wrote meanwhile, and refused if the new text lacks any line the old one had.

How server sessions write memory does not change: they never take the lock.
"""
from __future__ import annotations

import base64
import binascii
import fcntl
import hashlib
import io
import json
import os
import re
import stat
import tarfile
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import IO, Any, Iterator

INDEX_FILES = ("MEMORY.md", "memory_index_more.md", "memory_index_archive.md")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.md")  # what the laptop may send
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}")  # what the manifest lists and a pull may name
SHA = re.compile(r"[0-9a-f]{64}")
LINK = re.compile(r"\]\(([^)\s/]+\.md)\)")
CONTENT_MAX = 512 * 1024
REQUEST_MAX = 1024 * 1024
PULL_NAMES_MAX = 200
LINES_MAX = 500
LINE_MAX = 1000
TRIES = 3
STEM_MAX = 120
OWNER_INBOX = "owner-inbox"  # prompt_next.OWNER_INBOX (not imported: it loads the whole command center)
FROM = "laptop memory sync (CC118)"


class Refused(Exception):
    """The one line the laptop is told; nothing was written."""


def memory_dir() -> Path:
    """``CC_MEMORY_DIR`` (tests, the proof), else the folder of the usage config's ``memory_md`` (as memory_trim)."""
    env = os.environ.get("CC_MEMORY_DIR")
    if env:
        return Path(env)
    import memory_trim

    md = memory_trim._usage_cfg().get("memory_md") or memory_trim.DEFAULT_MEMORY_MD
    return Path(os.path.expanduser(str(md))).parent


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def names(memdir: Path) -> list[str]:
    """The top-level regular files: no dot names (``.git``, temp files), no symlinks, no folders."""
    out = []
    with os.scandir(memdir) as it:
        for e in it:
            if FILE_NAME.fullmatch(e.name) and e.is_file(follow_symlinks=False):
                out.append(e.name)
    return sorted(out)


def _entry(name: str, data: bytes, st: os.stat_result) -> dict[str, Any]:
    return {"name": name, "sha256": sha256(data), "size": len(data), "mtime": st.st_mtime,
            "mtime_ns": st.st_mtime_ns}


def _read(path: Path) -> tuple[bytes, os.stat_result] | None:
    """The bytes and the stat taken before them; None when gone or not a regular file."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            return None
        return path.read_bytes(), st
    except FileNotFoundError:
        return None


def manifest(memdir: Path) -> list[dict[str, Any]]:
    out = []
    for n in names(memdir):
        got = _read(memdir / n)
        if got:
            out.append(_entry(n, *got))
    return out


def pull(memdir: Path, wanted: list[str], manifest_only: bool, out: IO[bytes]) -> None:
    """The manifest as one JSON line, or a tar: ``.manifest.json`` first, then the named files that exist. Each file
    is read once, so a member's bytes always match its manifest line."""
    if manifest_only:
        out.write((json.dumps({"files": manifest(memdir)}) + "\n").encode())
        return
    present = set(names(memdir))
    files = []
    for n in dict.fromkeys(wanted):
        got = _read(memdir / n) if n in present else None
        if got:
            files.append((n, got[0], _entry(n, *got)))
    with tarfile.open(fileobj=out, mode="w|") as tar:
        head = json.dumps({"files": [e for _, _, e in files]}).encode()
        info = tarfile.TarInfo(".manifest.json")
        info.size, info.mtime = len(head), int(time.time())
        tar.addfile(info, io.BytesIO(head))
        for n, data, e in files:
            info = tarfile.TarInfo(n)
            info.size, info.mtime, info.mode = len(data), int(e["mtime"]), 0o644
            tar.addfile(info, io.BytesIO(data))


@contextmanager
def _locked() -> Iterator[None]:
    from session_tracker import tracker_dir

    d = tracker_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "memory-ingest.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _create(path: Path, data: bytes) -> None:
    """A new file, atomically and never over an existing one: temp → fsync → ``os.link`` (FileExistsError if it is
    there by now). The temp is always removed."""
    fd, tmp = tempfile.mkstemp(prefix=".memsync-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.link(tmp, str(path))
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _notify(text: str, ref: str) -> bool:
    import prompt_inbox

    try:
        prompt_inbox.send(OWNER_INBOX, "memory", text, ref=ref, frm=FROM)
        return True
    except (OSError, ValueError):
        return False


def _check(req: Any) -> tuple[str, str | None, bytes, str | None]:
    if not isinstance(req, dict):
        raise Refused("want a JSON object {name, base, content_b64, index_line}")
    name = req.get("name")
    if name in INDEX_FILES:
        raise Refused(f"{name}: an index file is never sent whole (its lines go with --index)")
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise Refused(f"name {str(name)[:80]!r}: a flat memory file name (letters, digits, . _ -; ends .md)")
    base = req.get("base")
    if base is not None and not (isinstance(base, str) and SHA.fullmatch(base)):
        raise Refused(f"{name}: base is a sha256 (64 hex) or null")
    raw = req.get("content_b64")
    if not isinstance(raw, str):
        raise Refused(f"{name}: content_b64 missing")
    if len(raw) > (CONTENT_MAX * 4) // 3 + 8:
        raise Refused(f"{name}: content over {CONTENT_MAX} bytes")
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise Refused(f"{name}: content_b64 is not base64") from None
    if len(data) > CONTENT_MAX:
        raise Refused(f"{name}: content over {CONTENT_MAX} bytes")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(f"{name}: content is not UTF-8") from None
    line = req.get("index_line")
    ok = isinstance(line, str) and _entry_line(line) and _target(line) == name
    return name, base, data, line if ok else None


def _entry_line(line: Any) -> bool:
    return isinstance(line, str) and line.startswith("- ") and "\n" not in line and "\r" not in line \
        and len(line) <= LINE_MAX


def lines_of(text: str) -> list[str]:
    """An index's lines, split on newlines only (``splitlines`` also splits on U+2028 and friends)."""
    return text.split("\n")


def _target(line: str) -> str | None:
    m = LINK.search(line)
    return m.group(1) if m else None


def default_line(name: str, data: bytes) -> str:
    """``- [<frontmatter name>](<file>) — <description>`` from the file's frontmatter (the file's stem without one)."""
    fm: dict[str, str] = {}
    text = data.decode("utf-8", "replace")
    if text.startswith("---\n"):
        for ln in text[4:].split("\n---", 1)[0].splitlines():
            key, sep, value = ln.partition(":")
            if sep and key in ("name", "description") and not ln.startswith(" "):
                fm[key] = value.strip().strip("\"'")
    title = (fm.get("name") or name[:-3]).replace("]", ")")[:120]
    desc = " ".join(fm.get("description", "").split())[:300]
    return f"- [{title}]({name})" + (f" — {desc}" if desc else "")


def ingest(memdir: Path, req: Any, now: float | None = None) -> dict[str, Any]:
    """One laptop file (see the module doc); the reply. Raises Refused (nothing written)."""
    name, base, data, line = _check(req)
    now = time.time() if now is None else now
    digest = sha256(data)
    path = memdir / name
    with _locked():
        for _ in range(TRIES):
            if os.path.lexists(path) and not path.is_file() or path.is_symlink():
                raise Refused(f"{name}: not a regular file on the server")
            got = _read(path)
            cur = got[0] if got else None
            if cur is not None and sha256(cur) == digest:
                return {"name": name, "result": "same"}
            if cur is None and base is None:
                try:
                    _create(path, data)
                except FileExistsError:
                    continue  # a server session wrote it meanwhile: decide again
                idx = _apply_index(memdir, [line or default_line(name, data)], [])
                status = ("added" if idx["added"] else "present" if idx["present"] else
                          (idx["not_applied"][0]["why"] if idx["not_applied"] else "; ".join(idx["notes"])))
                return {"name": name, "result": "new", "index": status}
            if got is not None and base == sha256(cur):
                import memory_trim

                try:
                    memory_trim._atomic_write(path, data.decode("utf-8"), got[1].st_mtime_ns)
                except (memory_trim.Raced, FileNotFoundError):
                    continue  # written or deleted meanwhile: decide again
                return {"name": name, "result": "replaced"}
            why = ("deleted on the server" if cur is None else "also written on the server" if base is None
                   else "changed on the server since the laptop's copy")
            return _conflict(memdir, name, data, now, why)
    raise Refused(f"{name}: the server copy kept changing during the ingest; send it again")


def _conflict(memdir: Path, name: str, data: bytes, now: float, why: str) -> dict[str, Any]:
    stem = name[:-3][:STEM_MAX]  # the copy's name still fits NAME, so later laptop edits to it can be sent
    for p in sorted(memdir.glob(f"{stem}.laptop-*.md")):
        got = _read(p)
        if got and got[0] == data:
            return {"name": name, "result": "conflict", "kept_as": p.name, "reported": False}
    stamp = datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M")
    for n in range(1, 100):
        kept = f"{stem}.laptop-{stamp}{'' if n == 1 else f'-{n}'}.md"
        try:
            _create(memdir / kept, data)
            break
        except FileExistsError:
            continue
    else:
        raise Refused(f"{name}: 99 laptop copies this minute; send it again later")
    reported = _notify(f"memory sync: {name} was edited on the laptop but {why}. The server's file is untouched; the "
                       f"laptop's version is kept as {kept}. Compare them and fold what matters into {name} by hand.",
                       name)
    return {"name": name, "result": "conflict", "kept_as": kept, "reported": reported}


def _insert(text: str, new: list[str]) -> str:
    """``new`` at the top of "## Current work" (after the ``- open work`` pointer when it is first); every other byte
    as it was. ValueError when there is no such heading."""
    import memory_trim

    head, pre, entries, tail = memory_trim.split_section(text)
    at = 1 if entries and memory_trim._is_pointer(entries[0]) else 0
    entries[at:at] = [ln + "\n" for ln in new]
    return head + "".join(pre) + "".join(entries) + tail


def _apply_index(memdir: Path, added: list[Any], removed: list[Any]) -> dict[str, Any]:
    import memory_trim

    path = memdir / "MEMORY.md"
    out: dict[str, Any] = {"added": [], "present": 0, "not_applied": [], "notes": []}
    for _ in range(TRIES):
        out = {"added": [], "present": 0, "not_applied": [], "notes": []}
        got = _read(path)
        if got is None:
            out["notes"].append("no MEMORY.md on the server: index left alone")
            return out
        try:
            text = got[0].decode("utf-8")
        except UnicodeDecodeError:
            out["notes"].append("MEMORY.md on the server is not UTF-8: index left alone")
            return out
        have = lines_of(text)
        linked = {t for t in map(_target, have) if t}
        new: list[str] = []
        for line in added:
            if not _entry_line(line):
                out["not_applied"].append({"line": str(line)[:LINE_MAX], "why": "not one index entry line"})
            elif line in have or line in new:
                out["present"] += 1
            elif _target(line) is None:
                out["not_applied"].append({"line": line, "why": "links no memory file"})
            elif _target(line) in linked:
                out["not_applied"].append({"line": line, "why": f"{_target(line)} already has a line"})
            elif not (memdir / _target(line)).is_file():
                out["not_applied"].append({"line": line, "why": f"{_target(line)} is not on the server"})
            else:
                new.append(line)
                linked.add(_target(line))
        out["not_applied"] += [{"line": ln[:LINE_MAX], "why": "removed on the laptop"}
                               for ln in removed if isinstance(ln, str) and ln in have]
        if not new:
            return out
        try:
            new_text = _insert(text, new)
        except ValueError:
            out["notes"].append("no '## Current work' heading in MEMORY.md: index left alone")
            return out
        if Counter(have) - Counter(lines_of(new_text)):
            out["notes"].append("the index write would drop a line: nothing written")
            return out
        try:
            memory_trim._atomic_write(path, new_text, got[1].st_mtime_ns)
        except memory_trim.Raced:
            continue  # a server session wrote MEMORY.md meanwhile: read it again
        out["added"] = new
        return out
    out["notes"].append(f"MEMORY.md changed {TRIES} times during the ingest: index left alone (sync again)")
    return out


def ingest_index(memdir: Path, req: Any, now: float | None = None) -> dict[str, Any]:
    """The laptop's ``MEMORY.md`` edits since its last pull, ``{added: [...], removed: [...]}``; the reply."""
    if not isinstance(req, dict):
        raise Refused("--index wants a JSON object {added: [...], removed: [...]}")
    added, removed = req.get("added") or [], req.get("removed") or []
    if not isinstance(added, list) or not isinstance(removed, list):
        raise Refused("--index: added and removed are lists of lines")
    if len(added) > LINES_MAX or len(removed) > LINES_MAX:
        raise Refused(f"--index: over {LINES_MAX} lines")
    with _locked():
        out = _apply_index(memdir, added, removed)
    out["result"] = "index"
    if out["not_applied"]:
        shown = "\n".join(f"  {n['why']}: {n['line'][:200]}" for n in out["not_applied"][:10])
        more = len(out["not_applied"]) - 10
        out["reported"] = _notify("memory sync: laptop edits to MEMORY.md that were not applied (the server's index "
                                  f"is unchanged; apply by hand if wanted):\n{shown}"
                                  + (f"\n  … and {more} more" if more > 0 else ""), "MEMORY.md")
    return out
