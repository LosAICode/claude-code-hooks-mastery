"""deploy-check: which units each on-main/deployed prompt's commit needs, and which of them restarted after it landed.

The path → unit map is the project's own file (``prompts.unit_map``, repo-relative; NeuroGenServer
``scripts/deploy_units.json``, which ``ops_drift.py`` reads too). A file needs the units of every rule it matches;
a ``live_at_merge`` rule is live when it lands. Patterns are git ``:(glob)`` pathspecs.

A commit lands when main's first-parent line first contains it (a branch commit: the merge, not its author time).
A unit is live for a prompt when it started after every commit of the prompt that needs it landed. Unit start times
are read with ``systemctl show`` (read-only: nothing here restarts anything).
"""

from __future__ import annotations

import atexit
import bisect
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

import prompt_center as pc

CHECKED = ("on-main", "deployed")


def glob_regex(pattern: str) -> re.Pattern[str]:
    """git ``:(glob)``: ``*`` and ``?`` stay inside one folder, ``**/`` is any folders, a trailing ``/**`` all inside."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("/**", i) and i + 3 == len(pattern):
            out.append("/.*")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        elif pattern[i] == "[" and "]" in pattern[i + 2:]:
            j = pattern.index("]", i + 2)
            body = pattern[i + 1:j]
            out.append("[" + ("^" + body[1:] if body.startswith("!") else body).replace("\\", "\\\\") + "]")
            i = j + 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def load_map(spec: dict[str, Any]) -> dict[str, Any] | None:
    rel = spec.get("unit_map")
    if not rel:
        return None
    with open(Path(str(spec["repo"])) / str(rel)) as f:
        data = json.load(f)
    groups = data.get("groups") or {}
    for rule in data.get("rules") or []:
        rule["_in"] = [glob_regex(p) for p in rule.get("paths") or []]
        rule["_out"] = [glob_regex(p) for p in rule.get("exclude") or []]
        rule["_units"] = [u for name in rule.get("units") or [] for u in groups.get(name, [name])]
    data["order"] = list(dict.fromkeys(u for rule in data.get("rules") or [] for u in rule["_units"]))
    return data


def needs(files: list[str], umap: dict[str, Any]) -> tuple[set[str], bool]:
    """(the units these files need, whether any of them is live at merge)."""
    units: set[str] = set()
    at_merge = False
    for f in files:
        for rule in umap.get("rules") or []:
            if any(r.fullmatch(f) for r in rule["_in"]) and not any(r.fullmatch(f) for r in rule["_out"]):
                units.update(rule["_units"])
                at_merge = at_merge or bool(rule.get("live_at_merge"))
    return units, at_merge


def compact(units: list[str], umap: dict[str, Any]) -> list[str]:
    """A group whose units are all listed shows as its name (``web``)."""
    out = list(units)
    for name, members in (umap.get("groups") or {}).items():
        if members and all(m in out for m in members):
            at = out.index(members[0])
            out = [u for u in out if u not in members]
            out.insert(min(at, len(out)), name)
    return out


def unit_started(unit: str) -> int | None:
    """Epoch seconds the unit became active, or None when it is not running."""
    try:
        out = subprocess.run(["systemctl", "show", "--timestamp=unix", "-p", "ActiveState,ActiveEnterTimestamp", unit],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    stamp = props.get("ActiveEnterTimestamp", "").lstrip("@")
    if props.get("ActiveState") != "active" or not stamp.isdigit():
        return None
    return int(stamp)


CACHE_ENV = "CC_LANDING_CACHE"  # a path, or "off"; unset = <tracker dir>/cache/landing.json


def cache_path() -> Path | None:
    """CC32: where the landing cache lives (``CC_LANDING_CACHE``: a path, or ``off``)."""
    v = os.environ.get(CACHE_ENV, "").strip()
    if v.lower() == "off":
        return None
    if v:
        return Path(v)
    from session_tracker import tracker_dir
    return tracker_dir() / "cache" / "landing.json"


class AnswerCache:
    """CC32: answers about commits that can't change, kept between runs in one JSON file.

    ``repos[<path>]``: ``anchor`` (main's tip when written), ``landing`` (ref → where a LANDED sha landed),
    ``resolve`` (ref → ``[full sha, the main commit it became]``). A section whose anchor is off main's first-parent
    line (main rewritten) is dropped whole. ``files[<path>][ref]``: a commit's own files (``git show``), which no
    rewrite changes. A "not landed", "not in this repo" or unreadable answer is never stored. Every read or write
    error is a miss: it is only a cache (drop it by deleting the file). CC43 Do 5: a save by a run that used ``files``
    drops each entry no ``landing`` entry names (by its ref or its sha) and this run did not use."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = self._read()
        self.dirty = False
        self.used: dict[str, set[str]] = {}  # CC43: the ``files`` entries this run read or wrote

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            data = {}
        for key in ("repos", "files"):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        data["repos"] = {k: v for k, v in data["repos"].items() if isinstance(v, dict)
                         and isinstance(v.get("landing"), dict) and isinstance(v.get("resolve"), dict)}
        data["files"] = {k: v for k, v in data["files"].items() if isinstance(v, dict)}
        return data

    def section(self, repo: str, position: dict[str, int]) -> dict[str, Any]:
        """``repo``'s answers when its anchor is still on main's first-parent line, else a new empty section."""
        tip = min(position, key=position.__getitem__) if position else ""
        sec = self.data["repos"].get(repo)
        if not sec or sec.get("anchor") not in position:
            sec = {"anchor": tip, "landing": {}, "resolve": {}}
            self.data["repos"][repo] = sec
            self.dirty = self.dirty or bool(position)  # a dropped section is written out too
        sec["tip"] = tip  # where this run's line ends: the anchor it writes
        return sec

    def put(self, sec: dict[str, Any], kind: str, ref: str, value: Any) -> None:
        sec[kind][ref] = value
        self.dirty = True

    def files(self, repo: str, ref: str) -> list[str] | None:
        self.used.setdefault(repo, set()).add(ref)
        got = self.data["files"].get(repo, {}).get(ref)
        return list(got) if isinstance(got, list) else None

    def put_files(self, repo: str, ref: str, files: list[str]) -> None:
        self.used.setdefault(repo, set()).add(ref)
        self.data["files"].setdefault(repo, {})[ref] = list(files)
        self.dirty = True

    def _pruned(self, out: dict[str, Any]) -> dict[str, Any]:
        """``out["files"]`` without the entries no landing entry names and this run did not use (CC43 Do 5)."""
        named = {str(x) for sec in out["repos"].values() for ref, got in sec["landing"].items()
                 for x in (ref, got.get("sha") if isinstance(got, dict) else None) if x}
        kept: dict[str, Any] = {}
        for repo, files in out["files"].items():
            mine = self.used.get(repo, set())
            keep = {ref: v for ref, v in files.items() if ref in named or ref in mine}
            if keep:
                kept[repo] = keep
        return kept

    def save(self) -> None:
        """Merge with what another run wrote meanwhile (its entries kept when its anchor is ours), then replace."""
        if not self.dirty:
            return
        import fcntl

        fd = -1
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # CC41 Do 6: read, merge and replace under the cache's own lock (two runs saving at once kept one)
            fd = os.open(f"{self.path}.lock", os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            disk = AnswerCache(self.path).data
            out: dict[str, Any] = {"repos": {}, "files": disk["files"]}
            for repo, mine in self.data["repos"].items():
                theirs = disk["repos"].get(repo)
                same = bool(theirs) and theirs.get("anchor") == mine.get("anchor")
                out["repos"][repo] = {
                    "anchor": mine.get("tip") or mine.get("anchor"),
                    "landing": {**(theirs["landing"] if same else {}), **mine["landing"]},
                    "resolve": {**(theirs["resolve"] if same else {}), **mine["resolve"]}}
            for repo, files in self.data["files"].items():
                out["files"].setdefault(repo, {}).update(files)
            if self.used:
                out["files"] = self._pruned(out)
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(out, separators=(",", ":")))
            os.replace(tmp, self.path)
            for repo, mine in self.data["repos"].items():
                mine["anchor"] = out["repos"][repo]["anchor"]
            self.dirty = False
        except OSError:
            pass
        finally:
            if fd >= 0:
                os.close(fd)


_CACHES: dict[str, AnswerCache] = {}


def open_cache() -> AnswerCache | None:
    """This process's cache (one per path), saved at exit; None when ``CC_LANDING_CACHE=off``."""
    path = cache_path()
    if path is None:
        return None
    key = str(path)
    if key not in _CACHES:
        _CACHES[key] = AnswerCache(path)
    return _CACHES[key]


@atexit.register
def _save_caches() -> None:
    for c in list(_CACHES.values()):
        c.save()


class History:
    """main's first-parent line, read once, and where a commit landed on it.

    ``others``: the repos in ``prompts.repos`` (CC11: CC9/CC10 list hooks-repo shas). A sha that is not in this repo
    is looked up in each of them; a hit there carries ``repo`` (its name) and ``live_at_merge``."""

    def __init__(self, repo: str, branch: str = "main", name: str | None = None, live_at_merge: bool = False,
                 others: list[History] | None = None, cache: AnswerCache | None = None) -> None:
        self.repo, self.branch, self.name, self.live_at_merge = repo, branch, name, live_at_merge
        self.others = list(others or [])
        out = self._git("log", "--first-parent", "--format=%H %ct", branch) or ""
        rows = [line.split() for line in out.splitlines() if line]
        self.position = {sha: i for i, (sha, _) in enumerate(rows)}  # 0 = main's tip; higher = older
        reached = self._reached()
        self.first_parent = {sha: max(int(ct), reached(self.position[sha]) or 0) for sha, ct in rows}
        self._resolved: dict[str, str | None] = {}
        self.cache = cache
        self._sec = cache.section(os.path.normpath(repo), self.position) if cache is not None else None

    def _reached(self) -> Callable[[int], int | None]:
        """position → the earliest time main's reflog held a tip at or above it, else None (CC12, live 11-01: R3
        merged main into its branch and main fast-forwarded at 08:58, so `6ba6cc1e1` sat on the first-parent line
        with its 10-30 23:15 committer date, and every unit "started after it landed")."""
        ref = self.branch if self.branch.startswith("refs/") else f"refs/heads/{self.branch}"
        out = self._git("reflog", "show", "--date=unix", "--format=%H %gd", ref) or ""
        seen = []
        for line in out.splitlines():
            m = re.match(r"([0-9a-f]{40}) \S*@\{(\d+)\}$", line.strip())
            if m and m.group(1) in self.position:  # an old tip no longer on the line says nothing about it
                seen.append((self.position[m.group(1)], int(m.group(2))))
        seen.sort()
        tops, earliest, low = [], [], None
        for pos, t in seen:
            low = t if low is None else min(low, t)
            tops.append(pos)
            earliest.append(low)

        def at(position: int) -> int | None:
            i = bisect.bisect_right(tops, position)
            return earliest[i - 1] if i else None
        return at

    def _git(self, *args: str) -> str | None:
        try:
            p = subprocess.run(["git", "-C", self.repo, *args], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        return p.stdout if p.returncode == 0 else None

    def landing(self, ref: str) -> tuple[dict[str, Any] | None, str | None]:
        """({sha, landed, files}, None), or (None, why it can't be checked); a sha in another listed repo lands there
        (``repo``, ``live_at_merge`` set), and only one in no repo is "not in any repo"."""
        hit = self._cached(ref)
        if hit is not None:
            return hit, None
        for other in self.others:  # CC32: a cached hit in another repo skips this repo's "not in this repo" call
            hit = other._cached(ref)
            if hit is not None:
                return {**hit, "repo": other.name, "live_at_merge": other.live_at_merge}, None
        got, why = self._landing(ref)
        self._store(ref, got)
        if got is not None or why != f"{ref} is not in this repo" or not self.others:
            return got, why
        for other in self.others:
            got, why = other._landing(ref)
            other._store(ref, got)
            if got is not None:
                return {**got, "repo": other.name, "live_at_merge": other.live_at_merge}, None
            if why != f"{ref} is not in this repo":
                return None, f"{other.name}:{why}"
        return None, f"{ref} is not in any repo"

    def _cached(self, ref: str) -> dict[str, Any] | None:
        got = self._sec["landing"].get(ref) if self._sec is not None else None
        if not (isinstance(got, dict) and isinstance(got.get("sha"), str) and isinstance(got.get("landed"), int)
                and isinstance(got.get("files"), list)):
            return None
        return {"sha": got["sha"], "landed": got["landed"], "files": list(got["files"])}

    def _store(self, ref: str, got: dict[str, Any] | None) -> None:
        """Only a landed answer (CC32: "not on main yet" can change, so it is never stored)."""
        if got is not None and self.cache is not None and self._sec is not None:
            self.cache.put(self._sec, "landing", ref, {"sha": got["sha"], "landed": got["landed"],
                                                       "files": list(got["files"])})

    def _landing(self, ref: str) -> tuple[dict[str, Any] | None, str | None]:
        full = (self._git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") or "").strip()
        if not full:
            return None, f"{ref} is not in this repo"
        if full in self.first_parent:
            landed = self.first_parent[full]
            base = (self._git("rev-parse", "--verify", "--quiet", f"{full}^1") or "").strip()
        else:
            if self._git("merge-base", "--is-ancestor", full, self.branch) is None:
                return None, f"{ref} is not on {self.branch}"
            # its descendants on the first-parent line; the oldest one merged it (--first-parent would also
            # restrict --ancestry-path to first-parent edges and find nothing)
            after = (self._git("rev-list", "--ancestry-path", f"{full}..{self.branch}") or "").split()
            merges = [sha for sha in after if sha in self.first_parent]
            if not merges:
                return None, f"{ref}: no landing commit found on {self.branch}"
            merge = max(merges, key=self.position.__getitem__)
            landed = self.first_parent[merge]
            # a merge named by sha stands for its branch; a plain commit is only its own change (live 11-01: A03
            # merged main into its branch and main fast-forwarded, so main's own commits came in as "branch" ones
            # and were charged every file the branch changed since its fork)
            merged = len((self._git("rev-list", "--parents", "-n", "1", full) or "").split()) > 2
            base = ((self._git("merge-base", f"{merge}^1", full) if merged
                     else self._git("rev-parse", "--verify", "--quiet", f"{full}^1")) or "").strip()
        raw = (self._git("diff", "-z", "--name-only", "--no-renames", base, full) if base
               else self._git("show", "-z", "--name-only", "--format=", full))
        if raw is None:  # an empty list would read as "no unit needed"
            return None, f"{ref}: its files could not be read"
        return {"sha": full, "landed": landed, "files": [f for f in raw.split("\0") if f.strip()]}, None

    def resolve(self, ref: str) -> str | None:
        """The commit on main that ``ref`` became: itself when on main, else the one with the same ``git patch-id``
        (or, failing that, the same subject and author email) committed since a day before it. None when none is.

        Live 11-01: R9's ``0fa179e48`` was rebased to ``cda15d991`` before the merge, so deploy-check called R9
        unchecked and deploy-plan showed it "not on main" although it shipped."""
        if ref in self._resolved:
            return self._resolved[ref]
        hit = self._sec["resolve"].get(ref) if self._sec is not None else None
        if isinstance(hit, list) and len(hit) == 2 and all(isinstance(x, str) and x for x in hit):
            self._resolved[ref] = hit[1]
            return hit[1]
        full = (self._git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") or "").strip()
        new = None
        if full and self._git("merge-base", "--is-ancestor", full, self.branch) is not None:
            new = full
        elif full:
            ct = (self._git("log", "-1", "--format=%ct%x00%s%x00%ae", full) or "").strip().split("\0")
            if len(ct) == 3 and ct[0].isdigit():
                since = f"--since=@{int(ct[0]) - 86400}"
                mine = self._patch_ids(self._git("show", full) or "")
                found = self._patch_ids(self._git("log", "-p", "--reverse", since, self.branch) or "")
                new = next((sha for sha, pid in found if mine and pid == mine[0][1] and sha != full), None)
                if new is None:
                    rows = (self._git("log", "--reverse", since, "--format=%H%x00%s%x00%ae", self.branch) or "").splitlines()
                    new = next((r.split("\0")[0] for r in rows if r.split("\0")[1:] == ct[1:]), None)
        self._resolved[ref] = new
        if new and self.cache is not None and self._sec is not None:  # never a None: a sha may still land
            self.cache.put(self._sec, "resolve", ref, [full, new])
        return new

    def short(self, ref: str) -> str:
        """``ref``'s 9-character sha (from the resolve cache when it holds it)."""
        hit = self._sec["resolve"].get(ref) if self._sec is not None else None
        if isinstance(hit, list) and hit and isinstance(hit[0], str) and hit[0]:
            return hit[0][:9]
        return (self._git("rev-parse", "--short=9", ref) or ref).strip()[:9]

    def _patch_ids(self, diff: str) -> list[tuple[str, str]]:
        """[(commit, patch id)] of ``git show``/``git log -p`` output (merges have no patch, so none)."""
        if not diff:
            return []
        try:
            p = subprocess.run(["git", "-C", self.repo, "patch-id", "--stable"], input=diff, capture_output=True,
                               text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return []
        return [(c, pid) for pid, c in (line.split() for line in p.stdout.splitlines() if len(line.split()) == 2)]


def history_for(spec: dict[str, Any]) -> History:
    """The prompts repo's main line, with every other repo in ``prompts.repos`` to look a sha up in."""
    primary = os.path.normpath(str(spec["repo"]))
    cache = open_cache()  # CC32
    others = []
    for r in spec.get("repos") or []:
        path = str((r or {}).get("path") or "") if isinstance(r, dict) else ""
        if path and os.path.normpath(path) != primary and os.path.isdir(path):
            others.append(History(path, str(r.get("branch") or "main"), name=str(r.get("name") or Path(path).name),
                                  live_at_merge=bool(r.get("live_at_merge")), cache=cache))
    return History(str(spec["repo"]), str(spec.get("main_branch") or "main"), others=others, cache=cache)


commits_of = pc.commits_of


def check(prompts: list[Any], umap: dict[str, Any], history: History,
          only: set[str] | None = None) -> list[dict[str, Any]]:
    """Each on-main/deployed prompt's commits, units and state. ``only`` (CC32): the prompt rels to check, the rest
    skipped (the view's restart plan); None = every one (deploy-plan, deploy-ready, deploy-run)."""
    starts: dict[str, int | None] = {}

    def start(unit: str) -> int | None:
        if unit not in starts:
            starts[unit] = unit_started(unit)
        return starts[unit]

    out = []
    for p in prompts:
        if p.status not in CHECKED or (only is not None and p.rel not in only):
            continue
        e: dict[str, Any] = {"module": p.module, "id": p.id, "name": p.name, "rel": p.rel, "status": p.status,
                             "commits": [], "needs": [], "live": [], "waits": [], "starts": {}, "landed": None,
                             "live_since": None, "half_since": None, "reason": None}
        out.append(e)
        refs = commits_of(p.meta)
        skipped = []
        need_by: dict[str, int] = {}  # unit -> the latest landing among the commits that need it
        at_merge = False
        seen: set[str] = set()
        for ref in refs:
            got, why = history.landing(ref)
            old = None
            if got is None and str(why).endswith(f"not on {history.branch}"):
                new = history.resolve(ref)
                if new:
                    old = history.short(ref)
                    got, why = history.landing(new)
            if got is None:
                skipped.append(why)
                continue
            repo = got.get("repo")
            if (repo, got["sha"]) in seen:  # a rebased sha listed next to its new one: one commit
                continue
            seen.add((repo, got["sha"]))
            # another repo's commit needs none of this map's units (its own code is live when it lands, or not ours)
            units, merge_live = (set(), bool(got.get("live_at_merge"))) if repo else needs(got["files"], umap)
            at_merge = at_merge or merge_live
            row = {"sha": f"{repo}:{got['sha'][:9]}" if repo else got["sha"][:9], "landed": got["landed"],
                   "needs": sorted(units), "files": got["files"]}
            if repo:
                row["repo"] = repo
            if old:
                row["rebased_from"] = old
            e["commits"].append(row)
            for u in units:
                need_by[u] = max(need_by.get(u, 0), got["landed"])
        if not e["commits"]:
            e["state"] = "unchecked"
            e["reason"] = "; ".join(skipped) if skipped else "no commit in its frontmatter"
            continue
        e["landed"] = max(c["landed"] for c in e["commits"])
        e["reason"] = "; ".join(skipped) or None
        order = umap.get("order") or []
        e["needs"] = sorted(need_by, key=lambda u: (order.index(u) if u in order else len(order), u))
        e["starts"] = {u: start(u) for u in e["needs"]}
        e["live"] = [u for u in e["needs"] if (start(u) or 0) >= need_by[u]]
        e["waits"] = [u for u in e["needs"] if u not in e["live"]]
        if not e["needs"]:
            e["state"] = "live" if at_merge else "no-unit"
            e["live_since"] = e["landed"] if at_merge else None
        elif not e["waits"]:
            e["state"] = "live"
            e["live_since"] = max(int(start(u) or 0) for u in e["needs"])
        elif e["live"]:
            e["state"] = "half"
            e["half_since"] = min(int(start(u) or 0) for u in e["live"])
        else:
            e["state"] = "waiting"
    if history.cache is not None:
        history.cache.save()
    return out
