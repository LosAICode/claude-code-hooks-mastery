"""What a finished prompt left behind, and whether it may go (CC14, 2026-11-02).

A worktree goes only when nothing in it would be lost: its HEAD has landed on main (an ancestor, every commit
patch-equivalent on main, or a merge into main would add nothing: squash and cherry-pick landings, CC15), ``git status
--untracked-files=no`` is empty, every untracked file is noise (venv link, caches, walk artifacts) or byte-identical
on main, no process has its cwd or an open file inside it, and no prompt names its path (``proof:``, ``tests:``,
``notes:``). A branch goes with ``git branch -d`` only (git refuses an unmerged one). Sandbox copies
``/var/tmp/sbx-<module>-<ID>[-<n>]`` go when no process uses them. Everything else is a KEEP with its reason.

Used by ``command_center.py set … done|skipped|superseded`` (Do 1) and, by path, by neurogenserver's
``scripts/cleanup_dev_copies.py`` (Do 2). Never ``-D``; ``worktree remove --force`` only on a tree just found
clean (its untracked files are noise, which plain ``remove`` refuses); ``-D`` only on a branch that landed under
another sha (``-d`` refuses it) or one ``archive`` just saved.

``archive`` (CC15) saves what a tree would lose — commits off main as a patch, uncommitted edits as a binary diff,
untracked files not on main as a tarball — under ``ARCHIVE_DIR``, proves the three rebuild the same content in a
scratch worktree, and only then removes the tree. ``command_center.py park`` and the nightly clean-up use it.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Callable, Iterable

NOISE_NAMES = {"venv", "__pycache__", ".pytest_cache", "discovery_reports", "node_modules", ".mypy_cache", ".ruff_cache"}
NOISE_PREFIXES = ("tests/browser/artifacts/",)
SBX_ROOT = "/var/tmp"
ARCHIVE_DIR = "/var/lib/neurogen-ops/archive"


def git(repo: str | Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def worktrees(repo: str | Path) -> list[dict]:
    """``git worktree list --porcelain`` as dicts: path, head, branch (short name or None), locked, main."""
    out, cur = [], None
    for line in git(repo, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            cur = {"path": line[9:], "head": "", "branch": None, "locked": False, "main": not out}
            out.append(cur)
        elif cur is None:
            continue
        elif line.startswith("HEAD "):
            cur["head"] = line[5:]
        elif line.startswith("branch "):
            cur["branch"] = line[7:].removeprefix("refs/heads/")
        elif line.startswith("locked"):
            cur["locked"] = True
    return out


def is_noise(rel: str) -> bool:
    rel = rel.rstrip("/")
    return bool(NOISE_NAMES & set(rel.split("/"))) or any((rel + "/").startswith(p) for p in NOISE_PREFIXES)


def untracked_not_on_main(wt: str, main: str = "main") -> list[str]:
    """Untracked files that are neither noise nor byte-identical to the same path on ``main``."""
    out = git(wt, "ls-files", "--others", "--exclude-standard", "--directory", "-z").stdout
    left = []
    for entry in filter(None, out.split("\0")):
        if is_noise(entry):
            continue
        full = os.path.join(wt, entry)
        files = [entry] if not os.path.isdir(full) or os.path.islink(full) else [
            os.path.relpath(os.path.join(d, f), wt) for d, dirs, fs in os.walk(full)
            for f in fs if not is_noise(os.path.relpath(os.path.join(d, f), wt))]
        for rel in files:
            on_main = subprocess.run(["git", "-C", wt, "cat-file", "blob", f"{main}:{rel}"], capture_output=True)
            try:
                same = on_main.returncode == 0 and Path(wt, rel).read_bytes() == on_main.stdout
            except OSError:
                same = False
            if not same:
                left.append(rel)
    return left


def busy_paths(proc: str = "/proc") -> set[str]:
    """Every cwd and open file of every process (what a removal would pull from under it)."""
    seen = set()
    for pid in os.listdir(proc) if os.path.isdir(proc) else []:
        if not pid.isdigit():
            continue
        for link in [f"{proc}/{pid}/cwd"] + glob.glob(f"{proc}/{pid}/fd/*"):
            try:
                seen.add(os.readlink(link))
            except OSError:
                pass
    return seen


def in_use(path: str, busy: Iterable[str]) -> bool:
    path = path.rstrip("/")
    return any(b == path or b.startswith(path + "/") for b in busy)


def landed(repo: str | Path, head: str, main: str = "main") -> str | None:
    """How ``head`` is on main: "ancestor", "patch-equivalent" (``git cherry`` finds every commit there), "merge adds
    nothing" (merging it into main leaves main's tree: a squash landing, or an empty diff), else None."""
    if git(repo, "merge-base", "--is-ancestor", head, main).returncode == 0:
        return "ancestor"
    cherry = git(repo, "cherry", main, head)
    if cherry.returncode == 0 and all(line.startswith("-") for line in cherry.stdout.splitlines()):
        return "patch-equivalent"
    clean, tree = merge_preview(repo, main, head)
    if clean and tree and tree == git(repo, "rev-parse", f"{main}^{{tree}}").stdout.strip():
        return "merge adds nothing"
    return None


