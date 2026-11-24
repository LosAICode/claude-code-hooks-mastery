"""CC47 (owner 2026-11-16): proofs as code. A prompt's ``proof_cmd:`` names a free probe script; deploy-run runs it
after the restart that deployed the prompt, and a pass sets the prompt done.

Owner's choice 11-16: 0-credit only, auto-close. So:

- ``validate`` refuses any command that is not a plain argv (no shell metacharacters) naming a script under the
  allowlisted dirs (``tests/browser/``, ``tests/live_probes/``) of the project's live tree. It also refuses the
  cookie minters, a script that boots the app (``create_app``: CLAUDE.md §1), a script that launches Chrome without
  ``sandboxed_browser`` (never Chrome as root), and any ``proof_account`` outside the probe accounts.
- ``run_one`` checks the guards (no Magnus build, no freeze) and reads ``max(id)`` of ``ai_usage_logs`` (read-only).
  It then runs the probe from the live tree with a 5-minute limit; a probe account's cookie comes from ``ux_mint.py``
  through ``vault_exec.sh`` on a pipe, never a shell. A probe that imports ``build_app`` writes its own rows, so it
  runs under ``vault_exec.sh`` too (its ``DATABASE_URL``; CC54), with ``NEUROGEN_SKIP_EVENTLET_MONKEYPATCH=1``; an
  HTTP-only probe gets no vault. It reads the usage rows the run added.
- ``judge``: PASS = exit 0, and either no new usage row or new rows on non-probe accounts only (by ``user_id``).
  Anything else fails; a row on a probe account fails with its cost.
- The probe's output goes to ``/var/log/neurogen-proofs/<date>/<module>-<ID>.log`` (root-only) and is never printed.

Every outside effect (spawn, usage reader, guards, locks) is injected, so the tests use fakes and touch no production.
"""
from __future__ import annotations

import fcntl
import fnmatch
import os
import re
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

DEFAULTS: dict[str, Any] = {
    "dirs": ["tests/browser", "tests/live_probes"],
    "accounts": [318, 320, 321, 322, 323],  # tests/browser/ux_walk_policy.LIVE_PROBES: the only accounts ux_mint mints
    "deny": ["ux_mint.py", "mint_cookie.py", "*stub_server*"],  # they print or carry cookies, or serve stubs
    "python": "venv/bin/python",
    "vault": "scripts/vault_exec.sh",
    "mint": "tests/browser/ux_mint.py",
    "log_root": "/var/log/neurogen-proofs",
    "lock": "/run/lock/neurogen-proof-run.lock",
    "walk_lock": "/run/lock/neurogen-ux-walk.lock",  # the browser walkers' lock (fp4_states_probe.py usage)
    "timeout_s": 300,
    "psql": ["psql", "-h", "127.0.0.1", "-U", "postgres", "-d", "neurogenserver", "-tAc"],
}

OUT = "{out}"  # the one non-argv token: the probe's own output dir
_META = re.compile(r"""[;|&<>$`\\()\[\]*?!~#'"{}\n\r]""")
_BOOTS = re.compile(r"\bcreate_app\b|^\s*from\s+app\s+import\b|^\s*import\s+app\b", re.MULTILINE)
# CC54: the import, not the word (an HTTP probe's docstring may name build_app); indented: probes import it in main()
_DB = re.compile(r"^\s*(?:from\s+channel_listeners_server\s+import\b[^\n]*\bbuild_app\b"
                 r"|import\s+channel_listeners_server\b)", re.MULTILINE)
_CHROME = re.compile(r"playwright|chromium|pyppeteer|selenium", re.IGNORECASE)
TAIL_LINES = 20


def options(spec: dict[str, Any] | None) -> dict[str, Any]:
    """The defaults, with ``prompts.proof_cmd`` from the config over them."""
    over = (spec or {}).get("proof_cmd")
    return {**DEFAULTS, **(over if isinstance(over, dict) else {})}


def accounts_of(value: Any, opt: dict[str, Any]) -> list[int]:
    """``proof_account``: one id or several (spaces or commas). Each must be a probe account."""
    if value is None or value == "":
        return []
    raw = value if isinstance(value, list) else re.split(r"[\s,]+", str(value).strip())
    allowed = {int(a) for a in opt["accounts"]}
    out = []
    for x in raw:
        s = str(x).strip()
        if not s:
            continue
        if not s.isdigit() or int(s) not in allowed:
            raise ValueError(f"proof_account {s!r} is not a probe account (only {', '.join(map(str, sorted(allowed)))})")
        out.append(int(s))
    return list(dict.fromkeys(out))


