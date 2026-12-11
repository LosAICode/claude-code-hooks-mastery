#!/usr/bin/env python3
"""TW1/CC57: ``command_center.py doctor`` (``/cc doctor``): what is wrong with this install, and how to fix it.

One line per check, PASS, WARN, FAIL or OFF (an optional feature that is not set up). Every WARN and FAIL is followed
by a ``fix:`` line with the command or edit that fixes it. Exit 0 with no FAIL, 1 with any.

Read-only: it never writes a file or a setting (not even the tracker log). Each check takes its paths and config as
arguments, so the tests run it without a real HOME. The Command Center checks run ``command_center.py`` itself
(read-only subcommands) and read its exit codes. ``--online`` adds the GitHub check (``issues``) and fetches
``origin/main`` before the version check (TW2; the only write, into the clone's ``.git``).

CC57 (owner 11-27: features land in the command center first, then Control Tower): ported from Control Tower
v0.4.0 and adapted to a clone with no ``VERSION`` (the command center itself, not a Control Tower install): the
install-only checks (version, ``.ct-new``, the project CLAUDE.md ``<...>`` holes) are OFF there; key files may live
under HOME (``~/.claude/commands/verify.md``, ``~/.claude/skills/...``); the project folder grant is read from the
user, project and local settings; ``work_queue.counts`` holds the stalled counts; next.json and the nightly match
hand-installed cron lines; the test runner probe never runs pytest inside the project tree (its conftest could boot
the app there).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

CLONE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CLONE / ".claude" / "hooks" / "utils"))
sys.path.insert(1, str(CLONE / "scripts"))
import host_role  # noqa: E402  (CC110)

RECOMMENDED_USER_KEYS = ("autoCompactWindow", "cleanupPeriodDays")
PLACEHOLDER = re.compile(r"/path/to\b|<[^<>\s][^<>]*>")
FILL_IN = re.compile(r"<[A-Za-z][^<>\n]*>")
HOOK_FILE = re.compile(r"\$\{?CLAUDE_PROJECT_DIR\}?/([^\s\"']+)")
ERROR_DAYS = 7
CONDUCTOR_NEWEST = 5  # CC94: how many conductor sessions' transcripts are read, newest first
HOOK_GRACE_S = 120  # CC94: a session this young may not have run its first hook yet
AUDIT_TIMEOUT_S = 300  # CC57: `audit` takes ~115 s on the command center's box (1000+ prompts)
VAULT_KEY = Path("/etc/neurogenserver/vault.key")  # CC110: production's; never on a laptop
SYNC_STALE_MIN = 30  # CC112: a laptop's last good sync older than this WARNs
NEXT_STALE_S = 30 * 60  # the status line says `next: stale` past this (status_line_v6.NEXT_STALE_S)


@dataclass
class Check:
    section: str
    name: str
    status: str  # PASS | WARN | FAIL | OFF
    text: str
    fix: str = ""


def _run(cmd: list[str], cwd: Path | str | None = None, timeout: int = 60) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:  # CC57: a slow check is not a broken one (124, as timeout(1) says)
        return 124, "", f"did not finish in {timeout} s"
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", f"{type(e).__name__}: {e}"
    return r.returncode, r.stdout, r.stderr


def _last_line(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1][:200] if lines else ""


def read_json(path: Path) -> tuple[Any, str]:
    """(the parsed value, "") or (None, why): "missing", or the JSON error with its line and column."""
    try:
        return json.loads(path.read_text()), ""
    except FileNotFoundError:
        return None, "missing"
    except json.JSONDecodeError as e:
        return None, f"not valid JSON (line {e.lineno}, column {e.colno}: {e.msg})"
    except OSError as e:
        return None, f"unreadable ({type(e).__name__})"


def _install_cmd(clone: Path, project: str | None) -> str:
    return f"cd {clone} && ./install.sh {project or '/path/to/your/project'}"


def ct_install(clone: Path) -> bool:
    """CC57: a Control Tower install ships ``VERSION``; the command center clone it came from does not."""
    return (clone / "VERSION").is_file()


# 1. tools --------------------------------------------------------------------------------------------------------


def check_tools(which=shutil.which, version: tuple[int, ...] = tuple(sys.version_info[:3]), run=_run) -> list[Check]:
    s = "Tools"
    out = []
    required = {
        "claude": "curl -fsSL https://claude.ai/install.sh | bash   (or: npm install -g @anthropic-ai/claude-code)",
        "uv": "curl -LsSf https://astral.sh/uv/install.sh | sh",
        "git": "install git with your system's package manager (apt install git, brew install git, ...)",
    }
    for tool, fix in required.items():
        path = which(tool)
        out.append(Check(s, tool, "PASS", path) if path else Check(s, tool, "FAIL", "not found on PATH", fix))
    v = ".".join(str(x) for x in version)
    out.append(Check(s, "python", "PASS", v) if tuple(version[:2]) >= (3, 10) else
               Check(s, "python", "FAIL", f"{v}: 3.10 or newer is required",
                     "install Python 3.10+ (https://www.python.org/downloads/) and make it `python3`"))
    gh = which("gh")
    if not gh:
        out.append(Check(s, "gh", "WARN", "not found (optional: one GitHub issue per prompt)",
                         "install the GitHub CLI: https://cli.github.com, then `gh auth login`"))
    else:
        out.append(Check(s, "gh", "PASS", gh))
        rc, _o, err = run(["gh", "auth", "status"], timeout=20)
        out.append(Check(s, "gh auth", "PASS", "logged in") if rc == 0 else
                   Check(s, "gh auth", "WARN", "not logged in" + (f" ({_last_line(err)})" if err.strip() else ""),
                         "gh auth login"))
    cc = which("ccusage")
    out.append(Check(s, "ccusage", "PASS", cc) if cc else
               Check(s, "ccusage", "WARN", "not found (optional: daily token use and cost)", "npm install -g ccusage"))
    return out


# 2. install ------------------------------------------------------------------------------------------------------


def claude_md_import(clone: Path) -> tuple[Path | None, str]:
    """The project CLAUDE.md this clone's CLAUDE.md imports (``@<path>/CLAUDE.md``), or (None, why)."""
    try:
        text = (clone / "CLAUDE.md").read_text()
    except OSError:
        return None, "missing"
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("@") and line.endswith("CLAUDE.md"):
            return Path(os.path.expanduser(line[1:])), ""
    return None, "imports no project CLAUDE.md (no `@<path>/CLAUDE.md` line)"


def placeholders(value: Any, key: str = "") -> list[str]:
    """Dotted keys whose string value still has ``/path/to`` or ``<...>``; ``_comment`` keys are skipped."""
    if isinstance(value, dict):
        return [hit for k, v in value.items() if not str(k).startswith("_")
                for hit in placeholders(v, f"{key}.{k}" if key else str(k))]
    if isinstance(value, list):
        return [hit for i, v in enumerate(value) for hit in placeholders(v, f"{key}[{i}]")]
    return [key] if isinstance(value, str) and PLACEHOLDER.search(value) else []


