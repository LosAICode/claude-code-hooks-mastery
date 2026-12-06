#!/usr/bin/env python3
"""CC118 (2026-12-06): on the laptop (CC110's role), sync the memory folder with the server's, through the CC111
gateway (``memory-pull``, ``memory-ingest``; server side ``scripts/memory_store.py``). Python 3.9. The CC116 laptop
tick runs it before the snapshot; until then, by hand or from cron.

The server is the master copy. Push first: each local file whose sha differs from the last pulled manifest is sent with
that sha as its base (new, same, replaced, or a conflict the server keeps as ``<stem>.laptop-<stamp>.md`` and reports).
``MEMORY.md`` is never sent whole: its lines added or removed since the last pull go with ``memory-ingest --index``
(added lines for files with no line are added on the server; removals and rewords are reported, not applied). A
changed ``memory_index_more.md``/``_archive.md`` and a locally deleted file are reported, not applied. A refused or
failed send stops the run before the pull, so laptop work is never overwritten unsent.

Then pull: the files whose sha differs come as one tar per 200 names; every member is checked (flat regular file, its
sha as listed), the local folder is read again (a file a session wrote during the sync is left for the next run), and
each file is written temp → os.replace with the server's mtime, ``MEMORY.md`` last; local files the server no longer has
are removed. Dot entries (the folder's ``.git``) are never touched. Afterwards the folder equals the server's.

Config (tracker config, optional): ``host.server_ssh``, ``host.sync.memory_dir`` (default: the usage config's
``memory_md`` folder). State: ``<tracker>/memory-sync/manifest.json`` (last pulled) and ``base-MEMORY.md``.

Exit 0 (``memory: up to date`` or one line per change), 1 (a file refused or failed; nothing pulled), 3 (server
unreachable: nothing synced), 4 (not a laptop), 2 (a bad host marker)."""
from __future__ import annotations

import base64
import fcntl
import io
import json
import os
import sys
import tarfile
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import cc_proxy
import cc_remote  # noqa: F401  (puts the hooks' utils on sys.path)
import host_role
import memory_store as ms
from session_tracker import load_config, tracker_dir

STATE_DIR = "memory-sync"


class Failed(Exception):
    """The gateway refused or failed: the line after ``memory: ``."""


def _last(data: bytes | str, rc: int) -> str:
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    got = [x.strip() for x in (text or "").splitlines() if x.strip()]
    line = got[-1] if got else f"exit {rc}"
    return line.split("refused: ", 1)[-1][:200]


def fetch_manifest(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    r = cc_proxy.ssh(cfg, ["memory-pull", "--manifest"], capture=True)
    if r.returncode != 0:
        raise Failed(f"manifest failed: {_last(r.stderr, r.returncode)}")
    try:
        return {e["name"]: e for e in json.loads(r.stdout)["files"]}
    except (ValueError, KeyError, TypeError):
        raise Failed("manifest: not the gateway's JSON") from None


def fetch_tar(cfg: dict[str, Any], names: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, bytes]]:
    """The named files (those the server still has), each checked against the tar's own manifest."""
    entries: dict[str, dict[str, Any]] = {}
    files: dict[str, bytes] = {}
    for i in range(0, len(names), ms.PULL_NAMES_MAX):
        batch = names[i:i + ms.PULL_NAMES_MAX]
        r = cc_proxy.ssh(cfg, ["memory-pull", *batch], capture=True)
        if r.returncode != 0:
            raise Failed(f"pull failed: {_last(r.stderr, r.returncode)}")
        try:
            with tarfile.open(fileobj=io.BytesIO(r.stdout), mode="r") as tar:
                members = tar.getmembers()
                if not members or members[0].name != ".manifest.json":
                    raise Failed("pull: the tar does not start with its manifest")
                listed = {e["name"]: e for e in json.loads(tar.extractfile(members[0]).read())["files"]}
                for m in members[1:]:
                    if not m.isreg() or m.name not in batch or m.name not in listed:
                        raise Failed(f"pull: unexpected tar member {m.name[:80]!r}")
                    data = tar.extractfile(m).read()
                    if ms.sha256(data) != listed[m.name]["sha256"]:
                        raise Failed(f"pull: {m.name} does not match its manifest line")
                    files[m.name], entries[m.name] = data, listed[m.name]
        except (tarfile.TarError, ValueError, KeyError, TypeError) as e:
            raise Failed(f"pull: unreadable tar ({e})") from None
    return entries, files


def send(cfg: dict[str, Any], words: list[str], req: dict[str, Any]) -> dict[str, Any]:
    r = cc_proxy.ssh(cfg, words, data=json.dumps(req).encode(), capture=True)
    if r.returncode == 2:
        raise Failed(f"refused: {_last(r.stderr, r.returncode)}")
    if r.returncode != 0:
        raise Failed(f"failed: {_last(r.stderr, r.returncode)}")
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise Failed("failed: the reply is not JSON") from None


