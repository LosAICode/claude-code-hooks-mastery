#!/usr/bin/env python3
"""CC111 (2026-12-05): the laptop's one way into the server. Root's ``authorized_keys`` runs this as the laptop key's
forced command (no shell, no forwarding); it reads ``SSH_ORIGINAL_COMMAND`` and allows only:

    cc [--session <laptop sid>] <claim|run|set|request|ask|view|next|status|prompts|inbox|asks> …
                                  command_center.py here, as the laptop session (``--host laptop``)
    heartbeat                     JSON on stdin: the laptop's live sessions → <tracker>/hosts/laptop.json
    upload <tests|red|ask> <name> stdin → /var/lib/neurogen-ops/laptop-uploads/<date>/<id>-<name>; prints the path
    git-upload-pack '<repo>'      read-only fetch of /opt/neurogenserver or /opt/claude-code-hooks-mastery (CC112)
    fetch-input [--stat] <name>   CC112 (2026-12-06): one sandbox input of /var/lib/neurogen-test, read-only:
                                  schema.sql, refdata.sql, axe, tiktoken-cache, cdn-mirror (a dir comes as a tar of
                                  its regular non-dot files); --stat prints {"name","kind","size","mtime","files"}
    snapshot                      CC115 (2026-12-06): JSON on stdin, the laptop's desk (scripts/desk_bridge.py) →
                                  <tracker>/hosts/laptop-snapshot.json; it is the heartbeat too
    outbox-take [--resend]        CC115: the desk's presses and inbox lines for the laptop, {"items": [...]}
    conduct-pick --slots <1-8>    CC115: the next prompts for the laptop to build, each held for it (builder_host laptop)
    memory-pull [--manifest] [name …]  CC118 (2026-12-06): read-only, the server's memory folder: --manifest prints
                                  {"files": [{name, sha256, size, mtime, mtime_ns}]}; names (at most 200) come as a
                                  tar, ``.manifest.json`` first (scripts/memory_store.py)
    memory-ingest [--index]       CC118: one laptop memory file as JSON on stdin (1 MB cap), or with --index its
                                  MEMORY.md added/removed lines; one JSON reply line (memory_store.ingest)

Anything else is refused with one line (exit 2) and logged to /var/log/cc-remote.log, as every call is.

    cc_remote.py --print-authorized-key <pubkey file>   the exact authorized_keys line for that key
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import uuid
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / ".claude" / "hooks" / "utils"))
CC = HERE / "command_center.py"
REPOS = tuple(p for p in (os.environ.get("CC_REMOTE_REPOS") or "/opt/neurogenserver:/opt/claude-code-hooks-mastery")
              .split(":") if p)  # CC112: the tests' temp repos (sshd passes no client env to a forced command)
INPUTS = {"schema.sql": "schema.sql", "refdata.sql": "refdata.sql", "axe": "cache/axe-4.12.0.min.js",
          "tiktoken-cache": "tiktoken-cache", "cdn-mirror": "cdn-mirror"}  # CC112: name → path under inputs_root()
WRITE = ("claim", "run", "set", "request", "ask")
READ = ("view", "next", "status", "prompts", "inbox", "asks")
DENY_FLAGS = ("--session", "--no-commit", "--board", "--html")  # the sid comes from the gateway; no writes off the books
PATH_FLAGS = {"set": ("--tests", "--red"), "ask": ("--file",)}
UPLOAD_KINDS = ("tests", "red", "ask")
SID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HEARTBEAT_MAX = 64 * 1024
SNAPSHOT_MAX = 256 * 1024
PICK_SLOTS = tuple(str(n) for n in range(1, 9))
UPLOAD_MAX = 8 * 1024 * 1024
KEY_OPTIONS = "no-pty,no-port-forwarding,no-agent-forwarding,no-X11-forwarding"
SESSION_FIELDS = ("prompt", "cwd", "branch", "last_tool", "last_seen")


class Refused(Exception):
    pass


def uploads_root() -> Path:
    return Path(os.environ.get("CC_REMOTE_UPLOADS") or "/var/lib/neurogen-ops/laptop-uploads")


def inputs_root() -> Path:
    return Path(os.environ.get("CC_REMOTE_INPUTS") or "/var/lib/neurogen-test")


def host_cfg() -> dict:
    from session_tracker import load_config

    got = load_config().get("host")
    return got if isinstance(got, dict) else {}


def upload_max() -> int:
    got = host_cfg().get("upload_max_bytes")
    return got if isinstance(got, int) and not isinstance(got, bool) and got > 0 else UPLOAD_MAX


def snapshot_max() -> int:
    got = host_cfg().get("snapshot_max_bytes")
    return got if isinstance(got, int) and not isinstance(got, bool) and got > 0 else SNAPSHOT_MAX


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
    """What the laptop asked for: ("cc", sid|None, [sub, *args]), ("heartbeat",), ("upload", kind, name),
    ("git", repo), ("input", name, stat), ("snapshot",), ("outbox", resend), ("pick", n), ("memory-pull", manifest,
    names) or ("memory-ingest", index). Raises Refused with the one line the laptop is told."""
    if not tokens:
        raise Refused("no shell on this key: it runs cc, heartbeat, snapshot, outbox-take, conduct-pick, upload, "
                      "git-upload-pack, fetch-input, memory-pull and memory-ingest only")
    head, rest = tokens[0], tokens[1:]
    if head == "git-upload-pack":
        if len(rest) == 1 and rest[0].rstrip("/") in REPOS:
            return ("git", rest[0].rstrip("/"))
        raise Refused(f"git-upload-pack {' '.join(rest)[:80]}: only {' and '.join(REPOS)}")
    if head == "fetch-input":
        stat = rest[:1] == ["--stat"]
        names = rest[1:] if stat else rest
        if len(names) == 1 and names[0] in INPUTS:
            return ("input", names[0], stat)
        raise Refused(f"fetch-input {' '.join(rest)[:80]}: only {', '.join(INPUTS)}")
    if head == "heartbeat" and not rest:
        return ("heartbeat",)
    if head == "snapshot" and not rest:  # CC115
        return ("snapshot",)
    if head == "outbox-take" and rest in ([], ["--resend"]):
        return ("outbox", bool(rest))
    if head == "conduct-pick":
        if len(rest) in (2, 3) and rest[0] == "--slots" and rest[1] in PICK_SLOTS and rest[2:] in ([], ["--dry-run"]):
            return ("pick", rest[1], bool(rest[2:]))  # CC116: --dry-run holds nothing
        raise Refused(f"conduct-pick {' '.join(rest)[:80]}: only conduct-pick --slots <1-8> [--dry-run]")
    if head == "memory-pull":  # CC118
        import memory_store

        manifest = rest[:1] == ["--manifest"]
        names = rest[1:] if manifest else rest
        if (not names if manifest else len(names) <= memory_store.PULL_NAMES_MAX
                and all(memory_store.FILE_NAME.fullmatch(n) for n in names)):
            return ("memory-pull", manifest, names)
        raise Refused(f"memory-pull {' '.join(rest)[:80]}: only memory-pull --manifest, or memory-pull <name …> "
                      f"(flat file names, at most {memory_store.PULL_NAMES_MAX})")
    if head == "memory-ingest":  # CC118
        if rest in ([], ["--index"]):
            return ("memory-ingest", bool(rest))
        raise Refused(f"memory-ingest {' '.join(rest)[:80]}: only memory-ingest [--index], the request on stdin")
    if head == "upload" and len(rest) == 2 and rest[0] in UPLOAD_KINDS:
        name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(rest[1]).name).lstrip(".")[:120]
        if name.strip("_"):
            return ("upload", rest[0], name)
        raise Refused("upload: no file name")
    if head != "cc":
        raise Refused(f"{head[:40]}: not offered (cc, heartbeat, snapshot, outbox-take, conduct-pick, upload, "
                      "git-upload-pack, fetch-input, memory-pull, memory-ingest only)")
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


def snapshot() -> int:
    """CC115: the laptop's desk, stored with the server's time (``desk_bridge.store``); it is the heartbeat too."""
    import desk_bridge

    try:
        got = desk_bridge.store(_read_capped(snapshot_max()), datetime.now().timestamp())
    except (Refused, ValueError) as e:
        raise Refused(f"snapshot: {e}") from None
    print(f"snapshot: {len(got['sessions'])} session(s), {len(got['asks'])} ask(s) at {got['received_at']}")
    return 0


def outbox_take(resend: bool) -> int:
    """CC115: the desk's items for the laptop (``desk_bridge.outbox_take``)."""
    import desk_bridge

    d = desk_bridge.desk_dir()
    print(json.dumps({"items": desk_bridge.outbox_take(d, resend) if d else []}))
    return 0


