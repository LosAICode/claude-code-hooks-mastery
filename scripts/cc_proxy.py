"""CC111 (2026-12-05): on a laptop (CC110's role), ``command_center.py`` sends the commands that write prompt state, and
the views of it, to the server's gateway (``cc_remote.py``) over ``ssh -o BatchMode=yes <host.server_ssh>``. A write,
or any call from a session, sends a heartbeat first (this laptop's live sessions); a write uploads its file arguments (``set --tests/--red``,
``ask --file``); the server's output and exit code come back as they are. When the server cannot be reached nothing is
written anywhere: ``server unreachable: claim not made`` (exit 3).

``CC_SSH_BIN`` replaces ``ssh`` (a command line; the tests name a stub)."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import cc_remote

FORWARDED = cc_remote.WRITE + cc_remote.READ
DEFAULT_SERVER = "ng-server"
UNREACHABLE_RC = 3
SSH_DOWN = 255


class Unreachable(Exception):
    pass


def server_ssh(cfg: dict[str, Any]) -> str:
    host = cfg.get("host") if isinstance(cfg.get("host"), dict) else {}
    return str(host.get("server_ssh") or DEFAULT_SERVER)


def ssh(cfg: dict[str, Any], words: list[str], data: bytes | None = None,
        capture: bool = False, timeout: float | None = None) -> subprocess.CompletedProcess:
    """``timeout`` (CC116): a call that runs longer counts as unreachable (the conductor tick holds its lock)."""
    cmd = [*shlex.split(os.environ.get("CC_SSH_BIN") or "ssh"), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
           server_ssh(cfg), shlex.join(words)]
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        r = subprocess.run(cmd, input=data, stdin=None if data is not None else subprocess.DEVNULL,
                           capture_output=capture, timeout=timeout)
    except OSError as e:
        raise Unreachable(str(e)) from None
    except subprocess.TimeoutExpired:
        raise Unreachable(f"no answer in {timeout:.0f} s") from None
    if r.returncode == SSH_DOWN:
        if capture and r.stderr:
            sys.stderr.write(r.stderr.decode("utf-8", "replace"))
        raise Unreachable("ssh exit 255")
    return r


def heartbeat_payload(now: float) -> dict[str, Any]:
    import prompt_center as pc
    from session_tracker import tracker_dir

    d = tracker_dir()
    sessions = pc.load_sessions(d) if d.is_dir() else []
    live = pc.live_session_ids(sessions, now)
    return {"sent_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
            "sessions": [{"sid": str(s["session_id"]), "prompt": s.get("prompt_file") or "",
                          "cwd": s.get("last_cwd") or s.get("cwd") or "", "branch": s.get("branch") or "",
                          "last_tool": s.get("last_tool") or "", "last_seen": s.get("last_seen") or ""}
                         for s in sessions if str(s.get("session_id")) in live]}


def send_heartbeat(cfg: dict[str, Any]) -> subprocess.CompletedProcess:
    return ssh(cfg, ["heartbeat"], json.dumps(heartbeat_payload(time.time())).encode(), capture=True)


def _upload_source(path: Path) -> Path:
    """The file to send for a local path: a results dir gives the file ``set --tests`` would read; a run_tests.py
    ``.txt`` with its ``.json`` twin sends the json."""
    if path.is_dir():
        import command_center

        got = command_center.verdict_in_dir(path)
        if isinstance(got, str):
            raise ValueError(f"{path}: {got}")
        return got[1]
    twin = path.with_suffix(".json")
    return twin if path.suffix == ".txt" and twin.is_file() else path


def upload(cfg: dict[str, Any], kind: str, path: Path) -> str:
    src = _upload_source(path)
    r = ssh(cfg, ["upload", kind, src.name], src.read_bytes(), capture=True)
    if r.returncode != 0:
        raise ValueError(r.stderr.decode("utf-8", "replace").strip() or f"upload exit {r.returncode}")
    return r.stdout.decode().strip().splitlines()[-1]


def with_uploads(cfg: dict[str, Any], sub: str, args: list[str]) -> list[str]:
    """``args`` with each local file argument replaced by its uploaded server path."""
    flags = cc_remote.PATH_FLAGS.get(sub, ())
    kinds = {"--tests": "tests", "--red": "red", "--file": "ask"}
    out, i = [], 0
    while i < len(args):
        tok = args[i]
        name, eq, value = tok.partition("=")
        if name in flags and (eq or i + 1 < len(args)):
            value = value if eq else args[i + 1]
            local = Path(value).expanduser()
            if local.exists():
                value = upload(cfg, kinds[name], local)
            out += [f"{name}={value}"]
            i += 1 if eq else 2
            continue
        out.append(tok)
        i += 1
    return out


def sub_and_args(args: argparse.Namespace) -> tuple[str, list[str]]:
    """The subcommand and the words after it, as typed (top-level ``--now`` dropped)."""
    argv = list(args.argv)
    if args.cmd and args.cmd in argv:
        return args.cmd, argv[argv.index(args.cmd) + 1:]
    rest, i = [], 0
    while i < len(argv):  # bare `cc --module x`: the view's flags on the top-level parser
        if argv[i] == "--now":
            i += 2
            continue
        rest.append(argv[i])
        i += 1
    return "view", [a for a in rest if not a.startswith("--now=")]


def main(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    import host_role
    import prompt_ready as pr

    if args.cmd == "heartbeat" and host_role.host_role() != "laptop":
        print("heartbeat: a laptop sends it (this box is the server)", file=sys.stderr)
        return 2
    sub, rest = ("heartbeat", []) if args.cmd == "heartbeat" else sub_and_args(args)
    sid = pr.own_session()
    if not sid:
        own = sorted(pr.own_session_ids())
        sid = own[0] if len(own) == 1 else None
    lost = "claim not made" if sub in ("claim", "run") else "nothing sent"
    try:
        if sub == "heartbeat" or sub in cc_remote.WRITE or sid:  # the gateway takes ids of the newest heartbeat only
            r = send_heartbeat(cfg)
            if r.returncode != 0 or sub == "heartbeat":
                sys.stdout.write(r.stdout.decode("utf-8", "replace"))
                sys.stderr.write(r.stderr.decode("utf-8", "replace"))
                return r.returncode
        if sub == "run" and not sid:
            print("run: this process runs under no Claude Code session: nothing sent", file=sys.stderr)
            return 2
        try:
            rest = with_uploads(cfg, sub, rest)
        except (OSError, ValueError) as e:
            print(f"upload refused: {e}: nothing sent", file=sys.stderr)
            return 2
        words = ["cc", *(["--session", sid] if sid else []), sub, *rest]
        return ssh(cfg, words).returncode
    except Unreachable as e:
        print(f"server unreachable: {lost} ({server_ssh(cfg)}: {e})", file=sys.stderr)
        return UNREACHABLE_RC
