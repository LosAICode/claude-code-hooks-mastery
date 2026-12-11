#!/usr/bin/env python3
"""Remove finished test scratch from /var/tmp (CC80, #1456, 2026-11-29). Dry run by default; ``--apply`` removes.

On 2026-11-29 /var/tmp (a 12 GB loop disk; /tmp is the same disk) reached 99% and every sandbox run died in initdb.
The owner: "we have to automate this to delete the tests once passed and done". Only these entries are ever touched,
never through a symlink, never outside /var/tmp and /tmp, never one a process has its cwd or a file open in:

  * ``ngrt-*``: a test file's ``--basetemp`` from neurogenserver's ``scripts/run_tests.py``. A PASS removes its own at
    once, so what is left is a failure's evidence: it goes after 2 days.
  * ``pytest-of-*/pytest-<n>``: a plain pytest run's basetemp. It goes once it is an hour old, unless it is the
    ``pytest-current`` target (an older one goes after 2 days in any case).
  * ``sbx-<module>-<ID>-<n>``: a frozen sandbox copy (``command_center.py sbx-path``). It goes when its prompt is
    closed (done, skipped, superseded). Otherwise it goes after 2 days, unless an open prompt names its path (a
    ``--keep-root`` copy for a rerun) or a sandbox holds the wave lock. A git worktree copy goes through
    ``git worktree remove``, and one with tracked edits stays.
  * ``*-pv-*.archive``: preview captures, kept 7 days.
  * CC138: session feeds (``<desk dir>/watch/<sid8>.json``, ``cc watch``) not written for a day.

Runs from neurogenserver's 04:30 ``scripts/cleanup_dev_copies.py`` and at the end of each nightly run (``nightly.py``).
Each line says ``REMOVE``/``KEEP`` with the size and why.
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / ".claude" / "hooks" / "utils"))

import prompt_cleanup as pcl  # noqa: E402

ROOTS = ("/var/tmp", "/tmp")
SCAN_ROOT = "/var/tmp"
WAVE_LOCK = "/run/lock/neurogen-wave-sandbox.lock"
DAY = 86400
KEEP_FAILED_DAYS = 2
KEEP_PREVIEW_DAYS = 7
FRESH_S = 3600  # a plain pytest basetemp this young may belong to a run that is starting
CLOSED = ("done", "skipped", "superseded")


def inside_scratch(path: str) -> bool:
    real = os.path.realpath(path)
    return any(real.startswith(os.path.realpath(r).rstrip("/") + "/") for r in ROOTS)


def load_prompts() -> list[tuple[str, str, str, str]]:
    """(module, id, status, file text) of every prompt in the tracker's project."""
    import prompt_center as pc
    from session_tracker import load_config

    out = []
    for p in pc.scan(load_config()):
        try:
            text = p.path.read_text(errors="replace")
        except OSError:
            text = ""
        out.append((str(p.module), str(p.id or p.name), str(p.meta.get("status") or p.status or ""), text))
    return out


def _owner(name: str, prompts: Iterable[tuple[str, str, str, str]]):
    """The prompt whose ``sbx-<module>-<ID>`` is the longest prefix of ``name`` (ids may hold dashes), or None."""
    best = None
    for p in prompts:
        key = f"sbx-{p[0].lower()}-{p[1]}"
        if (name == key or name.startswith(key + "-")) and (best is None or len(key) > len(f"sbx-{best[0]}-{best[1]}")):
            best = p
    return best


def _tracked_edits(path: str) -> bool | None:
    """True/False for a git worktree copy, None when it is not one."""
    if not os.path.exists(os.path.join(path, ".git")):
        return None
    res = subprocess.run(["git", "-C", path, "status", "--porcelain", "--untracked-files=no"], capture_output=True,
                         text=True)
    return res.returncode != 0 or bool(res.stdout.strip())


def _row(path: str, kind: str, age: float, why_keep: str | None, why_remove: str) -> dict:
    return {"path": path, "kind": kind, "age_days": round(age / DAY, 1), "action": "keep" if why_keep else "remove",
            "why": why_keep or why_remove}


