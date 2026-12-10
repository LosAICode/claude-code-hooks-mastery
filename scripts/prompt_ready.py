"""deploy-ready: is a deploy safe now? Every check is a read; nothing here restarts, applies or writes anything.

The answer to a peer's "can I deploy?" (CC9: on 11-01 00:05 the /cc session checked by hand: freeze, builds, calls,
memory, locks, merge state, dirty modules/, deploy-plan, unit start times). The guards are the map's
``deploy.guards``; the rest take their parameters from ``deploy.ready_checks`` (defaults below):

- ``min_available_mb``: ``MemAvailable`` floor (10-31 01:14: two suites at once OOM-killed ``-celery``).
- ``locks``: lock files a running job holds (``flock -n <f> true``: exit 1 = held; a missing file is free).
- ``queue_locks``: lock files a deploy reports and never waits on (CC36, owner 11-13: the sandbox wave lock). The
  check names the holder (its sandbox prompt, session, pid) and how many runs queue; deploy-run takes the lock
  if it is free, else restarts with the memory floor checked before each step.
- ``floor_wait_every_s`` / ``floor_wait_for_s`` (CC144): while the sandbox lock is held, a low floor before a later
  step is read again every 30 s for up to 300 s before the run stops (0 = no wait); low before the first step,
  nothing restarts.
- ``merge_state``: no merge or rebase half done in the live tree.
- ``dirty_units``: no uncommitted file a unit (or the merge) would load.
- ``migration_chain``: each migration to apply chains from prod's ``alembic_version`` or another shipped one, and
  the files have one head.
- ``landing_window_min``: no other live session mid-commit into the repo, or landed code there in the window.

Always: no prompt that would ship is held by the owner (``hold:`` in its frontmatter, ``command_center.py hold``).
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import prompt_center as pc
import prompt_deploy as pd
import prompt_plan as pp

MEMINFO = "/proc/meminfo"
FREEZE_FILE = "/run/lock/neurogen-deploy-freeze"
DOCS_ONLY_PREFIXES = ("Documentation/", "reports/")  # = session_tracker.DOCS_ONLY_PREFIXES (the landing guard)

DEFAULTS = {"min_available_mb": 1500, "locks": [], "merge_state": True, "dirty_units": True, "migration_chain": True,
            "landing_window_min": 10, "main_line": True, "verify": True,
            "floor_wait_every_s": 30, "floor_wait_for_s": 300}
STATUS_COMMIT_PREFIX = "docs(prompts):"  # command_center.py's own commits: they change no unit


def _check(name: str, ok: bool, detail: str = "") -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def options(umap: dict[str, Any]) -> dict[str, Any]:
    return {**DEFAULTS, **((umap.get("deploy") or {}).get("ready_checks") or {})}


def own_session() -> str | None:
    return os.environ.get("CLAUDE_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or None


def _ancestors(pid: int, limit: int = 64) -> list[int]:
    """``pid``'s parent, grandparent, … up to init (read from /proc; empty where there is none)."""
    out: list[int] = []
    while pid > 1 and len(out) < limit:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
        out.append(pid)
    return out