def check_install(clone: Path, cfg: dict[str, Any] | None, cfg_why: str, cfg_path: Path) -> list[Check]:
    s = "Install"
    out = []
    prompts = (cfg or {}).get("prompts") if isinstance((cfg or {}).get("prompts"), dict) else {}
    project = str(prompts.get("repo") or "") or None
    install = _install_cmd(clone, project)
    ct = ct_install(clone)  # CC57: the command center has no install.sh; its fixes are the hand edits
    docs = f"{clone / 'docs' / 'command-center.md'} › Config"

    target, why = claude_md_import(clone)
    if target is None:
        out.append(Check(s, "CLAUDE.md import", "FAIL", f"{clone / 'CLAUDE.md'}: {why}",
                         f"{install}   (writes CLAUDE.md here: `@<project>/CLAUDE.md`)" if ct else
                         f"add the line `@{project or '<project>'}/CLAUDE.md` to {clone / 'CLAUDE.md'}"))
    elif not target.is_file():
        out.append(Check(s, "CLAUDE.md import", "FAIL", f"{clone / 'CLAUDE.md'} imports {target}, which does not exist",
                         f"{install}   (copies templates/project/CLAUDE.md there), then fill it in" if ct else
                         f"restore {target} (git -C {target.parent} checkout -- CLAUDE.md), or fix the `@` line "
                         f"in {clone / 'CLAUDE.md'}"))
    else:
        out.append(Check(s, "CLAUDE.md import", "PASS", f"imports {target}"))

    if cfg is None:
        out.append(Check(s, "config", "FAIL", f"{cfg_path}: {cfg_why}",
                         (install if ct else f"write {cfg_path} ({docs})") if cfg_why == "missing" else
                         f"fix {cfg_path} (python3 -m json.tool {cfg_path})"))
    elif not prompts:
        out.append(Check(s, "config", "FAIL", f"{cfg_path} has no 'prompts' block",
                         f"copy the 'prompts' block from {clone}/.claude/hooks/utils/session_tracker.config.example.json"))
    else:
        out.append(Check(s, "config", "PASS", str(cfg_path)))
        repo = Path(os.path.expanduser(str(prompts.get("repo") or "")))
        root = repo / str(prompts.get("root") or "")
        rc, _o, _e = _run(["git", "-C", str(repo), "rev-parse", "--git-dir"], timeout=20) if repo.is_dir() else (1, "", "")
        if rc != 0:
            out.append(Check(s, "prompts folder", "FAIL", f"prompts.repo {repo} is not a git repository",
                             f"set prompts.repo in {cfg_path} to your project, or `git init {repo}`"))
        elif not prompts.get("root") or not (root / "README.md").is_file():
            out.append(Check(s, "prompts folder", "FAIL", f"{root / 'README.md'} does not exist",
                             f"{install}   (copies templates/project/Documentation/Prompts), or set prompts.root" if ct
                             else f"set prompts.root in {cfg_path} to the folder holding README.md ({docs})"))
        else:
            out.append(Check(s, "prompts folder", "PASS", str(root)))
        left = placeholders(cfg)
        out.append(Check(s, "config placeholders", "PASS", "none left") if not left else
                   Check(s, "config placeholders", "FAIL", f"{len(left)} value(s) still /path/to or <...>",
                         f"edit {cfg_path}: set " + ", ".join(left[:6]) + (" ..." if len(left) > 6 else "")))
    if target is not None and target.is_file() and not ct_install(clone):
        out.append(Check(s, "project CLAUDE.md filled in", "OFF",
                         "not a Control Tower install (no VERSION): the project CLAUDE.md is not a template"))
    elif target is not None and target.is_file():
        holes = FILL_IN.findall(target.read_text(errors="replace"))
        out.append(Check(s, "project CLAUDE.md filled in", "PASS", "no <...> left") if not holes else
                   Check(s, "project CLAUDE.md filled in", "WARN", f"{len(holes)} <...> to fill in, e.g. {holes[0]}",
                         f"edit {target}: replace every <...> with your project's facts"))
    return out


# 3. settings -----------------------------------------------------------------------------------------------------


def hook_files(settings: dict[str, Any]) -> list[str]:
    """Every ``$CLAUDE_PROJECT_DIR/<file>`` a hook command in this settings dict runs."""
    files = []
    for groups in (settings.get("hooks") or {}).values():
        for group in groups if isinstance(groups, list) else []:
            for hook in (group.get("hooks") or []) if isinstance(group, dict) else []:
                cmd = hook.get("command") if isinstance(hook, dict) else None
                if isinstance(cmd, str):
                    files += [f for f in HOOK_FILE.findall(cmd) if f not in files]
    return files


def check_settings(clone: Path, home: Path, project: str | None) -> list[Check]:
    s = "Settings"
    out = []
    install = _install_cmd(clone, project)
    user_path = home / ".claude" / "settings.json"
    user, why = read_json(user_path)
    if user is None and why != "missing":
        out.append(Check(s, "user settings", "FAIL", f"{user_path}: {why}", f"fix {user_path} (python3 -m json.tool {user_path})"))
    else:
        lacking = [k for k in RECOMMENDED_USER_KEYS if not isinstance(user, dict) or k not in user]
        out.append(Check(s, "user settings", "PASS", f"{user_path} has " + ", ".join(RECOMMENDED_USER_KEYS)) if not lacking
                   else Check(s, "user settings", "WARN", f"{user_path} lacks " + ", ".join(lacking),
                              f"{install}   (merges settings.recommended.json, keeps your keys)" if ct_install(clone)
                              else "add " + ", ".join(lacking) + f" to {user_path} (see /config)"))

    local_path = clone / ".claude" / "settings.local.json"
    local, why = read_json(local_path)
    if project:
        want = os.path.realpath(os.path.expanduser(project))
        granted = None
        # CC57: Claude Code merges additionalDirectories from the user, project and local settings
        for path, data in ((local_path, local), (clone / ".claude" / "settings.json", None), (user_path, user)):
            if data is None and path != local_path:
                data, _w = read_json(path)
            perms = data.get("permissions") if isinstance(data, dict) else None
            dirs = (perms.get("additionalDirectories") or []) if isinstance(perms, dict) else []
            if want in {os.path.realpath(os.path.expanduser(str(d))) for d in dirs}:
                granted = path
                break
        if granted:
            out.append(Check(s, "project folder grant", "PASS", f"{granted} grants {want}"))
        else:
            out.append(Check(s, "project folder grant", "FAIL" if ct_install(clone) else "WARN",
                             f"{local_path}: " + (why if local is None else f"does not grant {want}") +
                             " (nor the project or user settings: sessions here need a permission prompt or auto "
                             "mode to edit the project)",
                             f'add "{want}" to permissions.additionalDirectories in {local_path}'
                             + (f", or {install}" if ct_install(clone) else "")))

    settings_path = clone / ".claude" / "settings.json"
    settings, why = read_json(settings_path)
    if not isinstance(settings, dict):
        out.append(Check(s, "hook files", "FAIL", f"{settings_path}: {why or 'not a JSON object'}",
                         f"git -C {clone} checkout -- .claude/settings.json"))
    else:
        files = hook_files(settings)
        gone = [f for f in files if not (clone / f).is_file()]
        out.append(Check(s, "hook files", "PASS", f"{len(files)} hook files exist") if not gone else
                   Check(s, "hook files", "FAIL", f"{len(gone)} hook command(s) point at a missing file: " + ", ".join(gone),
                         f"restore {' '.join(gone)} (git -C {clone} checkout -- {' '.join(gone)}), or fix the "
                         f"hook's command in {settings_path}"))
    return out


# 4. hooks firing -------------------------------------------------------------------------------------------------