def validate(cmd: Any, account: Any, repo: str | Path, opt: dict[str, Any] | None = None) -> dict[str, Any]:
    """The checked command: ``{"argv", "script", "accounts", "chrome", "vault"}``; ValueError with the reason otherwise."""
    opt = opt or DEFAULTS
    text = str(cmd or "").strip()
    if not text:
        raise ValueError("proof_cmd is empty")
    bad = sorted(set(_META.findall(text.replace(OUT, ""))))
    if bad:
        raise ValueError(f"proof_cmd has shell characters {''.join(bad)!r}: argv only (no pipes, quotes, "
                         f"redirects or variables; {OUT} is the probe's output dir)")
    tokens = text.split()
    if tokens[0] in (opt["python"], DEFAULTS["python"], "python", "python3") and len(tokens) > 1:
        tokens = tokens[1:]
    script, rest = tokens[0], tokens[1:]
    root = os.path.realpath(str(repo))
    real = os.path.realpath(script if os.path.isabs(script) else os.path.join(root, script))
    dirs = [os.path.realpath(os.path.join(root, d)) for d in opt["dirs"]]
    if not any(real.startswith(d + os.sep) for d in dirs):
        raise ValueError(f"proof_cmd script {script} is outside the allowlist ({', '.join(d + '/' for d in opt['dirs'])})")
    if not os.path.isfile(real):
        raise ValueError(f"proof_cmd script {script} does not exist in {root}")
    name = os.path.basename(real)
    if any(fnmatch.fnmatch(name, pat) for pat in opt["deny"]):
        raise ValueError(f"proof_cmd script {name} is a cookie minter or stub server, never a probe")
    try:
        body = Path(real).read_text(errors="replace")
    except OSError as e:
        raise ValueError(f"proof_cmd script {script} is unreadable ({type(e).__name__})") from None
    if _BOOTS.search(body):
        raise ValueError(f"proof_cmd script {script} boots the app (create_app / from app import): never on the live "
                         "tree (CLAUDE.md §1)")
    chrome = bool(_CHROME.search(body))
    if chrome and "sandboxed_browser" not in body:
        raise ValueError(f"proof_cmd script {script} launches a browser without sandboxed_browser: Chrome runs as "
                         "neurogen-render, never as root")
    rel = os.path.relpath(real, root)
    vault = bool(_DB.search(body))
    argv = ([opt["vault"]] if vault else []) + ([opt["python"], rel] if real.endswith(".py") else [rel]) + rest
    return {"argv": argv, "script": rel, "accounts": accounts_of(account, opt), "chrome": chrome, "vault": vault}


# --- locks, usage, spawn (the real ones; tests pass fakes) ---------------------------------------------------------


def take_lock(path: str) -> Any:
    """The lock if free (never waited on): the open file holding it, else None."""
    try:
        fh = open(path, "a")
    except OSError:
        return None
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


class PsqlUsage:
    """``ai_usage_logs`` read through psql in a read-only transaction."""

    def __init__(self, opt: dict[str, Any], run: Callable[..., Any] = subprocess.run):
        self.cmd = list(opt["psql"])
        self.run = run

    def _q(self, sql: str) -> list[str]:
        env = dict(os.environ, PGOPTIONS="-c default_transaction_read_only=on")
        p = self.run([*self.cmd, sql], capture_output=True, text=True, timeout=30, env=env)
        if p.returncode != 0:
            raise OSError(f"psql exit {p.returncode}")
        return [x for x in (p.stdout or "").splitlines() if x.strip()]

    def max_id(self) -> int:
        rows = self._q("SELECT coalesce(max(id), 0) FROM ai_usage_logs")
        return int(rows[0].strip())

    def rows_after(self, after: int) -> list[dict[str, Any]]:
        out = []
        for line in self._q("SELECT id, coalesce(user_id::text, ''), coalesce(credits_charged, 0), coalesce(cost_usd, 0) "
                            f"FROM ai_usage_logs WHERE id > {int(after)} ORDER BY id"):
            i, uid, cr, usd = (line.split("|") + ["", "", "", ""])[:4]
            out.append({"id": int(i), "user_id": int(uid) if uid.strip().isdigit() else None,
                        "credits": float(cr or 0), "cost_usd": float(usd or 0)})
        return out


def _kill(p: subprocess.Popen | None) -> None:
    if p is None or p.poll() is not None:
        return
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        p.kill()
    try:
        p.wait(10)
    except subprocess.TimeoutExpired:
        pass


