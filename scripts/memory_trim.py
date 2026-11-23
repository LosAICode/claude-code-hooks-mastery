#!/usr/bin/env python3
"""CC50 (2026-11-22): trim MEMORY.md's "Current work" to its cap, moving lines to memory_index_more.md.

MEMORY.md is loaded on every call; its cap is the usage cache's (``prompts.usage.memory_md_cap_kb``, 10 KB). Owner
11-22: done lines move out first, then the OLDEST lines that still have steps owed (``/cc work`` tracks those), until
MEMORY.md is at or under the cap. ``- open work: /cc work`` stays as the first line of "Current work".

A line is done when every ``#<issue>`` in it is a prompt whose status is done/superseded/skipped; with no issue, when
a prompt ID in its title names exactly one prompt and that one is done; or when its memory file says
``metadata.status: done|superseded``. Moved lines go under ``## Moved <MM-DD>`` at the end of memory_index_more.md.

Only "Current work" changes. No memory file is ever deleted. ``/cc`` never calls this (it reports the size only).
Dry run by default; ``--apply`` writes: a memory-git snapshot of both files, then each file read → temp → os.replace
(never ``open(p, 'w')``: it truncated the index on 11-19), refused if either changed since the read.

    memory_trim.py              what would move, and the bytes before/after
    memory_trim.py --apply      do it (the nightly chain runs this: night_launch.sh)

Exit 0 at or under the cap, 1 cap not reached (what could move did), 2 error or a raced write (nothing written).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "utils"))

POINTER = "- open work: /cc work"
SECTION = "## Current work"
DONE_STATUSES = {"done", "superseded", "skipped"}
DEFAULT_MEMORY_MD = "~/.claude/projects/-opt-claude-code-hooks-mastery/memory/MEMORY.md"
MORE_NAME = "memory_index_more.md"

_TITLE = re.compile(r"\*\*\[(.*?)\]\(([^)\s]+)\)")
_ISSUE = re.compile(r"(?<![\w&/])#(\d{2,6})\b")
_ID_TOKEN = re.compile(r"\b([A-Za-z]{1,6}\d[A-Za-z0-9]*)\b")
_TITLE_DAY = re.compile(r"\b(\d{2})-(\d{2})\b")
_FILE_DAY = re.compile(r"_(\d{4})_(\d{2})_(\d{2})")
_META_STATUS = re.compile(r"^\s+status:\s*[\"']?(done|superseded)[\"']?\s*$", re.M)


class Raced(Exception):
    """A file changed between the read and the write: another session edited it."""


@dataclass
class Plan:
    memory: str
    more: str
    moved: list[str] = field(default_factory=list)  # in their MEMORY.md order (as appended)
    order: list[str] = field(default_factory=list)  # in the order they were chosen
    reasons: dict[str, str] = field(default_factory=dict)
    reached: bool = True
    before: int = 0
    after: int = 0


def cap_bytes(ucfg: dict[str, Any] | None) -> int:
    """The cap as ``usage_cache.memory_over`` reads it: over when bytes > cap KB × 1000."""
    return int(float((ucfg or {}).get("memory_md_cap_kb") or 10) * 1000)


def split_section(text: str) -> tuple[str, list[str], list[str], str]:
    """(head through the ``## Current work`` line, lines before the first entry, entries, the rest from the
    section's trailing blank lines on). An entry is a ``- `` line plus every line under it up to the next ``- ``."""
    lines = text.splitlines(keepends=True)
    try:
        start = next(i for i, ln in enumerate(lines) if ln.rstrip("\n") == SECTION)
    except StopIteration as e:
        raise ValueError(f"no '{SECTION}' heading") from e
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    body = lines[start + 1:end]
    cut = len(body)
    while cut and not body[cut - 1].strip():
        cut -= 1
    tail = "".join(body[cut:] + lines[end:])
    pre: list[str] = []
    entries: list[str] = []
    for ln in body[:cut]:
        if ln.startswith("- "):
            entries.append(ln)
        elif entries:
            entries[-1] += ln  # indented, blank or stray text under an entry stays with it (order kept)
        else:
            pre.append(ln)
    last = entries or pre
    if last and not last[-1].endswith("\n"):
        last[-1] += "\n"  # the file ended without a newline right after the section
    return "".join(lines[:start + 1]), pre, entries, tail


def _is_pointer(entry: str) -> bool:
    return entry.split("\n", 1)[0].strip() == POINTER


def _memory_file(entry: str, memdir: Path) -> Path | None:
    m = _TITLE.search(entry)
    if not m or "/" in m.group(2) or not m.group(2).endswith(".md"):
        return None
    return memdir / m.group(2)


def _index(prompts: Iterable[Any]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    by_issue: dict[str, list[str]] = {}
    by_id: dict[str, list[str]] = {}
    for p in prompts:
        status = str(getattr(p, "status", "") or "").lower()
        issue = str((getattr(p, "meta", None) or {}).get("issue") or "").strip().lstrip("#")
        if issue:
            by_issue.setdefault(issue, []).append(status)
        pid = str(getattr(p, "id", "") or "").strip()
        if pid:
            by_id.setdefault(pid.lower(), []).append(status)
    return by_issue, by_id


def done_reason(entry: str, by_issue: dict[str, list[str]], by_id: dict[str, list[str]], memdir: Path) -> str | None:
    """Why the entry counts as done, or None."""
    f = _memory_file(entry, memdir)
    if f is not None:
        try:
            head = f.read_text(errors="replace")[:4096]
        except OSError:
            head = ""
        if head.startswith("---"):
            fm = head.split("\n---", 1)[0]
            m = _META_STATUS.search(fm)
            if m:
                return f"done: {f.name} metadata.status {m.group(1)}"
    issues = list(dict.fromkeys(_ISSUE.findall(entry.split("\n", 1)[0])))
    if issues:
        statuses = [by_issue.get(i) for i in issues]
        if all(s and all(x in DONE_STATUSES for x in s) for s in statuses):
            return "done: " + " ".join(f"#{i} {by_issue[i][0]}" for i in issues)
        return None
    m = _TITLE.search(entry)
    title = m.group(1) if m else ""
    hits = [(t, by_id[t.lower()]) for t in dict.fromkeys(_ID_TOKEN.findall(title)) if t.lower() in by_id]
    if hits and all(len(s) == 1 and s[0] in DONE_STATUSES for _, s in hits):
        return "done: " + " ".join(f"{t} {s[0]}" for t, s in hits)
    return None


def age_of(entry: str, memdir: Path, today: date) -> date:
    """The line's day: its title's last ``MM-DD``, else its file name's ``_YYYY_MM_DD``, else the file's mtime,
    else today (unknown = newest, so it moves last)."""
    m = _TITLE.search(entry)
    title, fname = (m.group(1), m.group(2)) if m else (entry.split("\n", 1)[0], "")
    fday = _FILE_DAY.search(fname)
    days = _TITLE_DAY.findall(title)
    if days:
        mo, dd = (int(x) for x in days[-1])
        year = int(fday.group(1)) if fday else today.year
        try:
            d = date(year, mo, dd)
        except ValueError:
            d = None
        if d is not None:
            if not fday and d > today:
                d = date(year - 1, mo, dd)
            return d
    if fday:
        try:
            return date(int(fday.group(1)), int(fday.group(2)), int(fday.group(3)))
        except ValueError:
            pass
    f = _memory_file(entry, memdir)
    if f is not None:
        try:
            return date.fromtimestamp(f.stat().st_mtime)
        except OSError:
            pass
    return today


def _render(head: str, pre: list[str], entries: list[str], tail: str) -> str:
    return head + POINTER + "\n" + "".join(pre) + "".join(entries) + tail


def _append_more(more: str, moved: list[str], today: date) -> str:
    present = set(more.splitlines())
    new = [e for e in moved if e.split("\n", 1)[0].rstrip("\n") not in present]
    if not new:
        return more
    heading = f"## Moved {today:%m-%d}"
    headings = [ln for ln in more.splitlines() if ln.startswith("## ")]
    out = more if more.endswith("\n") or not more else more + "\n"
    if not headings or headings[-1] != heading:
        out += f"\n{heading}\n"
    return out + "".join(new)


def plan(memory: str, more: str, prompts: Iterable[Any], memdir: Path, cap: int, today: date) -> Plan:
    head, pre, entries, tail = split_section(memory)
    entries = [e for e in entries if not _is_pointer(e)]
    by_issue, by_id = _index(prompts)
    reasons: dict[int, str] = {}
    for i, e in enumerate(entries):
        why = done_reason(e, by_issue, by_id, memdir)
        if why:
            reasons[i] = why
    moving = set(reasons)
    order = sorted(reasons)

    def size(keep: set[int]) -> int:
        return len(_render(head, pre, [e for i, e in enumerate(entries) if i not in keep], tail).encode())

    owed = sorted((i for i in range(len(entries)) if i not in moving),
                  key=lambda i: (age_of(entries[i], memdir, today), -i))
    for i in owed:
        if size(moving) <= cap:
            break
        moving.add(i)
        order.append(i)
        reasons[i] = f"owed, oldest {age_of(entries[i], memdir, today):%m-%d}"
    kept = [e for i, e in enumerate(entries) if i not in moving]
    moved = [e for i, e in enumerate(entries) if i in moving]
    new_memory = _render(head, pre, kept, tail)
    return Plan(memory=new_memory, more=_append_more(more, moved, today), moved=moved,
                order=[entries[i] for i in order], reasons={entries[i]: reasons[i] for i in moving},
                reached=len(new_memory.encode()) <= cap, before=len(memory.encode()), after=len(new_memory.encode()))


def _atomic_write(path: Path, text: str, mtime_ns: int) -> None:
    """Temp file in the same directory → fsync → os.replace. Refused (Raced) when the target's mtime moved."""
    st = path.stat()
    if st.st_mtime_ns != mtime_ns:
        raise Raced(f"{path.name} changed since it was read")
    fd, tmp = tempfile.mkstemp(prefix=".memtrim-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, st.st_mode & 0o7777)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _git(memdir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(memdir), *args], capture_output=True, text=True, timeout=30)


def snapshot(memdir: Path, message: str, names: list[str]) -> str:
    """Commit the named files in the memory git, by pathspec only. ``skipped`` when it is not a git repo, ``clean``
    when there is nothing to commit. Raises RuntimeError when the commit fails."""
    if not (memdir / ".git").exists():
        return "skipped (not a git repo)"
    if not _git(memdir, "status", "--porcelain", "--", *names).stdout.strip():
        return "clean"
    r = _git(memdir, "commit", "-q", "-m", message, "--", *names)
    if r.returncode != 0:
        raise RuntimeError(f"memory git commit failed: {(r.stderr or r.stdout).strip()[:200]}")
    return _git(memdir, "rev-parse", "--short", "HEAD").stdout.strip()


def _short(entry: str) -> str:
    m = _TITLE.search(entry)
    return (m.group(1) if m else entry.split("\n", 1)[0])[:90]


def load_index() -> list[Any]:
    import prompt_center as pc
    from session_tracker import load_config

    return pc.scan(load_config())


def _usage_cfg() -> dict[str, Any]:
    try:
        from session_tracker import load_config

        u = (load_config().get("prompts") or {}).get("usage")
        return u if isinstance(u, dict) else {}
    except Exception:
        return {}


def main(argv: list[str] | None = None, index: list[Any] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--apply", action="store_true", help="write (default: dry run, writes nothing)")
    ap.add_argument("--memory", help="MEMORY.md path (default: the usage config's memory_md)")
    ap.add_argument("--cap-kb", type=float, help="cap in KB (default: the usage config's memory_md_cap_kb, 10)")
    ap.add_argument("--today", help="YYYY-MM-DD (tests)")
    ap.add_argument("--no-snapshot", action="store_true", help="skip the memory-git commits (tests)")
    a = ap.parse_args(argv)
    ucfg = _usage_cfg() if (a.memory is None or a.cap_kb is None) else {}
    mem_path = Path(os.path.expanduser(a.memory or ucfg.get("memory_md") or DEFAULT_MEMORY_MD))
    more_path = mem_path.parent / MORE_NAME
    cap = cap_bytes({"memory_md_cap_kb": a.cap_kb} if a.cap_kb is not None else ucfg)
    today = datetime.strptime(a.today, "%Y-%m-%d").date() if a.today else date.today()
    try:
        if index is None:
            index = load_index()
        mem_mtime, more_mtime = mem_path.stat().st_mtime_ns, more_path.stat().st_mtime_ns
        memory, more = mem_path.read_text(encoding="utf-8"), more_path.read_text(encoding="utf-8")
        p = plan(memory, more, index, mem_path.parent, cap, today)
    except Exception as e:  # noqa: BLE001 - one line, exit 2, nothing written
        print(f"memory_trim: error, nothing written: {type(e).__name__}: {e}")
        return 2
    mode = "apply" if a.apply else "dry run"
    print(f"memory_trim ({mode}): {mem_path}  cap {cap} B")
    for e in p.order:
        print(f"  move  {_short(e)}  [{p.reasons[e]}]")
    print(f"  keep  {len(split_section(p.memory)[2])} line(s) incl. the pointer")
    print(f"  bytes {p.before} → {p.after}" + ("" if p.reached else f"  · cap not reached: {p.after - cap} B over "
          "with every 'Current work' line moved (the other sections are over the cap)"))
    rc = 0 if p.reached else 1
    if not a.apply:
        print("  dry run: nothing written (--apply writes)")
        return rc
    if p.memory == memory and p.more == more:
        print("  nothing to change")
        return rc
    names = ["MEMORY.md", MORE_NAME]
    try:
        if not a.no_snapshot:
            print(f"  snapshot: {snapshot(mem_path.parent, f'memory: snapshot before memory_trim {today}', names)}")
        if mem_path.stat().st_mtime_ns != mem_mtime or more_path.stat().st_mtime_ns != more_mtime:
            raise Raced("MEMORY.md or the more file changed since it was read")
        if p.more != more:
            _atomic_write(more_path, p.more, more_mtime)
        _atomic_write(mem_path, p.memory, mem_mtime)
    except Raced as e:
        print(f"  raced, nothing (more) written: {e}; run it again")
        return 2
    except Exception as e:  # noqa: BLE001
        print(f"  error: {type(e).__name__}: {e}")
        return 2
    print(f"  written: {len(p.moved)} line(s) moved to {MORE_NAME} § Moved {today:%m-%d}")
    if not a.no_snapshot:
        try:
            print(f"  commit: {snapshot(mem_path.parent, f'memory: memory_trim {today}: {len(p.moved)} line(s) moved', names)}")
        except RuntimeError as e:
            print(f"  commit: {e}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