def session_records(tracker: Path) -> list[dict[str, Any]]:
    out = []
    for p in sorted(tracker.glob("*.json")) if tracker.is_dir() else []:
        data, _why = read_json(p)
        if isinstance(data, dict) and data.get("session_id"):
            out.append(data)
    return out


def recent_errors(log: Path, now: float, days: int = ERROR_DAYS) -> list[str]:
    import session_tracker as st

    lines = []
    for path in (log.with_name(log.name + ".1"), log):
        try:
            lines += path.read_text(errors="replace").splitlines()
        except OSError:
            continue
    cut = now - days * 86400
    out = []
    for line in lines:
        ts = st.parse_iso(line.split(" ", 1)[0]) if line.strip() else None
        if ts is not None and ts >= cut:
            out.append(line)
    return out


def check_hooks(clone: Path, tracker: Path, now: float) -> list[Check]:
    s = "Hooks"
    out = []
    recs = session_records(tracker)
    if recs:
        newest = max(str(r.get("last_seen") or r.get("started") or "") for r in recs)
        out.append(Check(s, "hooks: session record", "PASS", f"{len(recs)} in {tracker}" + (f", newest {newest}" if newest else "")))
    else:
        out.append(Check(s, "hooks: session record", "WARN", f"no session record in {tracker} yet",
                         f"start `claude` from {clone} (the hooks run only in sessions started there), then rerun doctor"))
    errs = recent_errors(tracker / "tracker.log", now)
    out.append(Check(s, "hooks: errors", "PASS", f"none in the last {ERROR_DAYS} days") if not errs else
               Check(s, "hooks: errors", "WARN", f"{len(errs)} in the last {ERROR_DAYS} days; newest: {errs[-1][:200]}",
                     f"tail -n 20 {tracker / 'tracker.log'}   (each line names the hook step and the error)"))
    return out


def _claude_bin(conduct: dict[str, Any], which=shutil.which) -> tuple[str, str]:
    """(the ``claude`` the conductor starts, the configured value): ``claude_bin``, ``CC_CLAUDE_BIN``, else PATH."""
    raw = str(conduct.get("claude_bin") or os.environ.get("CC_CLAUDE_BIN") or "").strip()
    return (os.path.expanduser(raw) if raw else which("claude") or ""), raw


def hooks_127(projects: Path, sid: str, since: float) -> tuple[bool, int, str]:
    """(has a transcript, hook runs that exited 127 since ``since``, the missing program). A resumed copy repeats the
    old session's rows, so older ones do not count. EnterWorktree moves a transcript to another project folder, so
    every match is read."""
    import prompt_conduct as pcd

    paths = sorted(projects.glob(f"*/{sid}.jsonl"))
    rows = set()
    for path in paths:
        try:
            with path.open(errors="replace") as fh:
                rows.update(ln for ln in fh if '"hook_non_blocking_error"' in ln)
        except OSError:
            continue
    n, program = 0, ""
    for line in rows:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        hook = row.get("attachment") if isinstance(row, dict) else None
        if not isinstance(hook, dict) or hook.get("type") != "hook_non_blocking_error" or hook.get("exitCode") != 127:
            continue
        if pcd._epoch(str(row.get("timestamp")).replace("Z", "+00:00")) >= since:
            n += 1
            m = pcd._MISSING.search(str(hook.get("stderr") or ""))
            program = m[1] if m else program
    return bool(paths), n, program


def check_conductor_hooks(conduct: dict[str, Any], home: Path, tracker: Path, now: float, run=_run,
                          which=shutil.which) -> list[Check]:
    """CC94: the conductor sessions' hooks run. The newest sessions' transcripts hold no hook exit 127, and every one
    with a live process has a tracker file (no file = no claim, no PreToolUse gate)."""
    s, name = "Hooks", "hooks: conductor transcripts"
    state, _why = read_json(tracker / "conductor.json")
    entries = state.get("sessions") if isinstance(state, dict) else None
    held = {str(e["sid"]): (f"{ref} {str(e['sid'])[:8]}", float(e.get("stage_at") or 0))
            for ref, e in (entries if isinstance(entries, dict) else {}).items() if isinstance(e, dict) and e.get("sid")}
    if not held:
        return [Check(s, name, "OFF", "the conductor holds no session")]
    fix = ("Retry the session on the Approval Desk (a resume gets conductor-settings.json's PATH); one started another "
           "way needs a daemon with that PATH (docs/command-center.md, \"The daemon's own PATH\": a crontab line for the "
           "owner); never stop the daemon from a session")
    bad, clean = [], []
    for sid, (label, since) in sorted(held.items(), key=lambda kv: -kv[1][1]):
        if len(bad) + len(clean) == CONDUCTOR_NEWEST:
            break
        found, n, program = hooks_127(home / ".claude" / "projects", sid, since)
        if n:
            bad.append(f"{label}: {n} hook run(s) exited 127, " +
                       (f"`{program}` was not found" if program else "the missing program is not named"))
        elif found:
            clean.append(label)
    seen = "clean: " + (", ".join(clean) or "none")
    out = [Check(s, name, "FAIL", "; ".join(bad) + f"; {seen}", fix) if bad else
           Check(s, name, "PASS", f"no hook exit 127; {seen}") if clean else
           Check(s, name, "WARN", f"no transcript found for {len(held)} conductor session(s)",
                 f"look for <session id>.jsonl under {home / '.claude' / 'projects'}")]
    name = "hooks: conductor tracker files"
    claude, _raw = _claude_bin(conduct, which)
    rc, o, e = run([claude or "claude", "agents", "--json", "--all"])
    try:
        agents = json.loads(o) if rc == 0 else None
    except ValueError:
        agents = None
    if not isinstance(agents, list):
        return [*out, Check(s, name, "WARN", f"`claude agents --json --all` exited {rc}: {_last_line(e or o)}",
                            f"run it by hand: {claude or 'claude'} agents --json --all")]
    live = [str(a["sessionId"]) for a in agents if isinstance(a, dict) and a.get("pid") and a.get("sessionId") in held
            and now - (a.get("startedAt") or 0) / 1000 > HOOK_GRACE_S]
    gone = [held[sid][0] for sid in live if not (tracker / f"{sid}.json").is_file()]
    return [*out, Check(s, name, "FAIL", f"{len(gone)} of {len(live)} live session(s) without one: " + ", ".join(gone),
                        fix) if gone else
            Check(s, name, "PASS", f"{len(live)} live session(s), each has one")]


# 5. command center -----------------------------------------------------------------------------------------------


def _count(value: Any) -> int:
    if isinstance(value, (list, tuple, dict)):
        return len(value)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def queue_counts(queue: dict[str, Any]) -> tuple[int, int]:
    """(stalled, stale claims) from ``--json``'s ``work_queue``: the command center keeps the ints in ``counts``
    (``stalled`` beside it is the list of rows); an older shape had the ints at the top (CC57)."""
    counts = queue.get("counts") if isinstance(queue.get("counts"), dict) else queue
    return _count(counts.get("stalled")), _count(counts.get("stale_claims"))