def memory_pull(manifest_only: bool, names: list[str]) -> int:
    """CC118: the server's memory folder, read-only (``memory_store.pull``)."""
    import memory_store

    memory_store.pull(memory_store.memory_dir(), names, manifest_only, sys.stdout.buffer)
    sys.stdout.buffer.flush()
    return 0


def memory_ingest(index: bool) -> int:
    """CC118: one laptop memory file, or its MEMORY.md lines with --index (``memory_store.ingest[_index]``)."""
    import memory_store as ms

    try:
        got = json.loads(_read_capped(ms.REQUEST_MAX) or b"null")
    except Refused as e:
        raise Refused(f"memory-ingest {e}") from None
    except (ValueError, RecursionError):
        raise Refused("memory-ingest: not JSON") from None
    try:
        reply = (ms.ingest_index if index else ms.ingest)(ms.memory_dir(), got)
    except ms.Refused as e:
        raise Refused(f"memory-ingest: {e}") from None
    except OSError as e:  # never a server path in the reply
        raise Refused(f"memory-ingest: the server could not write it ({e.strerror or type(e).__name__})") from None
    print(json.dumps(reply))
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


def input_files(path: Path) -> list[Path]:
    """A dir input's files: regular, no symlinks, no dot names (``cdn-mirror/.lock``), sorted."""
    out = []
    for d, dirs, files in os.walk(path):
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        out += [Path(d) / f for f in files if not f.startswith(".") and not os.path.islink(Path(d) / f)
                and os.path.isfile(Path(d) / f)]
    return sorted(out)


