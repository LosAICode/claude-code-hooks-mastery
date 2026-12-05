#!/usr/bin/env python3
"""CCLOAD (2026-11-21): a slot gate so sessions share the 4 cores and 7 GB without starving production.

Heavy work (tests, the sandbox, builds) takes one of N flock slots per class, waits while none is free or memory is
short, and runs at low priority (nice 10, idle I/O, a systemd scope in user.slice with CPUWeight=50 and a MemoryMax;
never system.slice, where production runs).

    slots.py run --class test|sandbox|build [--wait SECONDS] -- <cmd...>
    slots.py status      holders, the queue (each waiter and why), load, memory pressure, swap
    slots.py free        free test slots (cap parallel builders/subagents at this)

Slots: test 2, sandbox 1, build 1 (the server's; the tracker config's `host` block sets another box's, CC110).
The sandbox slot IS /run/lock/neurogen-wave-sandbox.lock, so old `flock` callers still exclude. A flock dies with its
holder, so a crash frees the slot. Nested use is a no-op: a child of a slot holder inherits NEUROGEN_SLOT_HELD and takes
nothing more (the sandbox's inner run_tests.py).
"""
import argparse
import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time

CLASSES = {"test": 2, "sandbox": 1, "build": 1}
MEMORY_MAX = {"test": "2G", "sandbox": "3G", "build": "2G"}
MIN_AVAILABLE_KB = int(1.5 * 1024 * 1024)
MAX_PSI_AVG10 = 20.0
TIMEOUT_RC = 75  # as affected_tests.py's LOCK_TIMEOUT_RC (flock -E)
HELD_ENV = "NEUROGEN_SLOT_HELD"
SCRATCH = "/var/tmp"  # CC80: the sandbox's Postgres + Redis + frozen copy live here (= /tmp, one 12 GB loop disk)
MIN_SCRATCH_FREE = int(1.5e9)
DISK_FULL_RC = 28  # ENOSPC