def plan(root: str, now: float, busy: set[str], prompts: list[tuple[str, str, str, str]], wave_held: bool) -> list[dict]:
    """Every entry the janitor knows, each ``remove`` or ``keep`` with why. Pure apart from reading ``root``."""
    if not os.path.isdir(root) or not inside_scratch(os.path.join(root, "x")):
        raise SystemExit(f"refused: {root} is not under {' or '.join(ROOTS)}")
    rows: list[dict] = []

    def entries(pattern: str) -> list[str]:
        return sorted(p for p in glob.glob(os.path.join(root, pattern)) if not os.path.islink(p) and os.path.isdir(p))

    def age_of(p: str) -> float:
        return now - os.lstat(p).st_mtime

    for p in entries("ngrt-*"):
        age = age_of(p)
        why = ("a process has its cwd or a file open in it" if pcl.in_use(p, busy)
               else f"a failed file's evidence, kept {KEEP_FAILED_DAYS} days" if age < KEEP_FAILED_DAYS * DAY else None)
        rows.append(_row(p, "run temp dir", age, why, f"a failed file's temp dir over {KEEP_FAILED_DAYS} days old"))
    for user in entries("pytest-of-*"):
        cur = os.path.join(user, "pytest-current")
        current = os.path.realpath(cur) if os.path.islink(cur) else None
        for p in entries(os.path.join(os.path.basename(user), "pytest-[0-9]*")):
            age = age_of(p)
            why = ("a process has its cwd or a file open in it" if pcl.in_use(p, busy)
                   else "the pytest-current target" if current and os.path.realpath(p) == current
                   and age < KEEP_FAILED_DAYS * DAY
                   else "under an hour old: a run may be starting" if age < FRESH_S else None)
            rows.append(_row(p, "pytest basetemp", age, why, "a finished pytest run's temp dir"))
    for p in entries("sbx-*"):
        age, name = age_of(p), os.path.basename(p)
        owner = _owner(name, prompts)
        closed = owner is not None and owner[2] in CLOSED
        named = next((f"{o[0].lower()}/{o[1]}" for o in prompts if o[2] not in CLOSED and p in o[3]), None)
        edits = _tracked_edits(p)
        why = ("a process has its cwd or a file open in it" if pcl.in_use(p, busy)
               else "a git worktree copy with tracked edits" if edits
               else None if closed
               else f"an open prompt names it ({named}: a --keep-root copy)" if named
               else "a sandbox holds the wave lock" if wave_held
               else f"under {KEEP_FAILED_DAYS} days old" if age < KEEP_FAILED_DAYS * DAY else None)
        done = f"its prompt {owner[0].lower()}/{owner[1]} is {owner[2]}" if closed else None
        rows.append(_row(p, "sandbox copy", age, why, done or f"a sandbox copy over {KEEP_FAILED_DAYS} days old, unused"))
    for p in entries("*-pv-*.archive"):
        age = age_of(p)
        why = ("a process has its cwd or a file open in it" if pcl.in_use(p, busy)
               else f"under {KEEP_PREVIEW_DAYS} days old" if age < KEEP_PREVIEW_DAYS * DAY else None)
        rows.append(_row(p, "preview archive", age, why, f"a preview archive over {KEEP_PREVIEW_DAYS} days old"))
    return rows


def _remove(path: str) -> str | None:
    """Remove one entry; an error string when it stays."""
    if _tracked_edits(path) is not None:
        common = subprocess.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True).stdout.strip()
        repo = os.path.dirname(common) if common.endswith("/.git") else common
        res = subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", path], capture_output=True, text=True)
        if res.returncode != 0:
            return f"git worktree remove refused: {res.stderr.strip()[:200]}"
        return None
    shutil.rmtree(path, ignore_errors=True)
    return "still there after removal" if os.path.exists(path) else None


def apply(rows: list[dict], say: Callable[[str], None] = print) -> int:
    """Remove the ``remove`` rows. Returns bytes freed."""
    freed = 0
    for r in rows:
        if r["action"] != "remove":
            continue
        path = r["path"]
        if os.path.islink(path) or not inside_scratch(path):
            say(f"REFUSED {path}: not a real entry under {' or '.join(ROOTS)}")
            continue
        size = pcl.size_of(path) if os.path.exists(path) else 0
        err = _remove(path)
        if err:
            say(f"KEEP   {path}: {err}")
            continue
        freed += size
        say(f"REMOVE {r['kind']} {path} ({size / 1e6:.1f} MB): {r['why']}")
    return freed


def disk_use(path: str = SCAN_ROOT) -> dict:
    u = shutil.disk_usage(path)
    return {"path": path, "used_pct": round(100 * u.used / u.total, 1) if u.total else 0.0,
            "free_gb": round(u.free / 1e9, 2), "total_gb": round(u.total / 1e9, 2)}


def feed_rows(do_apply: bool, now: float | None, say: Callable[[str], None] = print) -> list[dict]:
    """CC138: session feeds (``cc watch``) not written for a day, removed when ``do_apply``; one ``remove`` row each.
    An error here never fails the janitor."""
    try:
        import session_feed

        names = session_feed.prune(now=now, dry=not do_apply)
        d = session_feed.feed_dir()
    except Exception as e:  # noqa: BLE001 - the feeds are a side job of the clean-up
        say(f"session feeds: not pruned: {e}")
        return []
    verb = "REMOVE" if do_apply else "REMOVE (dry run)"
    rows = [{"path": str(d / n), "kind": "session feed", "age_days": None, "action": "remove",
             "why": "not written for a day"} for n in names]
    for r in rows:
        say(f"{verb} session feed {r['path']}: {r['why']}")
    return rows


def run(do_apply: bool, root: str = SCAN_ROOT, say: Callable[[str], None] = print, now: float | None = None) -> dict:
    """One pass: plan, print every row, remove when ``do_apply``. Returns before/after disk use and bytes freed."""
    before = disk_use(root)
    rows = plan(root, now or time.time(), pcl.busy_paths(), load_prompts(), pcl.lock_held(WAVE_LOCK))
    for r in rows:
        if r["action"] == "keep" or not do_apply:
            verb = "KEEP  " if r["action"] == "keep" else "REMOVE (dry run)"
            say(f"{verb} {r['kind']} {r['path']} ({r['age_days']} d): {r['why']}")
    freed = apply(rows, say) if do_apply else 0
    rows += feed_rows(do_apply, now, say)
    after = disk_use(root)
    say(f"test scratch: {sum(r['action'] == 'remove' for r in rows)} to remove, "
        f"{sum(r['action'] == 'keep' for r in rows)} kept, {freed / 1e9:.2f} GB freed; {root} "
        f"{before['used_pct']}% -> {after['used_pct']}% used, {after['free_gb']} GB free")
    return {"before": before, "after": after, "freed": freed, "rows": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="remove (default: dry run, print only)")
    ap.add_argument("--root", default=SCAN_ROOT, help="the scratch dir to scan (default /var/tmp; /tmp is the same disk)")
    a = ap.parse_args(argv)
    run(a.apply, a.root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