def merge_preview(repo: str | Path, main: str, head: str) -> tuple[bool | None, str]:
    """CC51: (clean, merged tree id) of merging ``head`` into ``main``, from ``git merge-tree --write-tree`` with its
    new objects sent to a scratch object store (the repo's own is read as an alternate), so the preview writes
    nothing into the repo and never checks out or merges. clean: True, False (a conflict) or None (git could not
    answer: never read as clean)."""
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    if not common:
        return None, ""
    with tempfile.TemporaryDirectory(prefix="merge-preview-") as scratch:
        env = {**os.environ, "GIT_OBJECT_DIRECTORY": scratch,
               "GIT_ALTERNATE_OBJECT_DIRECTORIES": os.path.join(common, "objects")}
        try:
            res = subprocess.run(["git", "-C", str(repo), "merge-tree", "--write-tree", "--name-only", "--no-messages",
                                  main, head], capture_output=True, text=True, env=env, timeout=120)
        except (OSError, subprocess.SubprocessError):
            return None, ""
    if res.returncode not in (0, 1):
        return None, ""
    return res.returncode == 0, res.stdout.split("\n", 1)[0].strip()


def delete_branch(repo: str | Path, branch: str, main: str = "main") -> tuple[bool, str]:
    """``-d``; ``-D`` only when the branch landed under another sha (``-d`` refuses those). (deleted, message)."""
    res = git(repo, "branch", "-d", branch)
    if res.returncode != 0 and landed(repo, branch, main) not in (None, "ancestor"):
        res = git(repo, "branch", "-D", branch)
    return res.returncode == 0, res.stderr.strip()[:200]


def keep_reason(repo: str | Path, wt: dict, busy: Iterable[str], refs: dict[str, str], main: str = "main") -> str | None:
    """Why this worktree must stay, or None when nothing in it would be lost."""
    path = wt["path"]
    if wt.get("main"):
        return "the main tree"
    if wt.get("locked"):
        return "locked"
    if not os.path.isdir(path):
        return None  # already gone; `worktree prune` drops the entry
    if not wt.get("head") or not landed(repo, wt["head"], main):
        n = git(repo, "rev-list", "--count", f"{main}..{wt.get('head') or 'HEAD'}").stdout.strip() or "?"
        return f"{n} commit(s) not on {main}"
    dirty = [l for l in git(path, "status", "--porcelain", "--untracked-files=no").stdout.splitlines() if l.strip()]
    if dirty:
        return f"{len(dirty)} uncommitted change(s)"
    extra = untracked_not_on_main(path, main)
    if extra:
        return f"untracked file(s) not on {main}: " + ", ".join(extra[:3]) + (" …" if len(extra) > 3 else "")
    if in_use(path, busy):
        return "a process has its cwd or a file open in it"
    for who, text in refs.items():
        if path.rstrip("/") in text:
            return f"named by {who}"
    return None


