#!/usr/bin/env python3
"""CC112 (2026-12-06): on the laptop (CC110's role), follow the server's live ``main`` in both clones and copy the five
sandbox inputs, through the CC111 gateway (``git-upload-pack`` and ``fetch-input``). Python 3.9.

Repos: remote ``server`` = ``<host.server_ssh>:<server path>`` (added if missing, never changed), ``git fetch server
main:refs/remotes/server/main``, then ``git merge --ff-only refs/remotes/server/main``: the only way ``main`` is
written. A clone with local commits on ``main``, a dirty checkout or another branch checked out is reported and left
alone. Inputs: fetched when the server's ``(size, mtime, files)`` differs from the last copy's or the local copy is
missing; written atomically with the server's mtime; axe's SHA-512 must match ``AXE_SHA512`` of the local
NeuroGenServer clone's ``tests/browser/ux_walk.py``.

Config (tracker config, all optional): ``host.server_ssh``, ``host.sync.clones`` (server path → local path; default
the same paths), ``host.sync.inputs_dir`` (default ``/var/lib/neurogen-test``). State: ``<tracker>/sync-state.json``.

Exit 0 (``sync: up to date`` or one line per change), 1 (an item refused or failed), 3 (server unreachable: nothing
synced), 4 (not a laptop), 2 (a bad host marker)."""
from __future__ import annotations

import base64
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import cc_proxy
import cc_remote  # puts the hooks' utils on sys.path
import host_role
from session_tracker import load_config, tracker_dir

INPUTS_DIR = "/var/lib/neurogen-test"
UX_WALK = "tests/browser/ux_walk.py"
AXE_PIN = re.compile(r"^AXE_SHA512 = '([^']+)'", re.MULTILINE)
STATE = "sync-state.json"


class Refusal(Exception):
    """One item left alone: the line after ``sync: <item>: ``."""


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def git(clone: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(clone), *args], capture_output=True, text=True, env=env)


def _last(text: str | bytes, rc: int) -> str:
    text = text.decode("utf-8", "replace") if isinstance(text, bytes) else text
    lines = [x.strip() for x in (text or "").splitlines() if x.strip()]
    return lines[-1][:200] if lines else f"exit {rc}"


