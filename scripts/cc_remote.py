#!/usr/bin/env python3
"""CC111 (2026-12-05): the laptop's one way into the server. Root's ``authorized_keys`` runs this as the laptop key's
forced command (no shell, no forwarding); it reads ``SSH_ORIGINAL_COMMAND`` and allows only:

    cc [--session <laptop sid>] <claim|run|set|request|ask|view|next|status|prompts|inbox|asks> …
                                  command_center.py here, as the laptop session (``--host laptop``)
    heartbeat                     JSON on stdin: the laptop's live sessions → <tracker>/hosts/laptop.json
    upload <tests|red|ask> <name> stdin → /var/lib/neurogen-ops/laptop-uploads/<date>/<id>-<name>; prints the path
    git-upload-pack '<repo>'      read-only fetch of /opt/neurogenserver or /opt/claude-code-hooks-mastery (CC112)

Anything else is refused with one line (exit 2) and logged to /var/log/cc-remote.log, as every call is.

    cc_remote.py --print-authorized-key <pubkey file>   the exact authorized_keys line for that key
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / ".claude" / "hooks" / "utils"))
CC = HERE / "command_center.py"
REPOS = ("/opt/neurogenserver", "/opt/claude-code-hooks-mastery")
WRITE = ("claim", "run", "set", "request", "ask")
READ = ("view", "next", "status", "prompts", "inbox", "asks")
DENY_FLAGS = ("--session", "--no-commit", "--board", "--html")  # the sid comes from the gateway; no writes off the books
PATH_FLAGS = {"set": ("--tests", "--red"), "ask": ("--file",)}
UPLOAD_KINDS = ("tests", "red", "ask")
SID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HEARTBEAT_MAX = 64 * 1024
UPLOAD_MAX = 8 * 1024 * 1024
KEY_OPTIONS = "no-pty,no-port-forwarding,no-agent-forwarding,no-X11-forwarding"
SESSION_FIELDS = ("prompt", "cwd", "branch", "last_tool", "last_seen")


class Refused(Exception):
    pass


def uploads_root() -> Path:
    return Path(os.environ.get("CC_REMOTE_UPLOADS") or "/var/lib/neurogen-ops/laptop-uploads")


def host_cfg() -> dict:
    from session_tracker import load_config

    got = load_config().get("host")
    return got if isinstance(got, dict) else {}


def upload_max() -> int:
    got = host_cfg().get("upload_max_bytes")
    return got if isinstance(got, int) and not isinstance(got, bool) and got > 0 else UPLOAD_MAX


def log(verdict: str, cmd: str, why: str = "") -> None:
    peer = (os.environ.get("SSH_CONNECTION") or "-").split(" ")[0]
    line = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {peer} {verdict} {cmd[:300]!r}"
    try:
        with open(os.environ.get("CC_REMOTE_LOG") or "/var/log/cc-remote.log", "a", encoding="utf-8") as f:
            f.write(line + (f" {why}" if why else "") + "\n")
    except OSError:
        pass


def _options(sub: str) -> set[str]:
    """The option strings ``command_center.py <sub>`` takes (exact: argparse would accept abbreviations)."""
    import command_center

    _, subs = command_center.build_parser()
    return {o for a in subs[sub]._actions for o in a.option_strings}


def _inside_uploads(value: str) -> bool:
    try:
        Path(value).resolve().relative_to(uploads_root().resolve())
        return True
    except (ValueError, OSError):
        return False


def _check_cc(sub: str, args: list[str]) -> None:
    allowed = _options(sub) - set(DENY_FLAGS)
    paths = PATH_FLAGS.get(sub, ())
    for i, tok in enumerate(args):
        if not tok.startswith("-") or tok == "-":
            continue
        name, eq, value = tok.partition("=")
        if name not in allowed:
            raise Refused(f"cc {sub} {name}: not offered over the gateway (exact option names only)")
        if name in paths:
            value = value if eq else (args[i + 1] if i + 1 < len(args) else "")
            try:
                exists = os.path.lexists(value)
            except (OSError, ValueError):
                exists = False
            if exists and not _inside_uploads(value):
                raise Refused(f"cc {sub} {name} {value[:80]}: a server path outside the uploads (upload it first)")


def _heartbeat_sids() -> set[str]:
    import prompt_center as pc

    hb = pc.laptop_heartbeat() or {}
    return {str(s.get("sid")) for s in hb.get("sessions") or [] if isinstance(s, dict)}


def classify(tokens: list[str]) -> tuple:
    """What the laptop asked for: ("cc", sid|None, [sub, *args]), ("heartbeat",), ("upload", kind, name) or
    ("git", repo). Raises Refused with the one line the laptop is told."""
    if not tokens:
        raise Refused("no shell on this key: it runs cc, heartbeat, upload and git-upload-pack only")
    head, rest = tokens[0], tokens[1:]
    if head == "git-upload-pack":
        if len(rest) == 1 and rest[0].rstrip("/") in REPOS:
            return ("git", rest[0].rstrip("/"))
        raise Refused(f"git-upload-pack {' '.join(rest)[:80]}: only {' and '.join(REPOS)}")
    if head == "heartbeat" and not rest:
        return ("heartbeat",)
    if head == "upload" and len(rest) == 2 and rest[0] in UPLOAD_KINDS:
        name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(rest[1]).name).lstrip(".")[:120]
        if name.strip("_"):
            return ("upload", rest[0], name)
        raise Refused("upload: no file name")
    if head != "cc":
        raise Refused(f"{head[:40]}: not offered (cc, heartbeat, upload, git-upload-pack only)")
    sid = None
    if rest[:1] == ["--session"]:
        if len(rest) < 2 or not SID.fullmatch(rest[1]):
            raise Refused("cc --session: a laptop session id (uuid) is required after it")
        sid, rest = rest[1], rest[2:]
        if sid not in _heartbeat_sids():  # never a server session's id: only what the laptop reported as its own
            raise Refused(f"cc --session {sid[:8]}: not a session of the newest laptop heartbeat (send one first)")
    sub, args = (rest[0], rest[1:]) if rest else ("view", [])
    if sub not in WRITE + READ:
        raise Refused(f"cc {sub[:40]}: runs on the server's own sessions only, not over the gateway")
    if sub == "run" and not sid:
        raise Refused("cc run: needs --session <laptop sid> before it")
    _check_cc(sub, args)
    return ("cc", sid, [sub, *args])


def forward(sid: str | None, argv: list[str]) -> int:
    env = {**os.environ, "CC_REMOTE_GATEWAY": "1"}
    for key in ("CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
        env.pop(key, None)
        if sid:
            env[key] = sid
    return subprocess.run([sys.executable, str(CC), "--host", "laptop", *argv], env=env).returncode


def _read_capped(cap: int) -> bytes:
    data = sys.stdin.buffer.read(cap + 1)
    if len(data) > cap:
        raise Refused(f"over {cap} bytes")
    return data


def heartbeat() -> int:
    try:
        got = json.loads(_read_capped(HEARTBEAT_MAX) or b"null")
    except Refused as e:
        raise Refused(f"heartbeat {e}") from None
    except ValueError:
        raise Refused("heartbeat: not JSON") from None
    if not isinstance(got, dict) or not isinstance(got.get("sessions", []), list):
        raise Refused("heartbeat: want {\"sessions\": [...]}")
    from session_tracker import tracker_dir

    server_own = {p.stem for p in tracker_dir().glob("*.json")}  # a server session's id is never the laptop's
    sessions = [{"sid": s["sid"], **{k: str(s.get(k) or "")[:300] for k in SESSION_FIELDS}}
                for s in got.get("sessions") or [] if isinstance(s, dict)
                and SID.fullmatch(str(s.get("sid") or "")) and s["sid"] not in server_own]

    out = {"received_at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "sent_at": str(got.get("sent_at") or "")[:40], "sessions": sessions}
    path = tracker_dir() / "hosts" / "laptop.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".laptop.json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(out, indent=1) + "\n")
    os.replace(tmp, path)
    print(f"heartbeat: {len(sessions)} laptop session(s) at {out['received_at']}")
    return 0


def upload(kind: str, name: str) -> int:
    cap = upload_max()
    d = uploads_root() / datetime.now().strftime("%Y-%m-%d")
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = d / f"{uuid.uuid4().hex[:8]}-{name}"
    total = 0
    with open(path, "wb") as f:
        while chunk := sys.stdin.buffer.read(65536):
            total += len(chunk)
            if total > cap:
                f.close()
                path.unlink(missing_ok=True)
                raise Refused(f"upload {kind} {name}: over {cap} bytes")
            f.write(chunk)
    print(path)
    return 0


def authorized_key(pubkey: Path) -> str:
    key = pubkey.read_text().strip()
    if not re.fullmatch(r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-\S+|sk-\S+) [A-Za-z0-9+/=]+( \S.*)?", key):
        raise ValueError(f"{pubkey}: not one public key line (ssh-ed25519 AAAA… comment)")
    return f'command="{sys.executable} {Path(__file__).resolve()}",{KEY_OPTIONS} {key}'


def main(argv: list[str]) -> int:
    if argv[:1] == ["--print-authorized-key"] and len(argv) == 2:
        try:
            print(authorized_key(Path(argv[1])))
            return 0
        except (OSError, ValueError) as e:
            print(f"cc_remote: {e}", file=sys.stderr)
            return 2
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    cmd = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    try:
        try:
            tokens = shlex.split(cmd)
        except ValueError as e:
            raise Refused(f"cannot read the command: {e}") from None
        what = classify(tokens)
        log("ALLOW", cmd)
        if what[0] == "git":
            sys.stdout.flush()
            os.execvp("git-upload-pack", ["git-upload-pack", what[1]])
        if what[0] == "heartbeat":
            return heartbeat()
        if what[0] == "upload":
            return upload(what[1], what[2])
        return forward(what[1], what[2])
    except Refused as e:
        log("REFUSE", cmd, str(e))
        print(f"cc_remote: refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