def spawn(argv: list[str], accounts: list[int], repo: str, opt: dict[str, Any], log_path: str,
          timeout: float) -> dict[str, Any]:
    """Run the probe from ``repo``; a probe account's cookie comes from ``ux_mint.py`` on a pipe (via the vault).
    A probe under the vault (``validate`` put it first) also gets ``NEUROGEN_SKIP_EVENTLET_MONKEYPATCH=1``.
    Each process gets its own group, and both are killed at the limit. ``{"code": int|None, "timed_out": bool}``."""
    env = dict(os.environ, PYTHONPATH="tests/browser")
    if argv and argv[0] == opt["vault"]:
        env["NEUROGEN_SKIP_EVENTLET_MONKEYPATCH"] = "1"
    with open(log_path, "ab") as log:
        minter = None
        stdin: Any = subprocess.DEVNULL
        if accounts:
            minter = subprocess.Popen([opt["vault"], opt["python"], opt["mint"], *map(str, accounts)], cwd=repo,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                                      start_new_session=True)
            stdin = minter.stdout
        probe = subprocess.Popen(argv, cwd=repo, stdin=stdin, stdout=log, stderr=subprocess.STDOUT, env=env,
                                 start_new_session=True)
        if minter is not None and minter.stdout is not None:
            minter.stdout.close()  # the probe holds the read end
        try:
            code: int | None = probe.wait(timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            _kill(probe)
            code, timed_out = None, True
        finally:
            if minter is not None:
                try:
                    minter.wait(10)
                except subprocess.TimeoutExpired:
                    _kill(minter)
    return {"code": code, "timed_out": timed_out}


# --- one probe -----------------------------------------------------------------------------------------------------


def log_paths(opt: dict[str, Any], module: str, ident: str, now: float) -> tuple[str, str]:
    """(the log file, the probe's {out} dir), both under ``log_root/<date>/`` (root-only)."""
    day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    base = Path(str(opt["log_root"])) / day
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", f"{module}-{ident}")
    out = base / stem
    out.mkdir(exist_ok=True, mode=0o700)
    log = base / f"{stem}.log"
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.close(fd)
    return str(log), str(out)


def tail(path: str, n: int = TAIL_LINES, width: int = 300) -> list[str]:
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return []
    return [x[:width] for x in lines[-n:]]


def judge(code: int | None, timed_out: bool, before: int, rows: list[dict[str, Any]], probe_ids: set[int],
          timeout_s: float) -> dict[str, Any]:
    """PASS = exit 0, and no new usage row on a probe account (rows on other accounts are other users' work)."""
    mine = [r for r in rows if r.get("user_id") in probe_ids]
    usage = ""
    if mine:
        cr = sum(float(r.get("credits") or 0) for r in mine)
        usd = sum(float(r.get("cost_usd") or 0) for r in mine)
        who = ", ".join(sorted({str(r["user_id"]) for r in mine}))
        usage = f"usage: {len(mine)} rows on probe account {who}, {cr:g} cr (${usd:.4f})"
    if timed_out:
        why = f"timed out after {timeout_s:g} s"
    elif code != 0:
        why = f"exit {code}"
    else:
        why = ""
    why = " · ".join(x for x in (why, usage) if x)
    after = max([before, *[int(r["id"]) for r in rows]])
    seen = (f"ai_usage_logs max {before} unchanged" if not rows
            else f"ai_usage_logs max {before}→{after}, {len(rows)} new rows, none on a probe account (user_id)"
            if not mine else f"ai_usage_logs max {before}→{after}")
    return {"verdict": "fail" if why else "pass", "why": why, "usage": seen, "probe_rows": mine}


def run_one(cmd: Any, account: Any, *, module: str, ident: str, repo: str, opt: dict[str, Any], now: float,
            usage: Any, guards: Callable[[], list[str]], spawn_fn: Callable[..., dict[str, Any]] | None = None
            ) -> dict[str, Any]:
    """One probe under the guards. ``{"verdict": pass|fail|skipped, "why", "usage", "log", "tail", "cmd"}``."""
    res: dict[str, Any] = {"cmd": str(cmd or "").strip(), "log": "", "tail": [], "usage": ""}
    try:
        checked = validate(cmd, account, repo, opt)
    except ValueError as e:
        return {**res, "verdict": "fail", "why": f"refused: {e}"}
    waits = guards()
    if waits:
        return {**res, "verdict": "skipped", "why": "; ".join(waits)}
    walk = take_lock(str(opt["walk_lock"])) if checked["chrome"] else None
    if checked["chrome"] and walk is None:
        return {**res, "verdict": "skipped", "why": f"the browser walkers' lock {opt['walk_lock']} is held"}
    try:
        try:
            before = usage.max_id()
        except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
            return {**res, "verdict": "skipped", "why": f"ai_usage_logs unreadable before the probe ({type(e).__name__})"}
        log, out = log_paths(opt, module, ident, now)
        argv = [out if a == OUT else a for a in checked["argv"]]
        with open(log, "a") as f:
            f.write(f"# {datetime.fromtimestamp(time.time()).isoformat(timespec='seconds')} proof_cmd: {' '.join(argv)}"
                    f"{' (cookie: ' + ' '.join(map(str, checked['accounts'])) + ')' if checked['accounts'] else ''}\n")
        ran = (spawn_fn or spawn)(argv, checked["accounts"], repo, opt, log, float(opt["timeout_s"]))
        try:
            rows = usage.rows_after(before)
        except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
            return {**res, "log": log, "tail": tail(log), "verdict": "fail",
                    "why": f"ai_usage_logs unreadable after the probe ({type(e).__name__}): cost unproven"}
        got = judge(ran.get("code"), bool(ran.get("timed_out")), before, rows, {int(a) for a in opt["accounts"]},
                    float(opt["timeout_s"]))
        return {**res, **got, "log": log, "tail": tail(log) if got["verdict"] != "pass" else []}
    finally:
        if walk is not None:
            walk.close()