def _tracker_config():
    """The session tracker config (plain JSON: run_tests.py imports this module too); unreadable = {}."""
    path = os.environ.get("SESSION_TRACKER_CONFIG") or os.path.expanduser("~/.claude/session-tracker/config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def apply_host_config(cfg):
    """CC110: this box's limits from the config's ``host`` block (``slots``, ``memory_max`` per class,
    ``min_available_gb``, ``psi_limit``); a missing or bad value keeps the constant above (the 7 GB server's)."""
    global MIN_AVAILABLE_KB, MAX_PSI_AVG10
    host = cfg.get("host") if isinstance(cfg.get("host"), dict) else {}
    for cls, n in (host.get("slots") if isinstance(host.get("slots"), dict) else {}).items():
        if cls in CLASSES and isinstance(n, int) and not isinstance(n, bool) and n > 0:
            CLASSES[cls] = n
    for cls, size in (host.get("memory_max") if isinstance(host.get("memory_max"), dict) else {}).items():
        if cls in MEMORY_MAX and isinstance(size, str) and size.strip():
            MEMORY_MAX[cls] = size.strip()
    gb = host.get("min_available_gb")
    if isinstance(gb, (int, float)) and not isinstance(gb, bool) and gb > 0:
        MIN_AVAILABLE_KB = int(gb * 1024 * 1024)
    psi = host.get("psi_limit")
    if isinstance(psi, (int, float)) and not isinstance(psi, bool) and psi > 0:
        MAX_PSI_AVG10 = float(psi)


apply_host_config(_tracker_config())


class SlotTimeout(Exception):
    pass


class DiskFull(Exception):
    pass


def scratch_free_bytes():
    return shutil.disk_usage(os.environ.get("NEUROGEN_SLOT_SCRATCH", SCRATCH)).free


def disk_reason():
    """CC80: why a sandbox may not start (waiting frees nothing: the janitor runs at 04:30), or None."""
    free_b = scratch_free_bytes()
    if free_b >= MIN_SCRATCH_FREE:
        return None
    return (f"disk full: {os.environ.get('NEUROGEN_SLOT_SCRATCH', SCRATCH)} has {free_b / 1e9:.2f} GB free "
            f"(< {MIN_SCRATCH_FREE / 1e9:g} GB): a sandbox would die in initdb. Free finished test scratch with "
            "python3 /opt/claude-code-hooks-mastery/scripts/test_scratch_janitor.py --apply, then rerun")


def _lock_dir():
    return os.environ.get("NEUROGEN_SLOT_LOCK_DIR", "/run/lock")


def lock_paths(cls):
    d = _lock_dir()
    if cls == "sandbox":
        return [os.path.join(d, "neurogen-wave-sandbox.lock")]
    return [os.path.join(d, f"neurogen-slot-{cls}-{i}.lock") for i in range(CLASSES[cls])]


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def memory():
    """{'available_kb', 'swap_total_kb', 'swap_free_kb', 'psi_avg10' (None when the kernel has no PSI)}."""
    vals = {}
    for ln in _read(os.environ.get("NEUROGEN_SLOT_MEMINFO", "/proc/meminfo")).splitlines():
        k, _, v = ln.partition(":")
        if v.strip():
            vals[k] = int(v.split()[0])
    psi = None
    for ln in _read(os.environ.get("NEUROGEN_SLOT_PSI", "/proc/pressure/memory")).splitlines():
        if ln.startswith("some "):
            psi = float(dict(p.split("=") for p in ln.split()[1:])["avg10"])
    return {"available_kb": vals.get("MemAvailable"), "swap_total_kb": vals.get("SwapTotal", 0),
            "swap_free_kb": vals.get("SwapFree", 0), "psi_avg10": psi}


def guard_reason():
    """Why heavy work may not start now, or None."""
    m = memory()
    if m["available_kb"] is not None and m["available_kb"] < MIN_AVAILABLE_KB:
        return f"MemAvailable {m['available_kb'] / 1048576:.2f} GB < {MIN_AVAILABLE_KB / 1048576:g} GB"
    if m["psi_avg10"] is not None and m["psi_avg10"] > MAX_PSI_AVG10:
        return f"memory pressure avg10 {m['psi_avg10']:.1f} > {MAX_PSI_AVG10:g}"
    return None


def _try_lock(path):
    fh = open(path, "a+")  # noqa: SIM115 - held for the slot's life
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def free(cls):
    n = 0
    for p in lock_paths(cls):
        fh = _try_lock(p)
        if fh:
            n += 1
            fh.close()
    return n


def _wave_lock_held_here(path):
    """The wave lock is already held by this process or an ancestor (an outer `flock <lock> run_sandboxed_tests.sh`):
    taking it again would wait on ourselves."""
    try:
        out = subprocess.run(["lslocks", "-n", "-o", "PID,PATH"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    holders = {int(p[0]) for p in (ln.split() for ln in out.splitlines()) if len(p) >= 2 and p[-1] == path
               and p[0].isdigit()}
    pid, chain = os.getpid(), set()
    while pid > 1 and len(chain) < 64:
        chain.add(pid)
        try:
            pid = int(_read(f"/proc/{pid}/stat").rsplit(")", 1)[1].split()[1])
        except (ValueError, IndexError):
            break
    return bool(holders & chain)


def _poll():
    return float(os.environ.get("NEUROGEN_SLOT_POLL", "5"))


@contextlib.contextmanager
def _held(cls, take):
    prev = os.environ.get(HELD_ENV)
    fhs = take()
    os.environ[HELD_ENV] = cls
    try:
        yield
    finally:
        for fh in fhs:
            fh.close()
        if prev is None:
            os.environ.pop(HELD_ENV, None)
        else:
            os.environ[HELD_ENV] = prev


def _wait_file(pid):
    return os.path.join(_lock_dir(), f"neurogen-slot-wait-{pid}.lock")


def _queue_entry(fh, classes, why):
    """This waiter's queue entry for `status`: a file it holds a flock on (a crash frees it) naming its classes and
    why it waits. Written and locked under a temp name, then renamed in, so status never sees an unlocked one."""
    line = f"{','.join(classes)}\t{why}\n"
    try:
        if fh is None:
            tmp = os.path.join(_lock_dir(), f"neurogen-slot-wait-{os.getpid()}.tmp")
            fh = open(tmp, "w")  # noqa: SIM115 - held while waiting
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.write(line)
            fh.flush()
            os.replace(tmp, _wait_file(os.getpid()))
            return fh
        fh.seek(0)
        fh.truncate()
        fh.write(line)
        fh.flush()
    except OSError:  # the entry only feeds `status`: waiting goes on without it
        pass
    return fh


def _drop_entry(fh):
    if fh is not None:
        with contextlib.suppress(OSError):
            os.unlink(_wait_file(os.getpid()))
        fh.close()


def _mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:  # its waiter just left
        return 0.0


def waiters():
    """Live waiters, oldest first: [(pid, [classes], why)]. An entry nobody holds (its waiter crashed) is removed."""
    out = []
    try:
        names = [n for n in os.listdir(_lock_dir()) if n.startswith("neurogen-slot-wait-") and n.endswith(".lock")]
    except OSError:
        return out
    for path in sorted((os.path.join(_lock_dir(), n) for n in names), key=_mtime):
        fh = _try_lock(path)
        if fh:  # stale
            with contextlib.suppress(OSError):
                os.unlink(path)
            fh.close()
            continue
        classes, _, why = _read(path).strip().partition("\t")
        pid = os.path.basename(path)[len("neurogen-slot-wait-"):-len(".lock")]
        if classes and pid.isdigit():
            out.append((int(pid), classes.split(","), why))
    return out


def _wait_for(classes, wait, all_slots):
    deadline = None if wait is None else time.time() + wait
    said, entry = None, None
    try:
        while True:
            why = guard_reason()
            got = []
            if why is None:
                for cls in classes:
                    paths = lock_paths(cls)
                    if cls == "sandbox" and _wave_lock_held_here(paths[0]):
                        continue
                    if all_slots:
                        got_cls = [fh for fh in (_try_lock(p) for p in paths) if fh]
                        if len(got_cls) < len(paths):
                            for fh in got_cls:
                                fh.close()
                            got_cls = None
                    else:
                        fh = next((f for f in (_try_lock(p) for p in paths) if f), None)
                        got_cls = [fh] if fh else None
                    if got_cls is None:
                        why = f"all {cls} slots busy"
                        break
                    got += got_cls
            if why is None:
                return got
            for fh in got:
                fh.close()
            if why != said:
                print(f"slots: waiting: {why}", flush=True)
                said = why
                entry = _queue_entry(entry, classes, why)
            if deadline is not None and time.time() >= deadline:
                raise SlotTimeout(why)
            time.sleep(_poll() if deadline is None else max(0.0, min(_poll(), deadline - time.time())))
    finally:
        _drop_entry(entry)


def acquire(cls, wait=None):
    """Hold one slot of ``cls`` for the block (a no-op when this process already holds one)."""
    if os.environ.get(HELD_ENV):
        return contextlib.nullcontext()
    if cls == "sandbox":
        why = disk_reason()
        if why:
            raise DiskFull(why)
    return _held(cls, lambda: _wait_for([cls], wait, False))


def acquire_all(wait=None, classes=None):
    """Every slot of every class in ``classes`` (default all): the night run."""
    if os.environ.get(HELD_ENV):
        return contextlib.nullcontext()
    return _held("all", lambda: _wait_for(list(classes or CLASSES), wait, True))


def _systemd_ok():
    return bool(shutil.which("systemd-run")) and os.geteuid() == 0 and os.path.isdir("/run/systemd/system")


def wrap(cls, cmd):
    low = ["nice", "-n", "10", "ionice", "-c3", *cmd]
    if _systemd_ok():
        # Root's transient scope would land in system.slice, beside production: keep it in the sessions' slice.
        return ["systemd-run", "--scope", "-q", "--slice=user.slice", "-p", "CPUWeight=50",
                "-p", f"MemoryMax={MEMORY_MAX[cls]}", *low]
    return low


def _holders():
    try:
        out = subprocess.run(["lslocks", "-n", "-o", "PID,MODE,PATH"], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [p for p in (ln.split() for ln in out.splitlines()) if len(p) >= 3 and p[0].isdigit()]


def _cmdline(pid, width):
    return _read(f"/proc/{pid}/cmdline").replace(chr(0), " ")[:width].strip()


def status_text():
    rows, locks, queued = [], _holders(), waiters()
    for cls in CLASSES:
        for p in lock_paths(cls):
            on = [r for r in locks if r[-1] == p]
            held = [r[0] for r in on if not r[1].endswith("*")]
            wait = [r[0] for r in on if r[1].endswith("*")]
            who = " ".join(f"{pid} ({_cmdline(pid, 70)})" for pid in held) or ("busy" if free_one(p) == 0 else "free")
            rows.append(f"{cls:8s} {os.path.basename(p):32s} {who}" + (f"  waiting: {len(wait)}" if wait else ""))
        queue = [w for w in queued if cls in w[1]]
        if queue:
            rows.append(f"{cls:8s} queue {len(queue)}: " + ", ".join(
                f"{pid} ({_cmdline(pid, 50)}) [{why}]"
                for pid, _, why in queue))
    m = memory()
    load = _read("/proc/loadavg").split()[:3]
    swap = 100 * (1 - m["swap_free_kb"] / m["swap_total_kb"]) if m["swap_total_kb"] else 0
    rows.append(f"load {' '.join(load)} | MemAvailable {(m['available_kb'] or 0) / 1048576:.2f} GB | PSI avg10 "
                f"{'n/a' if m['psi_avg10'] is None else m['psi_avg10']} | swap {swap:.0f} % used")
    why = guard_reason()
    rows.append(f"guard: {why or 'admitting'}")
    return "\n".join(rows)


def free_one(path):
    fh = _try_lock(path)
    if fh:
        fh.close()
        return 1
    return 0


def swap_used_pct():
    m = memory()
    return 100 * (1 - m["swap_free_kb"] / m["swap_total_kb"]) if m["swap_total_kb"] else 0.0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--class", dest="cls", choices=list(CLASSES), required=True)
    r.add_argument("--wait", type=float, default=None, help="give up after this many seconds (exit 75)")
    r.add_argument("command", nargs=argparse.REMAINDER)
    sub.add_parser("status")
    f = sub.add_parser("free")
    f.add_argument("--class", dest="cls", choices=list(CLASSES), default="test")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print(status_text())
        return 0
    if a.cmd == "free":
        print(free(a.cls))
        return 0
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("run needs a command after --")
    try:
        with acquire(a.cls, wait=a.wait):
            return subprocess.call(wrap(a.cls, cmd), env=os.environ.copy())
    except SlotTimeout as e:
        print(f"slots: gave up after {a.wait:g} s: {e}", flush=True)
        return TIMEOUT_RC
    except DiskFull as e:
        print(f"slots: stopped: {e}", flush=True)
        return DISK_FULL_RC


if __name__ == "__main__":
    sys.exit(main())