def check_command_center(clone: Path, online: bool, run=_run) -> list[Check]:
    s = "Command Center"
    cc = [sys.executable, str(clone / "scripts" / "command_center.py")]
    cc_txt = f"python3 {clone / 'scripts' / 'command_center.py'}"
    out = []
    misfiled = 0
    for folder in ("pending", "completed"):
        rc, o, e = run([*cc, "prompts", folder], cwd=clone, timeout=120)
        if rc not in (0, 1):
            out.append(Check(s, "misfiled prompts", "FAIL", f"`prompts {folder}` exited {rc}: {_last_line(e or o)}",
                             f"{cc_txt} prompts {folder}   (shows the whole error)"))
            return out
        misfiled += sum("⚠" in line for line in o.splitlines()) or (1 if rc == 1 else 0)
    out.append(Check(s, "misfiled prompts", "PASS", "every prompt in its status folder") if not misfiled else
               Check(s, "misfiled prompts", "WARN", f"{misfiled} prompt(s) in the wrong Pending/Completed folder",
                     f"{cc_txt} sort   (moves each to the folder its status belongs in)"))

    rc, o, e = run([*cc, "--json"], cwd=clone, timeout=120)
    try:
        queue = json.loads(o).get("work_queue") or {} if rc == 0 else None
    except ValueError:
        queue = None
    if queue is None:
        out.append(Check(s, "stalled prompts", "FAIL", f"`--json` exited {rc}: {_last_line(e or o)}",
                         f"{cc_txt}   (shows the whole error)"))
    else:
        stalled, stale = queue_counts(queue)
        n = stalled + stale
        out.append(Check(s, "stalled prompts", "PASS", "none") if not n else
                   Check(s, "stalled prompts", "WARN", f"{stalled} stalled, {stale} stale claim(s)",
                         f"{cc_txt} work   (each stalled row with what to do next); stale claims: {cc_txt} tidy"))

    rc, o, e = run([*cc, "audit"], cwd=clone, timeout=AUDIT_TIMEOUT_S)
    found = [line for line in o.splitlines() if line.strip()]
    if rc == 124:  # CC57: audit reads every prompt's git history (about 2 min on the command center's box)
        out.append(Check(s, "audit", "WARN", f"did not finish in {AUDIT_TIMEOUT_S} s",
                         f"{cc_txt} audit   (run it alone; it lists each finding)"))
    elif rc == 0:
        out.append(Check(s, "audit", "PASS", "nothing to report"))
    elif rc == 1:
        out.append(Check(s, "audit", "WARN", f"{len(found)} finding(s); first: {found[0][:160] if found else ''}",
                         f"{cc_txt} audit   (lists each; fix the prompt's frontmatter it names)"))
    else:
        out.append(Check(s, "audit", "FAIL", f"exited {rc}: {_last_line(e or o)}", f"{cc_txt} audit"))

    if online:
        rc, o, e = run([*cc, "issues"], cwd=clone, timeout=180)
        out.append(Check(s, "issues", "PASS", "prompts and GitHub issues agree") if rc == 0 else
                   Check(s, "issues", "WARN", f"exited {rc}: {_last_line(e or o)}",
                         f"{cc_txt} issues   (then `issues --fix` writes the keys it can match; gh must be logged in)"))
    else:
        out.append(Check(s, "issues", "OFF", "GitHub check skipped (pass --online)"))
    return out


LAPTOP_STALE_DAYS = 7  # CC108: a laptop hold with no new commit on origin this long is likely forgotten


def check_laptop_holds(cfg: dict[str, Any], now: float, run=_run) -> list[Check]:
    """CC108: each laptop hold (``claim <ref> --laptop``) whose branch got no commit on origin in 7 days, or was never
    pushed 7 days after the claim. A hold never expires by itself: this is the reminder. Fetches each branch into
    ``refs/remotes/origin/`` (the one write, into a repo's ``.git``), bounded, never asking for a password."""
    import prompt_center as pc

    s = "Command Center"
    cc_txt = f"python3 {CLONE / 'scripts' / 'command_center.py'}"
    try:
        holds = [(p, b) for p in pc.scan(cfg) if (b := pc.laptop_hold(p.meta))]
    except Exception as e:  # noqa: BLE001  (a broken prompts tree is the Command Center checks' finding)
        return [Check(s, "laptop holds", "WARN", f"prompts not readable: {type(e).__name__}: {e}",
                      f"{cc_txt}   (shows the whole error)")]
    if not holds:
        return [Check(s, "laptop holds", "PASS", "none")]
    spec = cfg.get("prompts") or {}
    repos = [str(spec.get("repo") or "")] + [str(r["path"]) for r in spec.get("repos") or [] if r.get("path")]
    repos = [os.path.expanduser(r) for r in dict.fromkeys(repos) if r]
    out = []
    for p, branch in holds:
        ref = f"{p.module}/{p.id or p.name}"
        newest = None
        for repo in repos:
            git = ["env", "GIT_TERMINAL_PROMPT=0", "git", "-C", repo]
            rc, _, _ = run([*git, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}"],
                           timeout=30)
            if rc != 0:
                continue
            rc, o, _ = run([*git, "log", "-1", "--format=%ct", f"refs/remotes/origin/{branch}"], timeout=10)
            if rc == 0 and o.strip().isdigit():
                newest = max(newest or 0, int(o.strip()))
        fix = f"{cc_txt} claim {ref} --release   (or push {branch} from the laptop, or adopt-branch {ref})"
        if newest is not None:
            days = (now - newest) / 86400
            out.append(Check(s, f"laptop hold {ref}", "PASS", f"{branch}: last commit {days:.0f} day(s) ago")
                       if days <= LAPTOP_STALE_DAYS else
                       Check(s, f"laptop hold {ref}", "WARN",
                             f"{ref} held for laptop work on {branch}: no commit on origin in {days:.0f} days", fix))
            continue
        since = pc._parse_iso(p.meta.get("updated"))
        days = (now - since) / 86400 if since is not None else None
        out.append(Check(s, f"laptop hold {ref}", "PASS", f"{branch}: not pushed yet, held {days:.0f} day(s)")
                   if days is not None and days <= LAPTOP_STALE_DAYS else
                   Check(s, f"laptop hold {ref}", "WARN", f"{ref} held for laptop work on {branch}: never pushed, held "
                         + (f"{days:.0f} days" if days is not None else "since an unknown time"), fix))
    return out


def check_next(clone: Path, tracker: Path, now: float, run=_run) -> list[Check]:
    """CC56: with this clone's ``next-cache`` cron line installed, ``next.json`` (the status line's ``next:``) must be
    under 30 minutes old (the cron writes it every 10)."""
    s = "Command Center"
    line = f"{clone / 'scripts' / 'command_center.py'} next-cache"
    rc, o, _ = run(["crontab", "-l"], timeout=30)
    if rc != 0 or line not in (o or ""):
        fix = (f"python3 {clone / 'scripts' / 'install_schedule.py'} --apply" if ct_install(clone) else
               f"crontab -e, add: */10 * * * * nice -n 10 /usr/bin/python3 {line} >/dev/null 2>&1   (CC56)")
        return [Check(s, "next.json", "OFF", "the 10-minute next-cache cron is not installed (no live next: segment)",
                      fix)]
    path = tracker / "next.json"
    log = tracker / "logs" / "next-cache.log"
    fix = (f"python3 {clone / 'scripts' / 'command_center.py'} next-cache   "
           + (f"(the cron's errors: {log})" if log.is_file() else "(run by hand: it prints the error)"))
    try:
        age = now - path.stat().st_mtime
    except OSError:
        return [Check(s, "next.json", "WARN", f"cron installed, but {path} is missing", fix)]
    if age > NEXT_STALE_S:
        return [Check(s, "next.json", "WARN", f"cron installed, but {path} is {int(age // 60)} min old (stale)", fix)]
    return [Check(s, "next.json", "PASS", f"updated {int(age // 60)} min ago by the 10-minute cron")]


