#!/usr/bin/env python3
"""Deploy windows by day (CC28, #961): at the owner's window times, ship what is on main under the standing OK.

Cron runs ``deploy_windows.py run --cron`` at each window (owner 11-10: 11:00, 15:00, 19:00, odd hours clear of the
even-hour git auto-sync and of the 21:00 night). One window:

1. Skips (reported, no retry) while the windows are off in config, the night runs (its lock is held), or another
   deploy-run runs (``cc-deploy-run.lock``).
2. Reads ``command_center.py deploy-ready --json`` (reads only). Nothing to restart → a quiet "nothing new" record.
3. Window-only checks on top: every prompt that ships has a passing ``tests:`` verdict for its sha (``none: <why>``
   counts), and no migration that ships is unapplied (the report names what the owner runs: CLAUDE.md §4).
4. A WAIT that passes by itself (a NeuroGen AI build, a live call, memory, a sandbox lock, a session landing) is read
   again every ``retry_every_min`` up to ``retry_for_min``, then the window gives up until the next one. Any other
   WAIT (verify gap, untested, migration, hold, freeze, merge state, uncommitted unit files, main line) stops the
   window at once: it needs a session or the owner, and the report says which.
5. OK → ``deploy_launch.sh "<standing OK> (window HH:MM)"`` with ``CC_DEPLOY_ACTOR=window HH:MM`` (the deploy
   record's session), then waits for ``EXIT=`` in its log. A failed run is reported and never rerun here, except
   CC144: a run that stopped on the memory floor with nothing restarted (``FAILED:`` class ``memory``, nothing live)
   is a retryable WAIT like those in 4: deploy-ready is read again and the run launched again within the same budget.
6. CC120 (owner 12-06): after ``EXIT=0`` and the log's "deploy done: commits to main are open again" line, push
   neurogen main to GitHub, fast-forward only (``merge-base --is-ancestor origin/main main``): never ``--force``, never
   a merge in the live tree. If GitHub has commits main lacks, the record says so and the owner decides.

``--dry-run`` prints the decision and ``deploy-run --dry-run``'s plan; it restarts nothing, waits for nothing and
writes no record. Records: ``~/.claude/session-tracker/deploys/windows/<date>T<HHMM>.json`` and one line per window
in ``reports/deploy-windows/<date>.md``. Config: tracker config ``prompts.deploy_windows``.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

HOOKS = Path(__file__).resolve().parent.parent
CC = HOOKS / "scripts" / "command_center.py"
LAUNCH = HOOKS / "scripts" / "deploy_launch.sh"
REPORT_DIR = HOOKS / "reports" / "deploy-windows"
RECORD_DIR = Path.home() / ".claude" / "session-tracker" / "deploys" / "windows"
TRACKER_CONFIG = Path(os.environ.get("SESSION_TRACKER_CONFIG") or Path.home() / ".claude" / "session-tracker" / "config.json")
NIGHT_LOCK = "/run/lock/neurogen-nightly.lock"
DEPLOY_LOCK = "/run/lock/cc-deploy-run.lock"
RUN_WAIT_S = 60 * 60  # a full plan takes ~15 min; give up reading its log after an hour (the run itself goes on)
NG = Path("/opt/neurogenserver")
DONE_LINE = "deploy done: commits to main are open again"  # command_center.close_window, on a successful run

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "times": ["11:00", "15:00", "19:00"],
    "retry_every_min": 10,
    "retry_for_min": 50,
    "standing_ok": {"quote": "", "date": ""},
}
# deploy-ready check names whose WAIT passes by itself (prompt_ready.py + the unit map's guards)
RETRYABLE = {"no NeuroGen AI build running", "0 live calls on :5026", "memory", "locks", "no session landing"}


def load_config(path: Path = TRACKER_CONFIG) -> dict[str, Any]:
    try:
        got = (json.loads(path.read_text()).get("prompts") or {}).get("deploy_windows") or {}
    except (OSError, ValueError):
        got = {}
    return {**DEFAULTS, **got}


def standing_quote(cfg: dict[str, Any]) -> str:
    ok = cfg.get("standing_ok") or {}
    return str(ok.get("quote") or "").strip() if isinstance(ok, dict) else str(ok).strip()


def lock_held(path: str) -> bool:
    """True while another process holds ``path`` (flock). The probe takes and drops it at once."""
    try:
        fh = open(path, "a")
    except OSError:
        return False
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        fh.close()  # closing drops the lock
    return False


def nearest_window(now: datetime, times: list[str]) -> str:
    """The configured time this run belongs to (cron starts it on the minute; a manual run names the closest)."""
    mins = now.hour * 60 + now.minute

    def dist(t: str) -> int:
        h, m = (int(x) for x in t.split(":"))
        return abs(h * 60 + m - mins)

    return min(times, key=dist) if times else now.strftime("%H:%M")


def run_ready(run: Callable[..., Any] = subprocess.run) -> tuple[int, dict[str, Any] | None, str]:
    """``deploy-ready --json``: (exit code, parsed JSON or None, stderr tail)."""
    try:
        p = run([sys.executable, str(CC), "deploy-ready", "--json"], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 124, None, f"{type(e).__name__}: {e}"[:400]
    try:
        return p.returncode, json.loads(p.stdout), (p.stderr or "")[-400:]
    except ValueError:
        return p.returncode, None, ((p.stderr or "") + (p.stdout or ""))[-400:]


def window_checks(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """The window's own checks: tests verdicts (CC27) and unapplied migrations. Both need a session or the owner."""
    out = []
    for u in plan.get("untested") or []:
        label = f"{u.get('module')}/{u.get('id') or u.get('rel')}"
        out.append({"name": "tests verdict", "ok": False, "detail": f"{label}: {u.get('why')}"})
    todo = [m for m in plan.get("migrations") or [] if not m.get("applied_at_boot") and not m.get("in_prod")]
    if todo:
        how = plan.get("migrate") or "CLAUDE.md §4 (vault_exec.sh, build_app(), flask_migrate.upgrade)"
        out.append({"name": "migration unapplied", "ok": False,
                    "detail": f"{', '.join(m['file'] for m in todo)}; the owner applies it first: {how}"})
    return out