def read_local(memdir: Path) -> dict[str, bytes]:
    out = {}
    for n in ms.names(memdir):
        try:
            out[n] = (memdir / n).read_bytes()
        except OSError:
            pass
    return out


def sha_now(path: Path) -> str | None:
    try:
        return ms.sha256(path.read_bytes())
    except FileNotFoundError:
        return None


def write_file(memdir: Path, name: str, data: bytes, mtime_ns: int) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".memsync-", suffix=".tmp", dir=str(memdir))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.utime(tmp, ns=(mtime_ns, mtime_ns))
        os.replace(tmp, str(memdir / name))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_state(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def index_diff(local: bytes, base: bytes) -> tuple[list[str], list[str]]:
    """``MEMORY.md``'s lines added and removed since the last pull (a moved line is no change; blank lines ignored)."""
    cur = ms.lines_of(local.decode("utf-8", "replace"))
    old = ms.lines_of(base.decode("utf-8", "replace"))
    added = [x for x in (Counter(cur) - Counter(old)).elements() if x.strip()]
    removed = [x for x in (Counter(old) - Counter(cur)).elements() if x.strip()]
    return added, removed


def push(cfg: dict[str, Any], local: dict[str, bytes], last: dict[str, Any], server: dict[str, Any],
         base_index: bytes | None, lines: list[str], kept_before: dict[str, str], sdir: Path,
         progress: dict[str, int]) -> tuple[bool, dict[str, str]]:
    """Send what the laptop wrote; (anything changed on the server, names kept here unsent → their sha). Raises
    Failed after printing every file's result, when one was refused or failed.

    No state yet (a first sync, or a lost manifest): a file the server also has, with other bytes, is not sent (there
    is no base to tell who changed it, and every one would be a conflict copy on the server); the laptop's copy is
    saved to ``<tracker>/memory-sync/first-sync/`` before the pull replaces it."""
    changed, failed = False, False
    keep: dict[str, str] = {}
    added: list[str] = []
    removed: list[str] = []
    if "MEMORY.md" in local:
        if base_index is not None:
            added, removed = index_diff(local["MEMORY.md"], base_index)
        elif ms.sha256(local["MEMORY.md"]) != (server.get("MEMORY.md") or {}).get("sha256"):
            lines.append("memory: MEMORY.md: first sync, laptop index lines not sent (no base to compare)")
    own_line = {ms._target(x): x for x in added if ms._entry_line(x) and ms._target(x)}
    for name, data in sorted(local.items()):
        digest = ms.sha256(data)
        prev = (last.get(name) if last else server.get(name)) or {}
        if digest == prev.get("sha256") or digest == (server.get(name) or {}).get("sha256"):
            continue
        if name in ms.INDEX_FILES:
            if name != "MEMORY.md":
                lines.append(f"memory: {name}: changed here, not applied (the server's copy is pulled)")
            continue
        if not ms.NAME.fullmatch(name):
            keep[name] = digest
            if kept_before.get(name) != digest:  # once per change, not every run
                lines.append(f"memory: {name}: not sent (not a memory file name), kept here")
            continue
        if not last and name in server:
            saved = sdir / "first-sync" / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            write_state(saved, data)
            lines.append(f"memory: {name}: first sync, differs from the server: not sent, laptop copy saved as {saved}")
            continue
        req = {"name": name, "base": (last.get(name) or {}).get("sha256"),
               "content_b64": base64.b64encode(data).decode(), "index_line": own_line.get(name)}
        try:
            got = send(cfg, ["memory-ingest"], req)
        except Failed as e:
            failed = True
            lines.append(f"memory: {name}: {e}")
            continue
        result = got.get("result")
        if result in ("new", "replaced"):
            changed = True
            progress["sent"] += 1
            lines.append(f"memory: {name}: sent ({result})")
        elif result == "conflict":
            changed = True
            progress["sent"] += 1
            lines.append(f"memory: {name}: conflict, kept on the server as {got.get('kept_as')}")
        elif result != "same":
            failed = True
            lines.append(f"memory: {name}: failed: the server answered {str(result)[:40]!r}")
    for name in sorted(set(last) - set(local)):
        if name in server:
            lines.append(f"memory: {name}: deleted here, not applied (the server's copy is pulled)")
    if failed:
        raise Failed("nothing pulled: a file was not sent")
    if added or removed:
        try:
            got = send(cfg, ["memory-ingest", "--index"], {"added": added, "removed": removed})
        except Failed as e:
            raise Failed(f"MEMORY.md: {e}; nothing pulled") from None
        if got.get("added"):
            changed = True
            progress["sent"] += 1
            lines.append(f"memory: MEMORY.md: {len(got['added'])} line(s) added on the server")
        lines += [f"memory: MEMORY.md: not applied: {n['line']} ({n['why']})" for n in got.get("not_applied") or []]
        lines += [f"memory: MEMORY.md: {n}" for n in got.get("notes") or []]
    return changed, keep


def sync(cfg: dict[str, Any], tracker: Path) -> int:
    host = cfg.get("host") if isinstance(cfg.get("host"), dict) else {}
    opts = host.get("sync") if isinstance(host.get("sync"), dict) else {}
    memdir = Path(os.path.expanduser(str(opts.get("memory_dir") or ms.memory_dir())))
    sdir = tracker / STATE_DIR
    sdir.mkdir(parents=True, exist_ok=True)
    try:
        saved = json.loads((sdir / "manifest.json").read_text())
        last = {e["name"]: e for e in saved["files"]}
        kept_before = saved.get("kept") if isinstance(saved.get("kept"), dict) else {}
    except (OSError, ValueError, KeyError, TypeError):
        last, kept_before = {}, {}
    try:
        base_index: bytes | None = (sdir / "base-MEMORY.md").read_bytes() if last else None
    except OSError:
        base_index = None
    lines: list[str] = []
    progress = {"sent": 0}
    try:
        server = fetch_manifest(cfg)  # first: an unreachable server stops the run before anything changes
        memdir.mkdir(parents=True, exist_ok=True)
        local = read_local(memdir)
        seen = {n: ms.sha256(b) for n, b in local.items()}
        changed, keep = push(cfg, local, last, server, base_index, lines, kept_before, sdir, progress)
        if changed:
            server = fetch_manifest(cfg)
        want = [n for n, e in server.items() if n not in keep and seen.get(n) != e["sha256"]]
        entries, files = fetch_tar(cfg, want) if want else ({}, {})
    except cc_proxy.Unreachable as e:
        print("\n".join(lines), end="\n" if lines else "")
        what = (f"{progress['sent']} sent before it, nothing pulled" if progress["sent"] else "nothing synced")
        print(f"memory: server unreachable: {what} ({cc_proxy.server_ssh(cfg)}: {e})", file=sys.stderr)
        return cc_proxy.UNREACHABLE_RC
    except Failed as e:
        print("\n".join(lines + [f"memory: {e}"]))
        return 1
    final = {**server, **entries}
    written = removed = 0
    for name in sorted(files, key=lambda n: n == "MEMORY.md"):
        if sha_now(memdir / name) != seen.get(name):  # a session wrote it during the sync: next run pushes it
            lines.append(f"memory: {name}: written here during the sync, pulled next run")
            final.pop(name, None)
            if name in last:
                final[name] = last[name]
            continue
        write_file(memdir, name, files[name], int(entries[name]["mtime_ns"]))
        written += 1
    for name in set(want) - set(files):  # gone from the server between the manifest and the tar
        final.pop(name, None)
    for name in sorted(set(seen) - set(server) - set(keep)):
        if sha_now(memdir / name) != seen[name]:
            lines.append(f"memory: {name}: written here during the sync, pulled next run")
            continue
        (memdir / name).unlink()
        removed += 1
    for name, e in server.items():  # same bytes, other mtime (a file this laptop sent): the server's mtime
        p = memdir / name
        if name not in files and seen.get(name) == e["sha256"] and p.is_file():
            if p.stat().st_mtime_ns != int(e["mtime_ns"]):
                os.utime(p, ns=(int(e["mtime_ns"]), int(e["mtime_ns"])))
    if written or removed:
        lines.append(f"memory: pulled {written} file{'' if written == 1 else 's'}, removed {removed}")
    write_state(sdir / "manifest.json", (json.dumps({"files": sorted(final.values(), key=lambda e: e["name"]),
                                                      "kept": keep}) + "\n").encode())
    idx, pulled = memdir / "MEMORY.md", final.get("MEMORY.md")
    if pulled and sha_now(idx) == pulled["sha256"]:  # the base moves only when the index is the server's
        write_state(sdir / "base-MEMORY.md", idx.read_bytes())
    print("\n".join(lines) or "memory: up to date")
    return 0


def main() -> int:
    try:
        role = host_role.host_role()
    except ValueError as e:
        print(f"host: {e}", file=sys.stderr)
        return 2
    if role != "laptop":
        print(f"host: {role}: memory_sync runs on the laptop only", file=sys.stderr)
        return host_role.REFUSED_RC
    tracker = tracker_dir()
    tracker.mkdir(parents=True, exist_ok=True)
    with open(tracker / "memory-sync.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("memory: another sync is running")
            return 0
        return sync(load_config(), tracker)


if __name__ == "__main__":
    sys.exit(main())