def prompt_refs(prompts: Iterable) -> dict[str, str]:
    """``module/ID field`` → text of every prompt's proof/tests/notes (paths a prompt still needs)."""
    out = {}
    for p in prompts:
        for key in ("proof", "tests", "notes"):
            v = p.meta.get(key)
            if v:
                out[f"{p.module}/{p.id or p.name} {key}:"] = str(v)
    return out


def sbx_copies(module: str, pid: str, root: str = SBX_ROOT) -> list[str]:
    base = os.path.join(root, f"sbx-{module.lower()}-{pid}")
    return sorted(p for p in glob.glob(base) + glob.glob(base + "-*") if os.path.isdir(p))


def matches(wt: dict, repo: str | Path, shas: list[str], paths: set[str]) -> bool:
    """A worktree is the prompt's when a session that held it worked there, or its HEAD/branch tip is one of the
    prompt's commits, or is the branch side (second parent) of one of them (the ``--no-ff`` landing merge)."""
    if wt.get("main"):
        return False
    if wt["path"].rstrip("/") in paths:
        return True
    head = wt.get("head") or ""
    if not head:
        return False
    for sha in shas:
        if len(sha) >= 7 and head.startswith(sha):
            return True
        second = git(repo, "rev-parse", "--verify", "-q", f"{sha}^2").stdout.strip()
        if second and head == second:
            return True
    return False