def decide(ready: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """('nothing' | 'ok' | 'retry' | 'stop', the WAITs). Nothing to restart wins over any WAIT."""
    plan = ready.get("plan") or {}
    if not plan.get("steps"):
        return "nothing", []
    waits = [c for c in (ready.get("checks") or []) if not c.get("ok")] + window_checks(plan)
    if not waits:
        return "ok", []
    if all(c["name"] in RETRYABLE for c in waits):
        return "retry", waits
    return "stop", waits


def wait_text(waits: list[dict[str, Any]]) -> str:
    return "; ".join(c["name"] + (f": {c['detail']}" if c.get("detail") else "") for c in waits)


def launch(quote: str, actor: str, run: Callable[..., Any] = subprocess.run) -> tuple[int | None, str]:
    """Start the detached deploy-run; returns (None, log path) or (exit code, why) when it could not start."""
    try:
        p = run([str(LAUNCH), quote], capture_output=True, text=True, timeout=120,
                env={**os.environ, "CC_DEPLOY_ACTOR": actor})
    except (OSError, subprocess.TimeoutExpired) as e:
        return 124, f"{type(e).__name__}: {e}"[:400]
    m = re.search(r"^log: (\S+)", p.stdout or "", re.M)
    if p.returncode != 0 or not m:
        return p.returncode or 1, ((p.stderr or "") + (p.stdout or ""))[-400:]
    return None, m.group(1)


def read_exit(log: str, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
              limit_s: float = RUN_WAIT_S) -> int | None:
    """The ``EXIT=<n>`` the run's log ends with, or None if it has not ended within ``limit_s``."""
    end = clock() + limit_s
    while True:
        try:
            m = re.search(r"^EXIT=(\d+)", Path(log).read_text(errors="replace"), re.M)
        except OSError:
            m = None
        if m:
            return int(m.group(1))
        if clock() >= end:
            return None
        sleep(15)


FAILED_PREFIX = "FAILED: "  # CC137: prompt_run.FAILED_PREFIX (this script imports nothing of the command center)


def read_failure(log: str) -> dict[str, Any] | None:
    """CC137: the last ``FAILED: {json}`` line deploy-run wrote to its log, or None (no line, a bad line, no log)."""
    try:
        lines = Path(log).read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if line.startswith(FAILED_PREFIX):
            try:
                got = json.loads(line[len(FAILED_PREFIX):])
            except ValueError:
                return None
            return got if isinstance(got, dict) else None
    return None


def failure_text(f: dict[str, Any]) -> str:
    """CC137: the report line's words for a failed run: where it stopped, why, what is live, how to continue."""
    if f.get("unit"):
        where = f"at step {f.get('step')} of {f.get('of')} ({f['unit']})"
    else:
        where = "before any restart"
    text = f"deploy-run stopped {where}: {f.get('reason') or 'no reason given'} [{f.get('class') or 'other'}]"
    if f.get("unit"):
        text += (f"; live: {', '.join(f.get('live') or []) or 'none'}"
                 f"; not live: {', '.join(f.get('not_live') or []) or 'none'}")
    return text + f"; continue: {f.get('continue') or '/deploy'}"


def deploy_done(log: str) -> bool:
    """CC120: the run's log closed its restart window with "deploy done" (the "window open" lines only quote it)."""
    try:
        text = Path(log).read_text(errors="replace")
    except OSError:
        return False
    return DONE_LINE in text and "deploy stopped" not in text


def push_main(run: Callable[..., Any] = subprocess.run, repo: Path = NG) -> tuple[str, str]:
    """CC120 (owner 12-06): push neurogen main to GitHub after a successful deploy, fast-forward only.

    Returns (result, line): ``pushed`` (git's last line), ``not pushed`` (GitHub has commits main lacks: behind,
    ahead; the owner merges origin/main in a scratch worktree) or ``failed`` (why). Never ``--force``."""
    def git(*args: str, timeout: int = 120) -> Any:
        return run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)

    def last(r: Any) -> str:
        lines = [ln for ln in f"{r.stdout or ''}\n{r.stderr or ''}".splitlines() if ln.strip()]
        return lines[-1].strip() if lines else ""

    try:
        r = git("fetch", "origin", "main")
        if r.returncode:
            return "failed", f"git fetch origin main exit {r.returncode}: {last(r)}"
        r = git("merge-base", "--is-ancestor", "origin/main", "main")
        if r.returncode == 1:
            counts = (git("rev-list", "--left-right", "--count", "origin/main...main").stdout or "").split()
            ba = f"behind {counts[0]}, ahead {counts[1]}" if len(counts) == 2 else "counts unreadable"
            return "not pushed", (f"GitHub has commits main lacks ({ba}): origin/main needs merging in a scratch "
                                  "worktree first, the owner's call")
        if r.returncode:
            return "failed", f"git merge-base exit {r.returncode}: {last(r)}"
        r = git("push", "origin", "main", timeout=900)
        if r.returncode:
            return "failed", f"git push origin main exit {r.returncode}: {last(r)}"
        return "pushed", last(r)
    except (OSError, subprocess.TimeoutExpired) as e:
        return "failed", f"git: {e}"