# 5b. the coordinator (CC62, from Control Tower TW5: cc ask / cc conduct / the approval page) ---------------------


def _trusted(folder: Path, home: Path) -> bool:
    """``claude --bg`` needs a trusted working folder (CC58): that exact folder accepted in ``~/.claude.json``. A
    trusted parent does not count (TW5, live 11-28: ``/opt`` trusted, ``/opt/<clone>`` refused "Workspace not
    trusted")."""
    data, _ = read_json(home / ".claude.json")
    projects = data.get("projects") if isinstance(data, dict) and isinstance(data.get("projects"), dict) else {}
    entry = projects.get(str(folder))
    return isinstance(entry, dict) and bool(entry.get("hasTrustDialogAccepted"))


def check_coordinator(prompts: dict[str, Any], clone: Path, home: Path, run=_run,
                      which=shutil.which) -> list[Check]:
    """CC62: the conductor tick's cron line, ``claude``, its settings file; the page sync's url and folder."""
    s = "Coordinator"
    conduct = prompts.get("conduct") if isinstance(prompts.get("conduct"), dict) else {}
    sync = conduct.get("sync") if isinstance(conduct.get("sync"), dict) else {}
    cc = clone / "scripts" / "command_center.py"
    out = []
    rc, o, _ = run(["crontab", "-l"], timeout=30)
    # the command center's line runs `cd <clone> && … flock … scripts/command_center.py conduct` (CC61)
    cron = rc == 0 and any("command_center.py conduct" in ln and str(clone) in ln and not ln.lstrip().startswith("#")
                           for ln in (o or "").splitlines())
    on = "on" if conduct.get("enabled") else "off (cc conduct on)"
    out.append(Check(s, "conduct cron", "PASS", f"the 2-minute tick is scheduled; conduct is {on}") if cron else
               Check(s, "conduct cron", "OFF", "the 2-minute tick is not scheduled. To turn it on: add the conduct "
                     "line from docs/command-center.md (\"The conductor\") to the crontab, then python3 "
                     f"{cc} conduct on"))
    claude, raw = _claude_bin(conduct, which)
    if claude and os.access(claude, os.X_OK):
        out.append(Check(s, "claude_bin", "PASS", claude))
    else:
        out.append(Check(s, "claude_bin", "FAIL" if cron else "WARN",
                         f"{raw or 'claude'} is not an executable the tick can start",
                         "set prompts.conduct.claude_bin to the output of `command -v claude`"))
    st = Path(os.path.expanduser(str(conduct.get("settings") or clone / ".claude" / "conductor-settings.json")))
    got, why = read_json(st)
    ok = isinstance(got, dict) and isinstance((got.get("permissions") or {}).get("deny"), list)
    out.append(Check(s, "conductor settings", "PASS", str(st)) if ok else
               Check(s, "conductor settings", "FAIL" if cron else "WARN", f"{st}: {why or 'no permissions.deny list'}",
                     f"restore it: git -C {clone} checkout -- .claude/conductor-settings.json"))
    out += check_desk(s, conduct)
    out += check_fast_lane(s, conduct, clone, run)
    url = str(sync.get("page_url") or "").strip()
    if not sync.get("enabled") and sync.get("off_since"):  # CC76: the desk replaced the Artifact
        out.append(Check(s, "approval page", "PASS", f"the Artifact sync is off on purpose since {sync['off_since']} "
                         "(the desk is /master-admin/cc); to turn it back on: set prompts.conduct.sync.enabled true "
                         "and remove off_since"))
        return out + (_trust_check(s, conduct, clone, home) if cron else [])
    if not url:
        out.append(Check(s, "approval page", "WARN" if sync.get("enabled") else "OFF",
                         "no prompts.conduct.sync.page_url: publish docs/pages/cc-approvals.html as your own private "
                         "Artifact (docs/command-center.md, \"The approval page and its sync\"), then set page_url "
                         "and sync.enabled",
                         "publish the page, then set prompts.conduct.sync.page_url"))
        return out + (_trust_check(s, conduct, clone, home) if cron else [])
    if not url.startswith("https://claude.ai/"):
        out.append(Check(s, "approval page", "WARN", f"{url} is not a claude.ai artifact link",
                         "set prompts.conduct.sync.page_url to the page's https://claude.ai/... link"))
    else:
        out.append(Check(s, "approval page", "PASS", url + ("" if sync.get("enabled") else
                                                            " (sync is off: set prompts.conduct.sync.enabled)")))
    if str(CLONE / "scripts") not in sys.path:
        sys.path.insert(0, str(CLONE / "scripts"))
    import prompt_sync  # the sync's own default folder

    folder = Path(prompt_sync.config(conduct)["dir"]).absolute()
    dot = (home / ".claude").absolute()
    near = next((d for d in (folder, *folder.parents) if d.exists()), Path("/"))
    if folder == dot or dot in folder.parents:
        out.append(Check(s, "sync folder", "FAIL", f"{folder} is inside ~/.claude: Claude Code refuses writes there",
                         "set prompts.conduct.sync.dir outside ~/.claude (e.g. /var/lib/neurogen-ops/cc-sync)"))
    elif not (near.is_dir() and os.access(near, os.W_OK | os.X_OK)):
        out.append(Check(s, "sync folder", "FAIL", f"{folder} cannot be created or written ({near})",
                         "set prompts.conduct.sync.dir to a folder you can write"))
    else:
        out.append(Check(s, "sync folder", "PASS", str(folder)))
    return out + _trust_check(s, conduct, clone, home)


SYSTEMD_DIR = Path("/etc/systemd/system")
FAST_LANE = ("cc-desk-presses.path", "cc-desk-presses.service")  # CC140, in <clone>/deployment/systemd/


def fast_lane_install(clone: Path) -> str:
    """CC140: the owner's lines that install the desk's fast lane (a session never runs them)."""
    src = clone / "deployment" / "systemd"
    return " && ".join([*(f"cp {src / u} {SYSTEMD_DIR}/" for u in FAST_LANE), "systemctl daemon-reload",
                        f"systemctl enable --now {FAST_LANE[0]}"])


def check_fast_lane(s: str, conduct: dict[str, Any], clone: Path, run=_run) -> list[Check]:
    """CC140: the desk's fast lane (``conduct --presses-only`` on every inbox change): installed as in the repo and
    active, or how to install it. Nothing when the desk is off. Read-only."""
    if str(CLONE / "scripts") not in sys.path:
        sys.path.insert(0, str(CLONE / "scripts"))
    import prompt_desk

    if not prompt_desk.config(conduct)["enabled"]:
        return []
    name = "desk fast lane"
    install = fast_lane_install(clone)
    if not all((SYSTEMD_DIR / u).is_file() for u in FAST_LANE):
        return [Check(s, name, "OFF", "not installed: presses wait for the 2-minute tick", install)]
    differs = [u for u in FAST_LANE if not (clone / "deployment" / "systemd" / u).is_file()
               or (SYSTEMD_DIR / u).read_bytes() != (clone / "deployment" / "systemd" / u).read_bytes()]
    if differs:
        return [Check(s, name, "WARN", f"installed {', '.join(differs)} differs from the repo's copy", install)]
    rc, o, _ = run(["systemctl", "is-active", FAST_LANE[0]], timeout=30)
    state = (o or "").strip() or f"exit {rc}"
    if state != "active":
        return [Check(s, name, "WARN", f"installed but {FAST_LANE[0]} is {state}: presses wait for the tick",
                      f"systemctl enable --now {FAST_LANE[0]}")]
    return [Check(s, name, "PASS", f"{FAST_LANE[0]} is active: a press is applied within seconds "
                  "(log: /var/log/cc-conduct-presses.log)")]