def own_session_ids() -> set[str]:
    """CC26 Do 4: every session this process runs under: the env var's, and each Claude Code session whose pid is an
    ancestor of this process (a ``request`` run without the env var named its own session as the holder)."""
    up = set(_ancestors(os.getpid()))
    mine = {str(d["sessionId"]) for d in pc.claude_sessions() if _int(d.get("pid")) in up}
    own = own_session()
    return mine | ({own} if own else set())


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def verdict(checks: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    """(every check OK, the reasons to wait: ``<name>: <detail>``)."""
    waits = [f"{c['name']}: {c['detail']}" if c["detail"] else c["name"] for c in checks if not c["ok"]]
    return not waits, waits


def health_ok(out: str) -> bool:
    """``/api/health`` ×3 reads ``200 200 200``: three codes, every one 200."""
    codes = (out or "").split()
    return len(codes) == 3 and all(c == "200" for c in codes)


# --- the checks ----------------------------------------------------------------------------------------------------


def guards(umap: dict[str, Any], plan: dict[str, Any], run: Any = subprocess.run) -> list[dict[str, Any]]:
    """Every ``deploy.guards`` entry; a ``before:`` guard only when one of its units ships."""
    groups = umap.get("groups") or {}
    shipping = set(plan.get("units") or [])
    for st in plan.get("steps") or []:
        shipping |= {st["unit"], *st.get("units", [])}
    out = []
    for g in (umap.get("deploy") or {}).get("guards") or []:
        before = g.get("before") or []
        if before and not any(b in shipping or any(m in shipping for m in groups.get(b, [])) for b in before):
            continue
        try:
            p = run(str(g["command"]), shell=True, capture_output=True, text=True, timeout=30)
            got = (p.stdout or "").strip()
        except (OSError, subprocess.SubprocessError) as e:
            out.append(_check(g["name"], False, f"could not run ({type(e).__name__})"))
            continue
        want = str(g.get("expect", ""))
        out.append(_check(g["name"], got == want, "" if got == want else f"reads {got[:80]!r}, expected {want!r}"))
    return out


def memory(min_mb: int, meminfo: str | None = None) -> dict[str, Any]:
    try:
        text = Path(meminfo or MEMINFO).read_text()
        kb = int(re.search(r"^MemAvailable:\s+(\d+)", text, re.MULTILINE).group(1))  # type: ignore[union-attr]
    except (OSError, AttributeError, ValueError):
        return _check("memory", False, "MemAvailable unread")
    mb = kb // 1024
    return _check("memory", mb >= int(min_mb), f"{mb} MB available" + ("" if mb >= int(min_mb) else f", needs {min_mb}"))


def _held(f: str, run: Any = subprocess.run) -> bool:
    if not os.path.exists(f):  # nobody holds a lock file that is not there (and flock would create it)
        return False
    try:
        return run(["flock", "-n", f, "true"], capture_output=True, text=True, timeout=10).returncode != 0
    except (OSError, subprocess.SubprocessError):
        return True


def locks(files: list[str], run: Any = subprocess.run) -> dict[str, Any]:
    held = [f for f in files if _held(f, run)]
    return _check("locks", not held, f"held: {', '.join(held)}" if held else "")


_SBX_ROOT = re.compile(r"--root=\S*?/sbx-(\S+?)-\d+(?:\s|$)")


def _cmdline(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        return None


_SESSIONS_MEMO: list[Any] = [0.0, None, None]  # CC43: [when, dir, by_pid]: one sessions scan per 10 s, not one per pid


def _session_pids() -> dict[int | None, str]:
    now, where = time.monotonic(), str(pc.sessions_dir())
    if _SESSIONS_MEMO[2] is None or _SESSIONS_MEMO[1] != where or now - _SESSIONS_MEMO[0] > 10:
        _SESSIONS_MEMO[:] = [now, where, {_int(d.get("pid")): str(d["sessionId"]) for d in pc.claude_sessions()
                                          if d.get("sessionId")}]
    return _SESSIONS_MEMO[2]


def _session_of(pid: int) -> str | None:
    """The Claude Code session ``pid`` runs under: the first ancestor (or itself) that is a session's process."""
    by_pid = _session_pids()
    return next((by_pid[p] for p in [pid, *_ancestors(pid)] if p in by_pid), None)


def _who(pid: int, cmdline: Any, session_of: Any) -> dict[str, Any]:
    cmd = cmdline(pid) or ""
    m = _SBX_ROOT.search(cmd)
    sid = session_of(pid)
    return {"pid": pid, "prompt": m.group(1) if m else (cmd.split()[0].rsplit("/", 1)[-1] if cmd else None),
            "session": sid[:8] if sid else None}


def lock_queue(path: str, run: Any = subprocess.run, cmdline: Any = _cmdline, session_of: Any = _session_of
               ) -> dict[str, Any]:
    """CC36 Do 2: ``{holder: {pid, prompt, session} | None, waiters: [...]}`` for one lock file, from ``lslocks``
    (a waiter's MODE ends in ``*`` and names its BLOCKER; the holder's does not). Newest waiter first, as lslocks
    lists them. Empty when lslocks is missing or fails."""
    try:
        p = run(["lslocks", "-n", "-o", "PID,BLOCKER,MODE,PATH"], capture_output=True, text=True, timeout=10)
        rows = p.stdout.splitlines() if p.returncode == 0 else []
    except (OSError, subprocess.SubprocessError):
        rows = []
    holder, waiters = None, []
    for line in rows:
        parts = line.split()
        if len(parts) < 3 or parts[-1] != path or not parts[0].isdigit():
            continue
        pid, waiting = int(parts[0]), parts[-2].endswith("*")
        if waiting:
            waiters.append(_who(pid, cmdline, session_of))
        elif holder is None:
            holder = _who(pid, cmdline, session_of)
    return {"holder": holder, "waiters": waiters}


def _label(w: dict[str, Any]) -> str:
    return f"{w.get('prompt') or 'pid ' + str(w['pid'])} (" + ", ".join(
        x for x in (w.get("session"), f"pid {w['pid']}") if x) + ")"


def queue_check(files: list[str], run: Any = subprocess.run, cmdline: Any = _cmdline, session_of: Any = _session_of
                ) -> dict[str, Any]:
    """CC36 (owner 11-13): the sandbox lock never makes a deploy WAIT; this says who holds it and how many runs
    queue (``held by security-L28 (eeee5555, pid 31) · 2 sandbox runs queued: crm-CRM2, nightly``)."""
    parts, out = [], {"holder": None, "waiters": [], "path": None}
    for f in files:
        if not _held(f, run):
            continue
        q = lock_queue(f, run, cmdline, session_of)
        n = len(q["waiters"])
        names = ", ".join(w.get("prompt") or f"pid {w['pid']}" for w in q["waiters"][:6]) + (", …" if n > 6 else "")
        parts.append(f"held by {_label(q['holder']) if q['holder'] else 'another process'} · "
                     f"{n} sandbox run{'' if n == 1 else 's'} queued" + (f": {names}" if n else ""))
        if out["path"] is None:
            out = {**q, "path": f}
    return {**_check("sandbox lock", True, "; ".join(parts) or "free"), **out}


def merge_state(repo: str, run: Any = subprocess.run) -> dict[str, Any]:
    found = []
    for name in ("MERGE_HEAD", "rebase-merge", "rebase-apply"):
        try:
            p = run(["git", "-C", repo, "rev-parse", "--git-path", name], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return _check("merge state", False, "git unread")
        path = (p.stdout or "").strip()
        if path and os.path.exists(path if os.path.isabs(path) else os.path.join(repo, path)):
            found.append(name)
    return _check("merge state", not found, f"{', '.join(found)} in {repo}: a merge or rebase is half done" if found else "")


DEPLOY_RUN_LOCK = "/run/lock/cc-deploy-run.lock"  # = deploy_windows.DEPLOY_LOCK
_LANDS = re.compile(r"\bgit\b[^;&|]*\s(?:merge|commit|push|rebase)\b|\bdeploy-run(?!\S)|\brestart_web\.sh\b"
                    r"|\bsystemctl\s+restart\b")


def stop_refusal(sid: str, pid: Any, window: dict[str, Any] | None, lock_files: list[str], repos: list[str]
                 ) -> str | None:
    """CC89: why the desk must not stop session ``sid`` (process ``pid``) now, or None. A conductor session has no
    tracker record, so this reads processes, locks and git, never ``pending_heads``. A restart window or deploy lock
    whose holder names no session (cron, a detached deploy-run), and a half-done merge, refuse every stop."""
    if window:
        owner = _session_of(_int(window.get("pid")) or 0)
        if owner in (None, sid):
            return "it holds the restart window" if owner else "a restart window is open and nobody can say whose it is"
    for f in lock_files:
        holder = lock_queue(f)["holder"]
        if holder and holder["session"] in (None, sid[:8]):
            return f"a deploy is in progress ({os.path.basename(f)} is held)"
    top = _int(pid)
    for d in Path("/proc").glob("[0-9]*") if top else []:
        m = _LANDS.search(_cmdline(int(d.name)) or "")
        if m and top in _ancestors(int(d.name)):
            return f"it is running a merge, commit or deploy now ({' '.join(m.group(0).split())[:60]})"
    for repo in repos:
        got = merge_state(repo)
        if not got["ok"]:
            return got["detail"]
    return None


def dirty_units(repo: str, umap: dict[str, Any], run: Any = subprocess.run) -> dict[str, Any]:
    try:
        p = run(["git", "-C", repo, "status", "--porcelain", "-z"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return _check("uncommitted changes", False, "git status unread")
    if p.returncode != 0:
        return _check("uncommitted changes", False, "git status unread")
    tokens, files = (p.stdout or "").split("\0"), []
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        files.append(entry[3:])
        if entry[0] in "RC":  # a rename's second token is its old path
            i += 1
    hits = [f for f in files if any(pd.needs([f], umap))]
    if not hits:
        return _check("uncommitted changes", True)
    more = f" (+{len(hits) - 5} more)" if len(hits) > 5 else ""
    return _check("uncommitted changes", False, f"{len(hits)} uncommitted unit files: {', '.join(hits[:5])}{more}")


def migration_chain(plan: dict[str, Any], prod: list[str] | None, repo: str, umap: dict[str, Any]) -> dict[str, Any]:
    mig_dir = str((umap.get("deploy") or {}).get("migrations") or "").rstrip("/")
    files = pp.migration_files(repo, mig_dir) if mig_dir else {}
    todo = [m for m in plan.get("migrations") or [] if not m.get("applied_at_boot") and not m.get("in_prod")]
    problems = []
    if todo and not prod:
        return _check("migration chain", False, "alembic_version unread: cannot tell what prod has")
    graph = {rev: downs for rev, downs in (pp.revision_of(t) for t in files.values()) if rev}
    applied = pp.applied_revisions(files, prod) if prod else set()
    shipped = {pp.revision_of(files.get(m["file"], ""))[0] for m in plan.get("migrations") or []}
    for m in todo:
        rev, downs = pp.revision_of(files.get(m["file"], ""))
        if not rev:
            problems.append(f"{m['file']}: no revision")
            continue
        loose = [d for d in downs if d not in applied and d not in shipped]
        if loose or not downs and applied:
            problems.append(f"{rev} chains from {', '.join(loose) or 'nothing'}, not prod ({', '.join(prod or [])})")
    heads = sorted(set(graph) - {d for downs in graph.values() for d in downs})
    if graph and len(heads) != 1:
        problems.append(f"{len(heads)} heads ({', '.join(heads)})")
    return _check("migration chain", not problems, "; ".join(problems))


def _needs_no_unit(repo: str, sha: str, umap: dict[str, Any] | None) -> bool:
    """A commit whose files the map sends to no unit (tests, docs); unreadable or unknown = it may need one."""
    if not umap:
        return False
    files = _changed_files(repo, sha)
    return bool(files) and pd.needs(files, umap) == (set(), False)


def _changed_files(repo: str, sha: str) -> list[str]:
    try:
        p = subprocess.run(["git", "-C", repo, "show", "-z", "--name-only", "--format=", sha], capture_output=True,
                           text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    return [f for f in p.stdout.split("\0") if f.strip()] if p.returncode == 0 else []


def _docs_only(repo: str, sha: str) -> bool:
    """CC14: a commit touching only Documentation/ or reports/ (a register row, a prompt) never blocks a restart,
    whatever the unit map says (live 11-02: two docs commits held the 11:36 and 12:20 restarts). A merge lists no
    files here, so it always counts."""
    files = _changed_files(repo, sha)
    return bool(files) and all(f.startswith(DOCS_ONLY_PREFIXES) for f in files)


def landing(sessions: list[dict[str, Any]], repo: str, now: float, window_min: float,
            own: str | None = None, also: list[str] | None = None,
            umap: dict[str, Any] | None = None) -> dict[str, Any]:
    """Another live session committing into the repo now (a HEAD snapshot not yet closed), or landed code there in
    the window (the tracker stores no commands: only the pending snapshot and the commit rows).

    Not counted (CC11, live 11-01 07:42: A03's request waited on its own one-file test commit): the sessions in
    ``also`` (the request's own session) and, with the map, a commit that needs no unit."""
    target = os.path.normpath(repo)
    window = float(window_min) * 60
    found = []
    live = pc.live_session_ids(sessions, now)
    skip = [x[:8] for x in [own, *(also or [])] if x]
    for s in sessions:
        sid = str(s["session_id"])
        if sid not in live or sid[:8] in skip:  # its own deploy-ready call snapshots HEAD too
            continue
        who = str(s.get("name") or sid[:8])
        for snap in (s.get("pending_heads") or {}).values():
            dirs = snap["landing"] if "landing" in snap else (snap.get("heads") or {})  # CC14: git commit/merge only
            if (any(os.path.normpath(d) == target for d in dirs)
                    and 0 <= now - float(snap.get("ts") or 0) <= window):
                found.append(f"{who} is landing")
                break
        for c in s.get("commits") or []:
            when = pc._parse_iso(c.get("ts"))
            if (when is None or os.path.normpath(str(c.get("dir") or "")) != target
                    or str(c.get("subject") or "").startswith(STATUS_COMMIT_PREFIX)):
                continue
            if 0 <= now - when <= window and not _docs_only(repo, str(c.get("sha"))) and not _needs_no_unit(
                    repo, str(c.get("sha")), umap):
                found.append(f"{who} landed {str(c.get('sha'))[:9]} {int((now - when) // 60)} min ago")
    return _check("no session landing", not found, "; ".join(dict.fromkeys(found)))


def main_line(repo: str, root: str, now: float, branch: str = "main", days: float = 3) -> dict[str, Any]:
    """WAIT while main's newest landing put a branch on its first-parent line (CC11: A03's fast-forward, 11-01)."""
    import prompt_mainline as ml

    found = ml.findings(repo, branch, now - float(days) * 86400)
    bad = [f for f in found[:1] if ml.newest_landing(repo, f["sha"], root, branch)]
    return _check("main line", not bad, ml.line_text(bad[0]) if bad else "")


def verify(cfg: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """WAIT while no /verify record covers main's code: the verify gate would block the restart (CC12; Assistants 2
    asked, 11-01). None while the gate is off (no ``board_gate.repo``)."""
    import session_tracker as st

    gate = (st.load_config() if cfg is None else cfg).get("board_gate")
    repo = str(gate.get("repo") or "") if isinstance(gate, dict) else ""
    if not repo:
        return None
    why = st._unverified_code(repo, str(gate.get("branch") or "main"), list(gate.get("code_paths") or []), st.run_git)
    return _check("verify", not why, why or "")


def verify_gap(cfg: dict[str, Any] | None = None, prompts: list[Any] | None = None) -> list[dict[str, str]]:
    """CC21: what the next /verify must cover, oldest first: each commit on the branch's first-parent line after the
    newest verify record on it that changes ``board_gate.code_paths`` (a ``--no-ff`` merge by its first-parent diff),
    as ``{sha, subject, prompt}``; ``prompt`` is ``<module>/<ID>`` of the prompt whose ``commits:`` names it (or, for
    a merge, a commit it brought in), else ``unclaimed``. Empty while the gate is off, no record is on the branch
    (the verify line says so), or the gate passes (the record's code matches the branch's: the same net diff)."""
    import session_tracker as st

    gate = (st.load_config() if cfg is None else cfg).get("board_gate")
    repo = str(gate.get("repo") or "") if isinstance(gate, dict) else ""
    if not repo:
        return []
    branch, paths = str(gate.get("branch") or "main"), list(gate.get("code_paths") or [])
    try:
        if st._unverified_code(repo, branch, paths, st.run_git) is None:
            return []
        rec = next((r["sha"] for r in st._verify_records()
                    if st.run_git(repo, "merge-base", "--is-ancestor", r["sha"], branch, ok_codes=(0, 1, 128))[0] == 0),
                   None)
        if rec is None:
            return []
        _, out = st.run_git(repo, "rev-list", "--first-parent", "--reverse", f"{rec}..{branch}", "--", *paths)
        shas = out.split()
        if not shas:
            return []
        _, log = st.run_git(repo, "show", "-s", "--format=%H%x00%P%x00%s", *shas)
    except st.GitError:
        # CC33 Do 8: unknown is not empty (the Needs-you verify line used to vanish on a git error)
        return [{"sha": "", "subject": "git failed", "prompt": UNREADABLE}]
    info = {}
    for line in log.splitlines():
        sha, parents, subject = (line.split("\x00", 2) + ["", ""])[:3]
        info[sha] = (parents.split(), subject)
    rows = []
    for sha in shas:
        parents, subject = info.get(sha, ([], ""))
        ref = gap_prompt([sha], subject, prompts or [])
        if ref is None and len(parents) > 1:
            try:
                ref = gap_prompt(st.run_git(repo, "rev-list", f"{sha}^1..{sha}")[1].split(), "", prompts or [])
            except st.GitError:
                pass
        rows.append({"sha": sha, "subject": subject, "prompt": ref or "unclaimed"})
    return rows


UNREADABLE = "unreadable"


def gap_prompt(candidates: list[str], subject: str, prompts: list[Any]) -> str | None:
    """``<module>/<ID>`` a gap commit belongs to: the prompt its subject names (CC33 Do 4: a session holding HF14
    landed HF17, so HF14's ``commits:`` listed the HF17 merge), else the first prompt whose ``commits:`` names one of
    ``candidates``."""
    named = pc.prompt_named_in(subject, prompts) if subject else None
    if named is not None:
        return f"{named.module}/{named.id or named.name}"
    return next((f"{p.module}/{p.id or p.name}" for p in prompts for short in pc.commits_of(p.meta)
                 if any(c.startswith(short) for c in candidates)), None)


def gap_lines(gap: list[dict[str, str]], limit: int = 10, indent: str = "      ") -> list[str]:
    """One line per gap commit (``<sha9> <subject> (<prompt>)``), the first ``limit``, then ``and N more``."""
    if gap and gap[0]["prompt"] == UNREADABLE:
        return [f"{indent}verify: unreadable ⚠ (git failed)"]
    lines = [f"{indent}{g['sha'][:9]} {g['subject'][:80]} ({g['prompt']})" for g in gap[:limit]]
    return lines + ([f"{indent}and {len(gap) - limit} more"] if len(gap) > limit else [])


def gap_summary(gap: list[dict[str, str]], limit: int = 3) -> str:
    """``run /verify: covers 2 commits (3b8f9f5b7 B8, 37cefa09a A14)``: the Needs you line."""
    if gap and gap[0]["prompt"] == UNREADABLE:
        return "verify: unreadable ⚠ (git failed; run /verify to be safe)"
    parts = [f"{g['sha'][:9]} {g['prompt'].rsplit('/', 1)[-1]}" for g in gap[:limit]]
    more = [f"and {len(gap) - limit} more"] if len(gap) > limit else []
    return f"run /verify: covers {commits_word(len(gap))} ({', '.join(parts + more)})"


def commits_word(n: int) -> str:
    return f"{n} commit" + ("" if n == 1 else "s")


def hold_quote(meta: dict[str, Any]) -> str | None:
    """The owner's words a prompt is held with (``hold: {owner, by, at}``, or a hand-written string), else None."""
    h = meta.get("hold")
    if not h:
        return None
    return str(h.get("owner") or "") if isinstance(h, dict) else str(h)


def holds(view: Any, plan: dict[str, Any]) -> list[dict[str, Any]]:
    """One WAIT per held prompt the plan would ship (on main, its units waiting): CC10, the owner held A04b's
    restart and only the conversation knew."""
    by_rel = {p.rel: p for p in view.prompts}
    out = []
    for e in plan.get("prompts") or []:
        p = by_rel.get(e["rel"])
        quote = hold_quote(p.meta) if p is not None and e.get("waits") else None
        if quote is not None:
            label = f"{e['module']}/{e['id'] or e['name']}"
            out.append(_check(f'{label} held by the owner ("{quote}")', False))
    return out


def reviews(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """CC59: one WAIT per prompt the plan would ship whose newest review ask is not approved (owner 11-27: sign-off
    comes before shipping). Not a hold: the coordinator page answers it, ``hold``/``unhold`` never see it."""
    import prompt_asks as pa

    refs = [f"{e['module']}/{e['id'] or e['name']}" for e in plan.get("prompts") or [] if e.get("waits")]
    out = []
    for ref, ask in pa.review_pending(refs).items():
        if ask.get("answer_kind") == "change":
            out.append(_check(f"{ref} review: changes asked", False, str(ask.get("answer") or "")[:80]))
        else:
            out.append(_check(f"{ref} review pending (asked {str(ask.get('at') or '')[11:16]})", False))
    return out


def ready(view: Any, umap: dict[str, Any], plan: dict[str, Any], prod: list[str] | None,
          run: Any = subprocess.run, meminfo: str | None = None, also: list[str] | None = None) -> list[dict[str, Any]]:
    """[{name, ok, detail}]: the guards, then the ready checks the map turns on. ``also``: sessions whose landings
    don't count (the request being answered)."""
    opt = options(umap)
    repo = str(view.spec["repo"])
    out = guards(umap, plan, run) + holds(view, plan) + reviews(plan)
    if opt.get("min_available_mb"):
        out.append(memory(int(opt["min_available_mb"]), meminfo))
    out.append(locks([str(f) for f in opt.get("locks") or []], run))
    if opt.get("queue_locks"):
        out.append(queue_check([str(f) for f in opt["queue_locks"]], run))
    if opt.get("merge_state"):
        out.append(merge_state(repo, run))
    if opt.get("dirty_units"):
        out.append(dirty_units(repo, umap, run))
    if opt.get("migration_chain"):
        out.append(migration_chain(plan, prod, repo, umap))
    if opt.get("main_line"):
        out.append(main_line(repo, str(view.spec.get("root") or ""), view.now,
                             str(view.spec.get("main_branch") or "main"), float(view.spec.get("main_line_days") or 3)))
    if opt.get("verify"):
        out += [c for c in [verify()] if c]
    if opt.get("landing_window_min"):
        out.append(landing(view.sessions, repo, view.now, float(opt["landing_window_min"]), own_session(), also, umap))
    return out


def cheap(umap: dict[str, Any], repo: str, run: Any = subprocess.run, meminfo: str | None = None) -> list[dict[str, Any]]:
    """The /cc line's checks: the freeze file, locks, merge state, memory (no psql, no systemctl, no git status)."""
    opt = options(umap)
    freeze = str((umap.get("deploy") or {}).get("freeze_file") or FREEZE_FILE)
    out = []
    if os.path.exists(freeze):
        try:
            why = Path(freeze).read_text(errors="replace").strip().splitlines()[0][:60]
        except (OSError, IndexError):
            why = ""
        out.append(_check("deploy freeze", False, why or freeze))
    else:
        out.append(_check("deploy freeze", True))
    out.append(locks([str(f) for f in opt.get("locks") or []], run))
    if opt.get("queue_locks"):
        out.append(queue_check([str(f) for f in opt["queue_locks"]], run))
    if opt.get("merge_state"):
        out.append(merge_state(repo, run))
    if opt.get("min_available_mb"):
        out.append(memory(int(opt["min_available_mb"]), meminfo))
    return out