class Window:
    """One window. Every outside effect is an attribute, so the tests swap fakes in."""

    def __init__(self, cfg: dict[str, Any], when: str, dry_run: bool = False):
        self.cfg, self.when, self.dry_run = cfg, when, dry_run
        self.ready = run_ready
        self.launch = launch
        self.read_exit = read_exit
        self.deploy_done = deploy_done
        self.read_failure = read_failure
        self.push = push_main
        self.lock_held = lock_held
        self.sleep = time.sleep
        self.clock = time.time
        self.dry_plan = lambda quote: subprocess.run(
            [sys.executable, str(CC), "deploy-run", "--dry-run", "--owner-ok", quote],
            capture_output=True, text=True, timeout=600).stdout
        self.say: Callable[[str], None] = print
        self.tries = 0

    def run(self) -> dict[str, Any]:
        rec: dict[str, Any] = {"window": self.when, "start": datetime.now().isoformat(timespec="seconds"),
                               "dry_run": self.dry_run}
        quote = standing_quote(self.cfg)
        if not self.cfg.get("enabled") and not self.dry_run:
            return self._end(rec, "skipped", "deploy windows are off (config prompts.deploy_windows.enabled)")
        if not quote:
            return self._end(rec, "skipped", "no standing OK in config (prompts.deploy_windows.standing_ok.quote)")
        if self.lock_held(NIGHT_LOCK):
            return self._end(rec, "skipped", f"the night runs ({NIGHT_LOCK} held)")
        if self.lock_held(DEPLOY_LOCK):
            return self._end(rec, "skipped", f"another deploy-run runs ({DEPLOY_LOCK} held)")
        every = float(self.cfg.get("retry_every_min") or 10) * 60
        until = self.clock() + float(self.cfg.get("retry_for_min") or 50) * 60
        while True:
            self.tries += 1
            rc, ready, err = self.ready()
            if ready is None:
                return self._end(rec, "failed", f"deploy-ready gave no JSON (exit {rc}): {err.strip()}",
                                 needs="owner")
            plan = ready.get("plan") or {}
            rec["prompts"] = [f"{e.get('module')}/{e.get('id') or e.get('name')}" for e in plan.get("prompts") or []]
            rec["units"] = [st.get("unit") for st in plan.get("steps") or []]
            verdict, waits = self.decide(ready)
            rec["tries"] = self.tries
            if verdict == "nothing":
                return self._end(rec, "nothing", "every unit already runs main's commits")
            if verdict == "stop":
                return self._end(rec, "wait", wait_text(waits), needs="session or owner")
            if verdict == "retry":
                if self.dry_run:
                    return self._end(rec, "wait", wait_text(waits) + " (passes by itself; a real window re-reads it)")
                if self.clock() + every > until:
                    return self._end(rec, "wait", wait_text(waits) + f" (still after {self.tries} reads; next window)")
                self.say(f"window {self.when}: WAIT {wait_text(waits)}; reading again in {int(every // 60)} min")
                self.sleep(every)
                continue
            full = f"{quote} (window {self.when})"
            if self.dry_run:
                self.say(self.dry_plan(full) or "")
                return self._end(rec, "would ship", f"{len(rec['units'])} units: {', '.join(rec['units'])}")
            rc, got = self.launch(full, f"window {self.when}")
            if rc is not None:
                return self._end(rec, "failed", f"deploy_launch.sh could not start (exit {rc}): {got.strip()}",
                                 needs="owner")
            rec["log"] = got
            code = self.read_exit(got)
            if code == 0:
                why = f"{len(rec['units'])} units: {', '.join(rec['units'])}"
                if self.deploy_done(got):
                    rec["push"], line = self.push()
                    why += f"; main {rec['push']} to GitHub: {line}"
                else:
                    rec["push"] = "not pushed"
                    why += f'; main not pushed: the log has no "{DONE_LINE}" line'
                return self._end(rec, "shipped", why, needs=None if rec["push"] == "pushed" else "owner")
            if code is None:
                return self._end(rec, "failed", f"no EXIT= in {got} after {RUN_WAIT_S // 60} min", needs="owner")
            f = self.read_failure(got)
            if f:
                rec["failure"] = {**f, "log": got}
            if f and f.get("class") == "memory" and f.get("live") == []:  # CC144: nothing restarted, memory passes
                if self.clock() + every > until:
                    return self._end(rec, "wait", f"{failure_text(f)} (still after {self.tries} reads; next window)")
                self.say(f"window {self.when}: WAIT {failure_text(f)}; reading again in {int(every // 60)} min")
                rec.pop("failure", None)  # a later launch that ships leaves no stale failure in the record
                self.sleep(every)
                continue
            if f:
                return self._end(rec, "failed", f"{failure_text(f)}; log {got}; never rerun without the owner",
                                 needs="owner")
            return self._end(rec, "failed", f"deploy-run EXIT={code} (log {got}); never rerun without the owner",
                             needs="owner")

    decide = staticmethod(decide)

    def _end(self, rec: dict[str, Any], result: str, why: str, needs: str | None = None) -> dict[str, Any]:
        rec.update(result=result, why=why, end=datetime.now().isoformat(timespec="seconds"))
        if needs:
            rec["needs"] = needs
        self.say(f"window {self.when}: {result}: {why}")
        return rec