def check_desk(s: str, conduct: dict[str, Any], now: float | None = None) -> list[Check]:
    """CC76: the /master-admin/cc desk's folder (``prompts.conduct.desk``): the board's age, presses left in the inbox,
    presses refused as ``.bad`` in the last day. Nothing when the desk is off."""
    if str(CLONE / "scripts") not in sys.path:
        sys.path.insert(0, str(CLONE / "scripts"))
    import prompt_desk

    cfg = prompt_desk.config(conduct)
    if not cfg["enabled"]:
        return []
    now = time.time() if now is None else now
    d = Path(cfg["dir"])
    tick = "check the conduct tick: tail /var/log/cc-conduct.log for its desk: line"
    board = d / "board.json"
    if not board.is_file():
        out = [Check(s, "desk board", "FAIL", f"no board.json in {d}: /master-admin/cc has nothing to show", tick)]
    else:
        age = now - board.stat().st_mtime
        out = [Check(s, "desk board", "PASS", f"board.json written {int(age)} s ago") if age <= 300 else
               Check(s, "desk board", "FAIL", f"board.json is {int(age // 60)} min old (over 5): the desk shows stale "
                     "cards", tick)]
    inbox = d / "inbox"
    if not inbox.is_dir():
        return out + [Check(s, "desk inbox", "WARN", f"no inbox folder in {d}: presses cannot land",
                            f"mkdir -m 700 {inbox}"), Check(s, "desk bad presses", "PASS", "no inbox")]
    files = []
    for p in inbox.iterdir():
        try:  # the tick renames presses while this reads
            files.append((p.name, now - p.stat().st_mtime))
        except OSError:
            continue
    left = sorted(n for n, a in files if n.endswith(".json") and a > 600)
    bad = sorted(n for n, a in files if n.endswith(".bad") and a <= 86400)
    out.append(Check(s, "desk inbox", "WARN", f"{len(left)} press(es) not applied after 10 min: {', '.join(left[:5])}",
                     "the board's results name why; " + tick) if left else
               Check(s, "desk inbox", "PASS", f"{inbox}: nothing waiting over 10 min"))
    out.append(Check(s, "desk bad presses", "WARN", f"{len(bad)} press(es) refused as malformed in the last 24 h: "
                     f"{', '.join(bad[:5])}", f"read the file in {inbox}; a page fault becomes a fix prompt") if bad else
               Check(s, "desk bad presses", "PASS", "no malformed press in the last 24 h"))
    return out


def _trust_check(s: str, conduct: dict[str, Any], clone: Path, home: Path) -> list[Check]:
    cwd = Path(os.path.expanduser(str(conduct.get("cwd") or clone))).absolute()
    return [Check(s, "trusted folder", "PASS", f"{cwd} is trusted") if _trusted(cwd, home) else
            Check(s, "trusted folder", "WARN", f"{cwd} is not trusted: claude --bg refuses to start there",
                  f"cd {cwd} && claude   (accept the trust prompt once, then /exit)")]


# 6. optional features --------------------------------------------------------------------------------------------


def check_optional(prompts: dict[str, Any], cfg: dict[str, Any], cfg_path: Path, run=_run,
                   clone: Path | None = None) -> list[Check]:
    s = "Optional"
    out = []
    repo = Path(os.path.expanduser(str(prompts.get("repo") or ".")))
    rel = prompts.get("unit_map")
    if not rel:
        out.append(Check(s, "unit map", "OFF", "prompts.unit_map not set (deploys: docs/deploy.md)"))
    else:
        path = repo / str(rel)
        data, why = read_json(path)
        if data is None:
            out.append(Check(s, "unit map", "FAIL", f"on, but {path}: {why}",
                             f"fix {path} (python3 -m json.tool {path}), or unset prompts.unit_map in {cfg_path}"
                             if why != "missing" else f"create {path} (templates/project/deploy.json) or unset "
                                                      f"prompts.unit_map in {cfg_path}"))
        else:
            try:
                import prompt_deploy as pd

                umap = pd.load_map({"repo": str(repo), "unit_map": str(rel)}) or {}
                out.append(Check(s, "unit map", "PASS", f"on: {path}, {len(umap.get('rules') or [])} rule(s)"))
            except Exception as e:  # a shape the loader rejects
                out.append(Check(s, "unit map", "FAIL", f"on, but {path} does not load ({type(e).__name__}: {e})",
                                 f"compare {path} with templates/project/deploy.json (docs/deploy.md)"))

    nightly = cfg.get("nightly") if isinstance(cfg.get("nightly"), dict) else {}
    test_cmd = str(nightly.get("test_cmd") or "").strip()
    night = str((clone or Path("/nonexistent")) / "scripts" / "night_launch.sh")
    rc, o, _e = (0, "", "") if test_cmd else run(["crontab", "-l"], timeout=30)
    cron = [ln for ln in (o or "").splitlines() if night in ln and not ln.lstrip().startswith("#")]
    if test_cmd:
        out.append(Check(s, "nightly", "PASS", f"on: {test_cmd[:80]}"))
    elif rc == 0 and cron:  # CC57: the command center's night runs from its own cron line (CC27)
        out.append(Check(s, "nightly", "PASS", f"on: cron `{' '.join(cron[0].split()[:5])}` {night}"))
    else:
        out.append(Check(s, "nightly", "OFF", "nightly.test_cmd not set and no night_launch.sh cron line"))

    dw = prompts.get("deploy_windows") if isinstance(prompts.get("deploy_windows"), dict) else {}
    if not dw.get("enabled"):
        out.append(Check(s, "deploy windows", "OFF", "prompts.deploy_windows.enabled is false"))
    else:
        bad = [t for t in dw.get("times") or [] if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(t))]
        if bad or not dw.get("times"):
            out.append(Check(s, "deploy windows", "FAIL", "on, but times " + (", ".join(map(str, bad)) or "empty") +
                             " (HH:MM)", f'edit prompts.deploy_windows.times in {cfg_path}, e.g. ["11:00", "15:00"]'))
        elif not rel:
            out.append(Check(s, "deploy windows", "FAIL", "on, but there is no unit map to deploy from",
                             f"set prompts.unit_map in {cfg_path} (docs/deploy.md), or set deploy_windows.enabled false"))
        else:
            out.append(Check(s, "deploy windows", "PASS", "on: " + ", ".join(map(str, dw["times"]))))

    # CC57: never run pytest with the project as cwd (it loads the project's conftest, which may boot its app); ask
    # the project's venv (else python3) to import pytest from a neutral folder
    venv = repo / "venv" / "bin" / "python"
    py = str(venv) if venv.is_file() else "python3"
    rc, o, e = run([py, "-c", "import pytest; print('pytest ' + pytest.__version__)"], cwd="/", timeout=60)
    out.append(Check(s, "test runner", "PASS", f"{_last_line(o or e) or 'pytest found'} ({py})") if rc == 0 else
               Check(s, "test runner", "WARN", f"`{py} -c 'import pytest'` failed: {_last_line(e or o)}",
                     f"{py} -m pip install pytest   (or pass your own --cmd to scripts/run_tests.py)"))
    return out