def tree_work(repo: str | Path, wt: dict, main: str = "main") -> dict:
    """CC33: what a tree holds that ``pending`` would drop: ``ahead`` (commits on its HEAD not on ``main``) and
    ``edits`` (``git status`` entries that are not noise). Either is None when git could not answer: unknown, never
    "nothing" (live 11-13: a git timeout read as no commits)."""
    def run(*args: str) -> str | None:
        try:
            p = subprocess.run(["git", "-C", wt["path"], *args], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        return p.stdout if p.returncode == 0 else None

    count = run("rev-list", "--count", f"{main}..HEAD")
    status = run("status", "--porcelain", "-z")
    edits = None
    if status is not None:
        entries, skip = [], False
        for e in status.split("\0"):
            if skip or not e:
                skip = False
                continue
            skip = e[:1] in ("R", "C")  # a rename's source path follows as its own entry
            entries.append(e[3:])
        edits = sum(1 for e in entries if not is_noise(e))
    return {"ahead": int(count) if count and count.strip().isdigit() else None, "edits": edits}


def is_prompts_tree(wt: dict, module: str, pid: str, branch: str | None = None, path: str | None = None) -> bool:
    """CC33: a tree is the prompt's by name (``<module>-<id>`` or ``<module>-<id>-*``, path basename or branch) or by
    the prompt's frontmatter ``branch``/``worktree``."""
    stem = f"{module}-{pid}".lower()
    names = [os.path.basename(wt["path"].rstrip("/")).lower(), str(wt.get("branch") or "").lower()]
    if any(n == stem or n.startswith(stem + "-") for n in names):
        return True
    return bool((branch and wt.get("branch") == branch) or (path and wt["path"].rstrip("/") == path.rstrip("/")))


def plan(repos: list[str], shas: list[str], session_paths: set[str], module: str, pid: str, refs: dict[str, str],
         busy: Iterable[str] | None = None, sbx_root: str = SBX_ROOT) -> list[dict]:
    """Every worktree, branch and sandbox copy the prompt left, each with action ``remove`` or ``keep`` + reason."""
    busy = busy_paths() if busy is None else set(busy)
    rows = []
    wt_paths = set()
    for repo in repos:
        for wt in worktrees(repo):
            wt_paths.add(wt["path"])
            if not matches(wt, repo, shas, session_paths):
                continue
            why = keep_reason(repo, wt, busy, refs)
            rows.append({"kind": "worktree", "repo": str(repo), "path": wt["path"], "branch": wt.get("branch"),
                         "action": "keep" if why else "remove", "why": why or "merged and clean"})
    for path in sbx_copies(module, pid, sbx_root):
        if path in wt_paths:
            continue  # a registered worktree: judged above (if it is this prompt's)
        why = "a process has its cwd or a file open in it" if in_use(path, busy) else None
        rows.append({"kind": "sandbox copy", "repo": None, "path": path, "branch": None,
                     "action": "keep" if why else "remove", "why": why or "this prompt's sandbox copy"})
    return rows


def lock_held(path: str) -> bool:
    """Whether a process holds ``flock`` on ``path`` now; opens read-only and never creates it (the test lock is
    released at once, so a night starting this second still gets it)."""
    import fcntl

    try:
        fh = open(path)
    except OSError:
        return False
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        fh.close()
    return False


NIGHT_PREFIXES = ("nightly-", "sbx-nightly-")


def tidy_plan(repos: list[str], live_paths: set[str], refs: dict[str, str], busy: Iterable[str] | None = None,
              sbx_root: str = SBX_ROOT, night_lock: str | None = None) -> list[dict]:
    """CC29b Do 3, the morning tidy: every worktree of every repo (not just one prompt's), ``remove`` only when
    ``keep_reason`` finds nothing to lose and no live session works in it; plus leftover ``sbx-nightly-*`` copies.
    While the night runs (``night_lock`` held) its own trees and copies stay."""
    busy = busy_paths() if busy is None else set(busy)
    night = bool(night_lock) and lock_held(night_lock)
    live = {p.rstrip("/") for p in live_paths if p}
    rows, wt_paths = [], set()
    for repo in repos:
        for wt in worktrees(repo):
            wt_paths.add(wt["path"])
            if wt.get("main"):
                continue
            path = wt["path"].rstrip("/")
            if night and os.path.basename(path).startswith(NIGHT_PREFIXES):
                why = "the night runs (its lock is held)"
            elif os.path.basename(path).startswith("sbx-") and not os.path.basename(path).startswith("sbx-nightly-"):
                why = "a prompt's sandbox copy (its `set … done` removes it)"
            elif any(lp == path or lp.startswith(path + "/") for lp in live):
                why = "a live session works here"
            else:
                why = keep_reason(repo, wt, busy, refs)
            rows.append({"kind": "worktree", "repo": str(repo), "path": wt["path"], "branch": wt.get("branch"),
                         "action": "keep" if why else "remove", "why": why or "landed and clean, nobody works here"})
    for path in sorted(glob.glob(os.path.join(sbx_root, "sbx-nightly-*"))):
        if path in wt_paths or not os.path.isdir(path):
            continue
        why = ("the night runs (its lock is held)" if night
               else "a process has its cwd or a file open in it" if in_use(path, busy) else None)
        rows.append({"kind": "sandbox copy", "repo": None, "path": path, "branch": None,
                     "action": "keep" if why else "remove", "why": why or "a night's leftover sandbox copy"})
    return rows


def size_of(path: str) -> int:
    out = subprocess.run(["du", "-xsb", path], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else 0


def apply(rows: list[dict], say: Callable[[str], None] = print) -> int:
    """Remove the ``remove`` rows (worktree, then its branch with ``-d``). Returns bytes freed."""
    freed = 0
    for r in rows:
        if r["action"] != "remove":
            continue
        size = size_of(r["path"]) if os.path.exists(r["path"]) else 0
        if r["kind"] == "worktree":
            res = git(r["repo"], "worktree", "remove", "--force", r["path"])
            if res.returncode != 0:
                say(f"KEEP   {r['path']}: git worktree remove refused: {res.stderr.strip()[:200]}")
                continue
            if r.get("branch"):
                ok, err = delete_branch(r["repo"], r["branch"])
                say(f"REMOVE branch {r['branch']}" if ok else f"KEEP   branch {r['branch']}: {err}")
        else:
            shutil.rmtree(r["path"], ignore_errors=True)
        freed += size
        say(f"REMOVE {r['kind']} {r['path']} ({size / 1e9:.2f} GB)")
    return freed


class ArchiveRefused(Exception):
    """The tree stays: in use, nothing to save, or the archive does not rebuild it."""


def archive_plan(repo: str | Path, wt: dict, main: str = "main") -> dict:
    """What ``archive`` would save: base, commits off it, uncommitted changes, untracked files not on main."""
    path = wt["path"]
    if wt.get("main") or wt.get("locked"):
        raise ArchiveRefused("the main tree" if wt.get("main") else "locked")
    head = wt.get("head") or git(path, "rev-parse", "HEAD").stdout.strip()
    base = git(repo, "merge-base", main, head).stdout.strip()
    if not base:
        raise ArchiveRefused(f"no merge base with {main}")
    n = int(git(repo, "rev-list", "--count", f"{base}..{head}").stdout.strip() or 0)
    dirty = [line for line in git(path, "status", "--porcelain", "--untracked-files=no").stdout.splitlines() if line.strip()]
    extra = untracked_not_on_main(path, main)
    if not n and not dirty and not extra:
        raise ArchiveRefused("nothing to archive (no commit off main, nothing uncommitted)")
    return {"path": path, "repo": str(repo), "branch": wt.get("branch"), "head": head, "base": base, "commits": n,
            "uncommitted": len(dirty), "untracked": extra,
            "name": re.sub(r"[^\w.-]+", "_", wt.get("branch") or os.path.basename(path.rstrip("/")))}


def content_tree(d: str, untracked: list[str]) -> str:
    """The tree of ``d``'s HEAD + its tracked edits + the listed untracked files (``git stash create``-equivalent),
    built in a throwaway index so the tree's own index is never touched."""
    fd, index = tempfile.mkstemp(prefix=".cc15-index-")
    os.close(fd)
    os.unlink(index)  # git wants no file or a real index, never an empty one
    env = {**os.environ, "GIT_INDEX_FILE": index}
    try:
        def run(*args: str, stdin: str | None = None) -> str:
            res = subprocess.run(["git", "-C", d, *args], capture_output=True, text=True, env=env, input=stdin)
            if res.returncode != 0:  # an empty answer on both sides must never pass as "the same"
                raise ArchiveRefused(f"git {args[0]} failed in {d}: {res.stderr.strip()[:160]}")
            return res.stdout.strip()

        run("read-tree", "HEAD")
        run("add", "-u")
        if untracked:
            run("add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", stdin="\0".join(untracked))
        return run("write-tree")
    finally:
        if os.path.exists(index):
            os.unlink(index)


def _free_stem(out_dir: str, name: str) -> str:
    stem = os.path.join(out_dir, name)
    if any(os.path.exists(stem + ext) for ext in (".json", ".patch", ".uncommitted.diff", ".untracked.tar.gz")):
        stem += time.strftime("-%Y%m%d-%H%M%S")
    return stem


def archive(repo: str | Path, wt: dict, out_dir: str = ARCHIVE_DIR, busy: Iterable[str] | None = None,
            main: str = "main") -> dict:
    """Save the tree's commits, uncommitted edits and untracked files under ``out_dir``, prove they rebuild the same
    content on its base in a scratch worktree, then remove the tree and ``-D`` its branch. Returns the ``.json``
    record; raises ArchiveRefused (tree untouched) when it is in use, has nothing to save, or does not rebuild."""
    plan_ = archive_plan(repo, wt, main)
    path, head, base, extra = plan_["path"], plan_["head"], plan_["base"], plan_["untracked"]
    if in_use(path, busy_paths() if busy is None else busy):
        raise ArchiveRefused("a process has its cwd or a file open in it")
    os.makedirs(out_dir, exist_ok=True)
    stem = _free_stem(out_dir, plan_["name"])
    files: dict[str, str] = {}
    if plan_["commits"]:
        fp = git(repo, "format-patch", "--stdout", f"{base}..{head}")
        if fp.returncode != 0 or not fp.stdout:
            raise ArchiveRefused(f"format-patch failed: {fp.stderr.strip()[:200]}")
        files["patch"] = stem + ".patch"
        with open(files["patch"], "w") as f:
            f.write(fp.stdout)
    diff = subprocess.run(["git", "-C", path, "diff", "--binary", "HEAD"], capture_output=True)
    if diff.stdout:
        files["uncommitted"] = stem + ".uncommitted.diff"
        with open(files["uncommitted"], "wb") as f:
            f.write(diff.stdout)
    if extra:
        files["untracked"] = stem + ".untracked.tar.gz"
        with tarfile.open(files["untracked"], "w:gz") as tar:
            for rel in extra:
                tar.add(os.path.join(path, rel), arcname=rel, recursive=False)
    want = content_tree(path, extra)
    scratch = tempfile.mkdtemp(prefix=".verify-", dir=out_dir)
    why = None
    try:
        if git(repo, "worktree", "add", "-q", "--detach", scratch, base).returncode != 0:
            raise ArchiveRefused(f"could not make a scratch worktree on {base[:9]}; the files stay at {stem}.*")
        env = {**os.environ, "GIT_COMMITTER_NAME": "park", "GIT_COMMITTER_EMAIL": "park@neurogen.invalid"}
        if "patch" in files:
            with open(files["patch"]) as f:
                am = subprocess.run(["git", "-C", scratch, "am", "--keep-cr", "-q"], stdin=f, capture_output=True,
                                    text=True, env=env)
            if am.returncode != 0:
                why = f"git am failed: {am.stderr.strip()[:160]}"
            elif (git(scratch, "rev-parse", "HEAD^{tree}").stdout.strip() or "?") != git(
                    repo, "rev-parse", f"{head}^{{tree}}").stdout.strip():
                why = "the patch does not rebuild the commits' tree (merge commits?)"
        if not why and "uncommitted" in files:
            ap = git(scratch, "apply", "--binary", files["uncommitted"])
            if ap.returncode != 0:
                why = f"git apply failed: {ap.stderr.strip()[:160]}"
        if not why and "untracked" in files:
            with tarfile.open(files["untracked"]) as tar:
                tar.extractall(scratch, filter="tar")
        if not why:
            try:
                if content_tree(scratch, extra) != want:
                    why = "the archive does not rebuild the same content"
            except ArchiveRefused as e:
                why = str(e)
    finally:
        git(repo, "worktree", "remove", "--force", scratch)
        shutil.rmtree(scratch, ignore_errors=True)
        git(repo, "worktree", "prune")
    if why:
        raise ArchiveRefused(f"{why}; the files stay at {stem}.*")
    name = os.path.basename(stem)
    restore = [f"git -C {repo} worktree add -b {name} {path} {base[:12]}"]
    if "patch" in files:
        restore.append(f"git -C {path} am {files['patch']}")
    if "uncommitted" in files:
        restore.append(f"git -C {path} apply --binary {files['uncommitted']}")
    if "untracked" in files:
        restore.append(f"tar -xzf {files['untracked']} -C {path}")
    record = {**{k: v for k, v in plan_.items() if k != "name"}, "files": files, "size": size_of(path),
              "archived": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "restore": " && ".join(restore)}
    with open(stem + ".json", "w") as f:
        json.dump(record, f, indent=1)
    record["json"] = stem + ".json"
    gone = git(repo, "worktree", "remove", "--force", path)
    if gone.returncode != 0:
        raise ArchiveRefused(f"archived to {stem}.*, but git refused to remove it: {gone.stderr.strip()[:200]}")
    if plan_["branch"]:
        git(repo, "branch", "-D", plan_["branch"])
    return record