def write_record(rec: dict[str, Any], record_dir: Path | None = None, report_dir: Path | None = None) -> None:
    record_dir, report_dir = record_dir or RECORD_DIR, report_dir or REPORT_DIR
    day = rec["start"][:10]
    record_dir.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = rec["start"].replace("-", "").replace(":", "")[:13]
    (record_dir / f"{stamp}.json").write_text(json.dumps(rec, indent=1) + "\n")
    report = report_dir / f"{day}.md"
    head = "" if report.exists() else f"# Deploy windows {day}\n\n"
    line = f"- {rec['start'][11:16]} window {rec['window']}: **{rec['result']}**: {rec['why']}"
    if rec.get("needs"):
        line += f" (needs: {rec['needs']})"
    with report.open("a") as fh:
        fh.write(head + line + "\n")


def refresh_next() -> None:
    """CC56: after a window's record, rewrite next.json (the status line's next:) and push a WAIT/FAILED once."""
    try:
        subprocess.run([sys.executable, str(CC), "next-cache"], capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        pass  # the cache is a view: the 10-minute cron writes it next


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run one window now")
    r.add_argument("--time", metavar="HH:MM", help="the window this run is (default: the configured one nearest now)")
    r.add_argument("--dry-run", action="store_true", help="print the decision and the deploy-run plan; restart nothing")
    r.add_argument("--cron", action="store_true", help="started by cron (writes the record; same as a manual run)")
    args = ap.parse_args(argv)
    import host_role  # CC110: the script's own folder is on sys.path
    host_role.require_server("deploy_windows.py run")
    cfg = load_config()
    when = args.time or nearest_window(datetime.now(), list(cfg.get("times") or []))
    rec = Window(cfg, when, dry_run=args.dry_run).run()
    if not args.dry_run:
        write_record(rec)
        refresh_next()
    return {"shipped": 0, "nothing": 0, "would ship": 0, "skipped": 0, "wait": 1}.get(rec["result"], 2)


if __name__ == "__main__":
    sys.exit(main())