# 7. memory index -------------------------------------------------------------------------------------------------


def check_memory(prompts: dict[str, Any], clone: Path) -> list[Check]:
    s = "Memory"
    usage = prompts.get("usage") if isinstance(prompts.get("usage"), dict) else {}
    raw = usage.get("memory_md")
    if not raw:
        return [Check(s, "memory index", "OFF", "prompts.usage.memory_md not set")]
    path = Path(os.path.expanduser(str(raw)))
    cap = float(usage.get("memory_md_cap_kb") or 10)
    try:
        kb = path.stat().st_size / 1024
    except OSError:
        return [Check(s, "memory index", "WARN", f"{path} does not exist",
                      "it appears after a session saves its first memory; or fix prompts.usage.memory_md")]
    if kb <= cap:
        return [Check(s, "memory index", "PASS", f"{kb:.1f} KB of {cap:g} KB")]
    return [Check(s, "memory index", "WARN", f"{path} is {kb:.1f} KB, over its {cap:g} KB cap (loaded on every call)",
                  f"python3 {clone / 'scripts' / 'memory_trim.py'} --apply   (dry run without --apply)")]


# 8. version and package (TW2) ------------------------------------------------------------------------------------

# What every install needs from this clone: the /verify review (and the record a restart gate reads), the review and
# team agents, the planning skill and the Command Center commands. A pull or a local clean-up must not drop them.
# CC57: each is found in the clone or, for the user-level ones (/verify and the skill on the command center's box),
# under HOME; install_update.py only on a Control Tower install.
KEY_FILES = (
    ".claude/commands/verify.md", "scripts/verify_record.py",
    ".claude/agents/code-reviewer.md", ".claude/agents/ux-ui-reviewer.md",
    ".claude/agents/team/builder.md", ".claude/agents/team/validator.md",
    ".claude/skills/fable-plans-opus-codes/SKILL.md",
    ".claude/commands/cc.md", ".claude/commands/new-prompt.md", ".claude/commands/new-project.md",
    ".claude/commands/rlm.md",
)
CT_KEY_FILES = ("scripts/install_update.py",)
UPDATE_FIX = "git pull && ./install.sh --diff   (then ./install.sh --update; docs/updating.md)"


def _version_tuple(text: str) -> tuple[int, ...] | None:
    try:
        return tuple(int(x) for x in text.strip().lstrip("v").split("."))
    except ValueError:
        return None


def check_version(clone: Path, online: bool = False, run=_run) -> list[Check]:
    s, name = "Version", "version"
    if not ct_install(clone):
        return [Check(s, name, "OFF", "not a Control Tower install (no VERSION): the command center has no release")]
    try:
        local = (clone / "VERSION").read_text().strip()
    except OSError:
        return [Check(s, name, "WARN", f"{clone / 'VERSION'} is missing", f"cd {clone} && {UPDATE_FIX}")]
    rc, _o, _e = run(["git", "-C", str(clone), "rev-parse", "--git-dir"], timeout=20)
    if rc != 0:
        return [Check(s, name, "WARN", f"v{local}; {clone} is not a git clone, so it cannot be compared",
                      "git clone https://github.com/LosAICode/control-tower.git, then ./install.sh in the clone")]
    note = ""
    if online:
        rc, _o, e = run(["git", "-C", str(clone), "fetch", "-q", "origin", "main"], timeout=60)
        if rc != 0:
            note = f"; fetch failed ({_last_line(e)})"
    rc, remote, _e = run(["git", "-C", str(clone), "show", "origin/main:VERSION"], timeout=20)
    remote = remote.strip() if rc == 0 else ""
    lv, rv = _version_tuple(local), _version_tuple(remote)
    seen = "" if online else " (as last fetched; --online fetches)"
    if not remote or rv is None or lv is None:
        return [Check(s, name, "PASS", f"v{local}; origin/main has no VERSION to compare{seen}{note}")]
    if lv < rv:
        return [Check(s, name, "WARN", f"v{local} is behind origin/main v{remote}{seen}{note}",
                      f"cd {clone} && {UPDATE_FIX}")]
    return [Check(s, name, "PASS", f"v{local}, origin/main v{remote}{seen}{note}")]


def check_ct_new(clone: Path, project: str | None) -> list[Check]:
    """A ``<file>.ct-new`` beside a project template: an update's merge that hit a conflict, not yet resolved."""
    s, name = "Version", "unmerged updates"
    if not ct_install(clone):
        return [Check(s, name, "OFF", "not a Control Tower install (no VERSION): no install.sh --update merges")]
    if not project:
        return [Check(s, name, "OFF", "no project (prompts.repo) to look in")]
    base = clone / "templates" / "project"
    proj = Path(os.path.expanduser(project))
    left = sorted(str(p.relative_to(base)) + ".ct-new" for p in base.rglob("*")
                  if p.is_file() and (proj / (str(p.relative_to(base)) + ".ct-new")).exists())
    if not left:
        return [Check(s, name, "PASS", "no .ct-new file left in the project")]
    first = left[0][: -len(".ct-new")]
    return [Check(s, name, "WARN", f"{len(left)} update merge(s) with conflicts: " + ", ".join(left),
                  f"compare {proj / first} with {proj / left[0]}, keep what you want, then delete the .ct-new")]


def check_key_files(clone: Path, home: Path | None = None) -> list[Check]:
    s, name = "Version", "key files"
    files = KEY_FILES + (CT_KEY_FILES if ct_install(clone) else ())
    homes = [] if home is None else [home]
    gone = [f for f in files if not any((base / f).is_file() for base in [clone, *homes])]
    if not gone:
        at_home = sum(not (clone / f).is_file() for f in files)
        return [Check(s, name, "PASS", f"{len(files)} present (/verify, agents, skill, commands)"
                      + (f"; {at_home} of them under {home}" if at_home else ""))]
    return [Check(s, name, "FAIL", "missing: " + ", ".join(gone),
                  f"cd {clone} && git checkout -- " + " ".join(gone) + "   (or git pull; a user-level one: copy it to "
                  + (f"{home}/" if home else "~/") + "<path>)")]


TMUX_FIX = ("start hand sessions in tmux: `tmux new -s <name>`, then `claude`; after a disconnect, "
            "`tmux attach -t <name>`")


def check_hand_sessions(tree: dict[int, tuple[int, str]] | None = None, which=shutil.which) -> list[Check]:
    """CC65: one WARN per ``claude`` process started over SSH outside tmux (a dropped link ends it; the owner 11-28:
    a laptop restart lost every hand session). Background sessions run under the ``claude`` daemon, not sshd."""
    import prompt_conduct as pcd

    s = "Sessions"
    tree = pcd.proc_tree() if tree is None else tree
    fix = TMUX_FIX if which("tmux") else "install tmux first (`dnf install -y tmux`), then " + TMUX_FIX
    out = []
    for pid, (_, comm) in sorted(tree.items()):
        sshd, tmux = pcd.ssh_tmux(tree, pid)
        if comm == "claude" and sshd and not tmux:
            out.append(Check(s, f"hand session pid {pid}", "WARN",
                             "runs over SSH outside tmux: it ends when the link drops (`cc adopt <sid>` rescues one)",
                             fix))
    return out or [Check(s, "hand sessions", "PASS", "none runs over SSH outside tmux")]