def fetch_input(name: str, stat: bool) -> int:
    path = inputs_root() / INPUTS[name]
    if not path.exists():
        print(f"cc_remote: fetch-input {name}: missing on the server", file=sys.stderr)
        return 1
    if path.is_dir():
        files = input_files(path)
        sts = [f.stat() for f in files]
        info = {"name": name, "kind": "dir", "size": sum(s.st_size for s in sts),
                "mtime": max((s.st_mtime for s in sts), default=0), "files": len(files)}
    else:
        st = path.stat()
        info = {"name": name, "kind": "file", "size": st.st_size, "mtime": st.st_mtime, "files": 1}
    if stat:
        print(json.dumps(info))
        return 0
    if info["kind"] == "file":
        with open(path, "rb") as f:
            shutil.copyfileobj(f, sys.stdout.buffer)
    else:
        with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
            for f in files:
                tar.add(str(f), arcname=str(f.relative_to(path)), recursive=False)
    sys.stdout.buffer.flush()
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
        if what[0] == "snapshot":
            return snapshot()
        if what[0] == "outbox":
            return outbox_take(what[1])
        if what[0] == "pick":
            return forward(None, ["conduct-pick", "--slots", what[1], *(["--dry-run"] if what[2] else [])])
        if what[0] == "upload":
            return upload(what[1], what[2])
        if what[0] == "input":
            return fetch_input(what[1], what[2])
        if what[0] == "memory-pull":
            return memory_pull(what[1], what[2])
        if what[0] == "memory-ingest":
            return memory_ingest(what[1])
        return forward(what[1], what[2])
    except Refused as e:
        log("REFUSE", cmd, str(e))
        print(f"cc_remote: refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