def sync_repo(cfg: dict[str, Any], server_path: str, clone: Path) -> tuple[str, str]:
    """(head, change line or ""); raises Refusal."""
    if git(clone, "remote", "get-url", "server").returncode != 0:
        r = git(clone, "remote", "add", "server", f"{cc_proxy.server_ssh(cfg)}:{server_path}")
        if r.returncode != 0:
            raise Refusal(f"remote add failed: {_last(r.stderr, r.returncode)}")
    ssh = os.environ.get("CC_SSH_BIN") or "ssh"
    env = {**os.environ, "GIT_SSH_COMMAND": f"{ssh} -o BatchMode=yes -o ConnectTimeout=10"}
    r = git(clone, "fetch", "-q", "server", "main:refs/remotes/server/main", env=env)
    if r.returncode != 0:
        raise Refusal(f"fetch failed: {_last(r.stderr, r.returncode)}")
    r = git(clone, "rev-list", "--count", "refs/remotes/server/main..refs/heads/main")
    if r.returncode != 0:
        raise Refusal(f"no local main: {_last(r.stderr, r.returncode)}")
    if int(r.stdout) > 0:
        raise Refusal(f"local main has {int(r.stdout)} commits not on the server")
    branch = git(clone, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip() or "a detached HEAD"
    if branch != "main":
        raise Refusal(f"checkout is on {branch}, not main: left alone")
    dirty = git(clone, "status", "--porcelain", "-uno").stdout.splitlines()
    if dirty:
        raise Refusal(f"checkout of main is dirty ({len(dirty)} files): left alone")
    old = git(clone, "rev-parse", "refs/heads/main").stdout.strip()
    new = git(clone, "rev-parse", "refs/remotes/server/main").stdout.strip()
    if old == new:
        return new, ""
    n = git(clone, "rev-list", "--count", f"{old}..{new}").stdout.strip()
    r = git(clone, "merge", "-q", "--ff-only", "refs/remotes/server/main")
    if r.returncode != 0:
        raise Refusal(f"fast-forward failed: {_last(r.stderr, r.returncode)}")
    return new, f"main {old[:7]} → {new[:7]} ({n} commits)"


def unpack(data: bytes, dest: Path) -> tuple[int, int]:
    """A dir input's tar into ``dest`` (new): (files, bytes). Every member is checked first: a regular file with a
    relative path and no ``..`` (no ``filter=`` on 3.9)."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r") as tar:
        members = tar.getmembers()
        for m in members:
            if not m.isreg() or m.name.startswith("/") or ".." in Path(m.name).parts:
                raise ValueError(f"unsafe tar member {m.name[:80]!r}")
        dest.mkdir(parents=True)
        for m in members:
            out = dest / m.name
            out.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(m) as src, open(out, "wb") as f:
                shutil.copyfileobj(src, f)
            os.utime(out, (m.mtime, m.mtime))
    return len(members), sum(m.size for m in members)


def axe_pin(clones: dict[str, str]) -> str | None:
    for local in clones.values():
        p = Path(local) / UX_WALK
        if p.is_file():
            got = AXE_PIN.search(p.read_text(encoding="utf-8"))
            return got.group(1) if got else None
    return None


def copy_input(cfg: dict[str, Any], name: str, srv: dict[str, Any], target: Path, pin: str | None) -> str:
    """Fetch one input and swap it in; the change line. Raises Refusal (the old copy stays)."""
    r = cc_proxy.ssh(cfg, ["fetch-input", name], capture=True)
    if r.returncode != 0:
        raise Refusal(f"fetch failed: {_last(r.stderr, r.returncode)}")
    data = r.stdout
    target.parent.mkdir(parents=True, exist_ok=True)
    if srv["kind"] == "dir":
        tmp = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
        try:
            files, size = unpack(data, tmp / "new")
            if (files, size) != (srv["files"], srv["size"]):
                raise Refusal(f"got {files} files, {size} bytes of {srv['files']}, {srv['size']}: kept the old copy")
            if target.exists():
                os.rename(target, tmp / "old")
            os.rename(tmp / "new", target)
        except (ValueError, tarfile.TarError) as e:
            raise Refusal(f"{e}: kept the old copy") from None
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return f"copied ({files} files, {size} bytes)"
    if len(data) != srv["size"]:
        raise Refusal(f"got {len(data)} bytes of {srv['size']}: kept the old copy")
    if name == "axe" and base64.b64encode(hashlib.sha512(data).digest()).decode() != pin:
        raise Refusal("SHA-512 mismatch: kept the old copy")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    os.utime(target, (srv["mtime"], srv["mtime"]))
    return f"copied ({len(data)} bytes)"


def same(a: Any, b: dict[str, Any]) -> bool:
    return isinstance(a, dict) and all(a.get(k) == b.get(k) for k in ("size", "mtime", "files"))


def write_state(path: Path, state: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=1) + "\n")
    os.replace(tmp, path)


def sync(cfg: dict[str, Any], tracker: Path) -> int:
    host = cfg.get("host") if isinstance(cfg.get("host"), dict) else {}
    opts = host.get("sync") if isinstance(host.get("sync"), dict) else {}
    clones = opts.get("clones") if isinstance(opts.get("clones"), dict) else {r: r for r in cc_remote.REPOS}
    inputs_dir = Path(opts.get("inputs_dir") or INPUTS_DIR)
    path = tracker / STATE
    try:
        old = json.loads(path.read_text())
        old = old if isinstance(old, dict) else {}
    except (OSError, ValueError):
        old = {}
    old_items = old.get("items") if isinstance(old.get("items"), dict) else {}
    state = {**old, "last_run": now_iso(), "items": old_items}
    items, lines = {}, []

    def done(key: str, label: str, ok: bool, detail: str, changed: bool = False, **extra: Any) -> None:
        items[key] = {"ok": ok, "at": now_iso(), **extra, "detail": detail}
        if changed or not ok:
            lines.append(f"sync: {label}: {detail}")

    try:
        stats = {}
        for name in cc_remote.INPUTS:  # first: an unreachable server stops the run before anything changes
            r = cc_proxy.ssh(cfg, ["fetch-input", "--stat", name], capture=True)
            stats[name] = json.loads(r.stdout) if r.returncode == 0 else _last(r.stderr, r.returncode)
    except cc_proxy.Unreachable as e:
        write_state(path, state)
        print(f"server unreachable: nothing synced ({cc_proxy.server_ssh(cfg)}: {e})", file=sys.stderr)
        return cc_proxy.UNREACHABLE_RC
    state["items"] = items
    for server_path, local in clones.items():
        try:
            head, line = sync_repo(cfg, server_path, Path(local))
            done(f"repo:{local}", local, True, line or "up to date", bool(line), head=head)
        except Refusal as e:
            head = git(Path(local), "rev-parse", "refs/heads/main").stdout.strip()
            done(f"repo:{local}", local, False, str(e), head=head)
    pin = axe_pin(clones)
    for name, srv in stats.items():
        key, label, target = f"input:{name}", f"input {name}", inputs_dir / cc_remote.INPUTS[name]
        prev = (old_items.get(key) or {}).get("server")
        if isinstance(srv, str):
            done(key, label, False, f"stat failed: {srv}", server=prev)
        elif same(prev, srv) and target.exists():
            done(key, label, True, "up to date", server=prev)
        else:
            try:
                done(key, label, True, copy_input(cfg, name, srv, target, pin), True, server=srv)
            except Refusal as e:
                done(key, label, False, str(e), server=prev)
            except cc_proxy.Unreachable as e:
                done(key, label, False, f"server unreachable: {e}", server=prev)
    if all(i.get("ok") for i in items.values()):
        state["last_good"] = state["last_run"]
    write_state(path, state)
    print("\n".join(lines) or "sync: up to date")
    return 0 if all(i.get("ok") for i in items.values()) else 1


def main() -> int:
    try:
        role = host_role.host_role()
    except ValueError as e:
        print(f"host: {e}", file=sys.stderr)
        return 2
    if role != "laptop":
        print(f"host: {role}: laptop_sync runs on the laptop only", file=sys.stderr)
        return host_role.REFUSED_RC
    tracker = tracker_dir()
    tracker.mkdir(parents=True, exist_ok=True)
    with open(tracker / "sync.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("sync: another sync is running")
            return 0
        return sync(load_config(), tracker)


if __name__ == "__main__":
    sys.exit(main())