def check_host(vault: Path = VAULT_KEY) -> list[Check]:
    """CC110: which box this is (``/etc/neurogen-host``; missing = server). A laptop holding production's vault key is
    the wrong box, or a copied secret: WARN."""
    s, name = "Host", "host"
    try:
        role = host_role.host_role()
    except ValueError as e:
        return [Check(s, name, "FAIL", str(e), f"write 'server' or 'laptop' into {host_role.marker_path()}")]
    if role == "laptop" and vault.exists():
        return [Check(s, name, "WARN", f"laptop, but {vault} is here (production's vault key): wrong box?",
                      f"on the server, remove {host_role.marker_path()}; on a laptop, remove the copied key")]
    return [Check(s, name, "PASS", role)]


def check_sync(tracker: Path, now: float) -> list[Check]:
    """CC112 (2026-12-06): on a laptop, how old its last good sync is (``<tracker>/sync-state.json``, written by
    ``laptop_sync.py``). The server prints no line."""
    try:
        if host_role.host_role() != "laptop":
            return []
    except ValueError:
        return []  # check_host FAILs it
    s, name, fix = "Host", "sync", f"python3 {CLONE}/scripts/laptop_sync.py"
    got, why = read_json(tracker / "sync-state.json")
    try:
        age = int((now - datetime.fromisoformat(got["last_good"]).timestamp()) // 60)
    except (TypeError, KeyError, ValueError):
        return [Check(s, name, "WARN", f"no good sync yet ({tracker / 'sync-state.json'}: {why or 'no last_good'})",
                      fix)]
    if age > SYNC_STALE_MIN:
        return [Check(s, name, "WARN", f"last good sync {age} min ago (over {SYNC_STALE_MIN})", fix)]
    return [Check(s, name, "PASS", f"last good sync {age} min ago")]


CONDUCT_STALE_S = 600  # desk_bridge.OFFLINE_S: the desk shows the laptop offline from then on


def check_laptop_conduct(tracker: Path, now: float) -> list[Check]:
    """CC116 (2026-12-06): on a laptop, when its conductor tick last got a snapshot to the server
    (``<tracker>/laptop-conduct.json``). The server prints no line."""
    try:
        if host_role.host_role() != "laptop":
            return []
    except ValueError:
        return []  # check_host FAILs it
    s, name, fix = "Host", "conduct snapshot", "run `cc conduct` here; check `ssh <host.server_ssh>`"
    got, why = read_json(tracker / "laptop-conduct.json")
    last = (got or {}).get("last_good_snapshot") if isinstance(got, dict) else None
    try:
        age = int((now - datetime.fromisoformat(str(last)).timestamp()) // 60)
    except (TypeError, ValueError):
        return [Check(s, name, "WARN", f"no snapshot reached the server yet ({why or 'no last_good_snapshot'})", fix)]
    if age * 60 >= CONDUCT_STALE_S:
        return [Check(s, name, "WARN", f"last good snapshot {last} ({age} min ago): the desk shows this laptop "
                                       "offline", fix)]
    return [Check(s, name, "PASS", f"last good snapshot {last} ({age} min ago)")]


def check_earlyoom(which=shutil.which, run=_run) -> list[Check]:
    """CC98: the server's last line against running out of memory (docs/command-center.md › earlyoom)."""
    s, name = "Server", "earlyoom"
    if not which("earlyoom"):
        return [Check(s, name, "OFF", "not installed (optional: ends a test or session before memory runs out)")]
    rc, o, e = run(["systemctl", "is-active", "earlyoom"], timeout=20)
    return [Check(s, name, "PASS", "active") if rc == 0 else
            Check(s, name, "WARN", f"installed, but not active ({_last_line(o or e) or f'exit {rc}'})",
                  "systemctl enable --now earlyoom")]


# run + render ----------------------------------------------------------------------------------------------------


def run(clone: Path, home: Path, tracker: Path, cfg_path: Path, online: bool = False,
        now: float | None = None) -> tuple[list[Check], int]:
    cfg, why = read_json(cfg_path)
    cfg = cfg if isinstance(cfg, dict) else None
    if cfg is None and not why:
        why = "not a JSON object"
    prompts = cfg.get("prompts") if cfg and isinstance(cfg.get("prompts"), dict) else {}
    project = str(prompts.get("repo") or "") or None
    checks = check_host()  # CC110: first, so every other line is read as this box's
    checks += check_sync(tracker, time.time() if now is None else now)
    checks += check_laptop_conduct(tracker, time.time() if now is None else now)
    checks += check_tools()
    checks += check_install(clone, cfg, why, cfg_path)
    checks += check_settings(clone, home, project)
    checks += check_hooks(clone, tracker, time.time() if now is None else now)
    conduct = prompts.get("conduct") if isinstance(prompts.get("conduct"), dict) else {}
    checks += check_conductor_hooks(conduct, home, tracker, time.time() if now is None else now)
    checks += check_version(clone, online)
    checks += check_ct_new(clone, project)
    checks += check_key_files(clone, home)
    checks += check_hand_sessions()
    checks += check_earlyoom()
    if prompts:
        checks += check_command_center(clone, online)
        checks += check_laptop_holds(cfg or {}, time.time() if now is None else now)
        checks += check_next(clone, tracker, time.time() if now is None else now)
        checks += check_coordinator(prompts, clone, home)
        checks += check_optional(prompts, cfg or {}, cfg_path, clone=clone)
        checks += check_memory(prompts, clone)
    else:
        for sec in ("Command Center", "Coordinator", "Optional", "Memory"):
            checks.append(Check(sec, sec.lower(), "WARN", "skipped: no readable config with a 'prompts' block",
                                "fix the config FAIL above, then rerun doctor"))
    return checks, 1 if any(c.status == "FAIL" for c in checks) else 0


def render_text(checks: list[Check], clone: Path) -> str:
    lines = [f"{'Control Tower' if ct_install(clone) else 'Command Center'} doctor: {clone}"]
    section = None
    for c in checks:
        if c.section != section:
            section = c.section
            lines.append(f"== {section}")
        lines.append(f"{c.status:<4}  {c.name}: {c.text}")
        if c.fix and c.status in ("WARN", "FAIL"):
            lines.append(f"      fix: {c.fix}")
    n = {k: sum(c.status == k for c in checks) for k in ("PASS", "WARN", "FAIL", "OFF")}
    lines.append(f"{n['PASS']} PASS, {n['WARN']} WARN, {n['FAIL']} FAIL, {n['OFF']} off: "
                 + ("all good" if not n["FAIL"] else "fix each FAIL above, then rerun doctor"))
    return "\n".join(lines) + "\n"


def main(as_json: bool = False, online: bool = False) -> int:
    import session_tracker as st

    checks, rc = run(CLONE, Path.home(), st.tracker_dir(), st.config_path(), online)
    if as_json:
        print(json.dumps({"ok": rc == 0, "clone": str(CLONE), "checks": [asdict(c) for c in checks]}, indent=2))
    else:
        print(render_text(checks, CLONE), end="")
    return rc


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--online", action="store_true", help="also check GitHub (`issues`)")
    a = ap.parse_args()
    sys.exit(main(a.json, a.online))
