"""CCLOAD (2026-11-21): the slot gate. Pure: a fake lock dir and fake /proc readings; no systemd-run, no real lock."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import slots

GB = 1024 * 1024  # kB


def meminfo(avail_kb, swap_total=4 * GB, swap_free=2 * GB):
    return (f"MemTotal: {7 * GB} kB\nMemAvailable: {avail_kb} kB\n"
            f"SwapTotal: {swap_total} kB\nSwapFree: {swap_free} kB\n")


def psi(avg10):
    return f"some avg10={avg10:.2f} avg60=0.00 avg300=0.00 total=0\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    locks = tmp_path / "locks"
    locks.mkdir()
    mem, pres = tmp_path / "meminfo", tmp_path / "pressure"
    mem.write_text(meminfo(4 * GB))
    pres.write_text(psi(0))
    monkeypatch.setenv("NEUROGEN_SLOT_LOCK_DIR", str(locks))
    monkeypatch.setenv("NEUROGEN_SLOT_MEMINFO", str(mem))
    monkeypatch.setenv("NEUROGEN_SLOT_PSI", str(pres))
    monkeypatch.setenv("NEUROGEN_SLOT_POLL", "0.05")
    monkeypatch.delenv("NEUROGEN_SLOT_HELD", raising=False)
    return {"locks": locks, "mem": mem, "psi": pres}


def test_sandbox_slot_is_the_wave_lock(env):
    assert slots.lock_paths("sandbox") == [str(env["locks"] / "neurogen-wave-sandbox.lock")]
    assert [Path(p).name for p in slots.lock_paths("test")] == ["neurogen-slot-test-0.lock", "neurogen-slot-test-1.lock"]


def test_third_test_waits_then_times_out_then_admits_after_release(env):
    a = slots.acquire("test", wait=1)
    b = slots.acquire("test", wait=1)
    a.__enter__()
    os.environ.pop("NEUROGEN_SLOT_HELD")  # each as a separate process would see it
    b.__enter__()
    os.environ.pop("NEUROGEN_SLOT_HELD")
    assert slots.free("test") == 0
    t0 = time.time()
    with pytest.raises(slots.SlotTimeout):
        with slots.acquire("test", wait=0.3):
            pass
    assert time.time() - t0 >= 0.25
    a.__exit__(None, None, None)
    assert slots.free("test") == 1
    with slots.acquire("test", wait=1):
        assert slots.free("test") == 0
    b.__exit__(None, None, None)
    assert slots.free("test") == 2


@pytest.mark.parametrize("mem,pres,word", [(1 * GB, 0, "MemAvailable"), (4 * GB, 25, "pressure")])
def test_memory_guard_refuses(env, capsys, mem, pres, word):
    env["mem"].write_text(meminfo(mem))
    env["psi"].write_text(psi(pres))
    assert word in (slots.guard_reason() or "")
    with pytest.raises(slots.SlotTimeout):
        with slots.acquire("test", wait=0.3):
            pass
    assert word in capsys.readouterr().out
    assert slots.free("test") == 2  # it never took a slot while refusing


def test_missing_psi_file_is_no_pressure(env):
    env["psi"].unlink()
    assert slots.guard_reason() is None


def test_lock_frees_when_holder_is_killed(env):
    code = ("import sys,time; sys.path.insert(0, %r); import slots\n"
            "with slots.acquire('build', wait=5):\n print('held', flush=True); time.sleep(60)\n") % str(
        Path(slots.__file__).parent)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env=os.environ.copy())
    try:
        assert p.stdout.readline().strip() == "held"
        assert slots.free("build") == 0
        p.send_signal(signal.SIGKILL)
        p.wait(10)
        assert slots.free("build") == 1
    finally:
        if p.poll() is None:
            p.kill()


def test_nested_acquire_is_a_noop(env, monkeypatch):
    with slots.acquire("test", wait=1):
        with slots.acquire("test", wait=1):
            pass
        assert os.environ.get("NEUROGEN_SLOT_HELD") == "test"
        assert slots.free("test") == 1  # the inner one took nothing
    assert "NEUROGEN_SLOT_HELD" not in os.environ


def test_acquire_all_takes_every_slot(env):
    with slots.acquire_all(wait=1):
        assert all(slots.free(c) == 0 for c in slots.CLASSES)
    assert slots.free("test") == 2


def test_run_wraps_with_priority_and_returns_child_code(env, monkeypatch):
    seen = {}

    def fake_call(cmd, **kw):
        seen["cmd"] = cmd
        seen["held"] = kw["env"].get("NEUROGEN_SLOT_HELD")
        return 3

    monkeypatch.setattr(slots, "_systemd_ok", lambda: True)
    monkeypatch.setattr(slots.subprocess, "call", fake_call)
    assert slots.main(["run", "--class", "test", "--", "echo", "hi"]) == 3
    c = seen["cmd"]
    assert c[:2] == ["systemd-run", "--scope"] and "CPUWeight=50" in c and "MemoryMax=2G" in c
    assert c[-7:] == ["nice", "-n", "10", "ionice", "-c3", "echo", "hi"]
    assert seen["held"] == "test"
    # Root's transient scopes default to system.slice, beside production: the sessions' own slice instead.
    assert "--slice=user.slice" in c


def test_run_without_systemd_falls_back(env, monkeypatch):
    seen = {}
    monkeypatch.setattr(slots, "_systemd_ok", lambda: False)
    monkeypatch.setattr(slots.subprocess, "call", lambda cmd, **kw: seen.setdefault("cmd", cmd) and 0)
    assert slots.main(["run", "--class", "build", "--", "true"]) == 0
    assert seen["cmd"][0] == "nice" and seen["cmd"][-1] == "true"


def test_run_timeout_exit_75(env):
    with slots.acquire("build", wait=1):
        os.environ.pop("NEUROGEN_SLOT_HELD")  # as a separate process would see it
        assert slots.main(["run", "--class", "build", "--wait", "0.2", "--", "true"]) == 75
        os.environ["NEUROGEN_SLOT_HELD"] = "build"


def test_status_and_free_cli(env, capsys):
    with slots.acquire("test", wait=1):
        assert slots.main(["free"]) == 0
        assert capsys.readouterr().out.strip() == "1"
        slots.main(["status"])
        out = capsys.readouterr().out
    assert "test" in out and "load" in out and "swap" in out


def test_morning_swap_line_only_over_80():
    import prompt_morning as pm
    assert pm.swap_lines(80) == []
    assert "swap 91 % used" in "\n".join(pm.swap_lines(91))


def test_morning_swap_line_reads_meminfo(env):
    import prompt_morning as pm
    env["mem"].write_text(meminfo(4 * GB, swap_total=10 * GB, swap_free=1 * GB))
    assert "swap 90 %" in "\n".join(pm.swap_lines())


def test_command_center_slots_view(env, capsys):
    import command_center as cc
    assert cc.main(["slots"]) == 0
    assert "neurogen-slot-test-0.lock" in capsys.readouterr().out


def _waiter(cls):
    code = ("import sys; sys.path.insert(0, %r); import slots\n"
            "with slots.acquire(%r, wait=30):\n print('in', flush=True); sys.stdin.readline()\n") % (
        str(Path(slots.__file__).parent), cls)
    return subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                            env=os.environ.copy())


def _until(pred, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.05)
    return False


def _queue_line(cls):
    return next((ln for ln in slots.status_text().splitlines() if ln.startswith(f"{cls:8s} queue")), "")


def test_status_lists_a_waiter_with_its_reason_then_drops_it_once_admitted(env):
    a = slots.acquire("build", wait=1)
    a.__enter__()
    os.environ.pop("NEUROGEN_SLOT_HELD")
    p = _waiter("build")
    try:
        assert _until(lambda: str(p.pid) in _queue_line("build")), slots.status_text()
        line = _queue_line("build")
        assert "queue 1:" in line and "all build slots busy" in line
        a.__exit__(None, None, None)
        assert p.stdout.readline().strip() == "slots: waiting: all build slots busy"
        assert p.stdout.readline().strip() == "in"
        assert _queue_line("build") == ""
        assert not list(env["locks"].glob("neurogen-slot-wait-*"))
    finally:
        p.kill()
        p.wait(10)


def test_status_shows_the_memory_guard_as_the_reason(env):
    env["mem"].write_text(meminfo(1 * GB))
    p = _waiter("test")
    try:
        assert _until(lambda: "MemAvailable" in _queue_line("test")), slots.status_text()
    finally:
        p.kill()
        p.wait(10)


def test_a_killed_waiter_is_not_listed_and_its_file_goes(env):
    a = slots.acquire("build", wait=1)
    a.__enter__()
    os.environ.pop("NEUROGEN_SLOT_HELD")
    p = _waiter("build")
    try:
        assert _until(lambda: str(p.pid) in _queue_line("build")), slots.status_text()
        p.send_signal(signal.SIGKILL)
        p.wait(10)
        assert _queue_line("build") == ""
        assert not list(env["locks"].glob("neurogen-slot-wait-*"))
    finally:
        a.__exit__(None, None, None)
        if p.poll() is None:
            p.kill()


def test_cc80_sandbox_stops_disk_full_below_1_5_gb_free(env, monkeypatch, capsys):
    """CC80: /var/tmp at 99% (11-29) made every sandbox die in initdb; the slot now stops with a clear "disk full"."""
    monkeypatch.setattr(slots, "scratch_free_bytes", lambda: int(1.2e9))
    ran = []
    monkeypatch.setattr(slots.subprocess, "call", lambda *a, **k: ran.append(a) or 0)
    assert slots.main(["run", "--class", "sandbox", "--", "true"]) == slots.DISK_FULL_RC
    out = capsys.readouterr().out
    assert "disk full" in out and "/var/tmp" in out and "test_scratch_janitor.py --apply" in out
    assert ran == []
    # a test slot does not need the scratch disk's room: it is not stopped
    assert slots.main(["run", "--class", "test", "--", "true"]) == 0
    monkeypatch.setattr(slots, "scratch_free_bytes", lambda: int(3e9))
    assert slots.main(["run", "--class", "sandbox", "--", "true"]) == 0
