"""CC97: sessions that are not working give their memory back.

A stop ends the processes that still carry that exact session id (``claude stop`` left a ux_walk + Chrome and a queued
run_tests.py behind on 2026-12-02); below the memory floor a session that waits on an open card, with nothing in flight,
gives its process back, one per tick, and its answer resumes it through the CC96 queue. Nothing real is signalled: a
fake /proc tree and a fake ``kill``."""
import os

import pytest

import prompt_conduct as pcd
from test_conduct import T, agent, auto, entry, inp

SID = "aaaa1111-2222-3333-4444-555566667777"
TWIN = "aaaa1111-2222-3333-4444-555566667778"  # same short id, another session


def fake_proc(tmp_path, procs):
    """procs: [(pid, sid or None, cmdline, rss_kb, swap_kb)] → a /proc-shaped dir."""
    root = tmp_path / "proc"
    for pid, sid, cmd, rss, swap in procs:
        d = root / str(pid)
        d.mkdir(parents=True)
        env = [b"PATH=/usr/bin"] + ([f"CLAUDE_CODE_SESSION_ID={sid}".encode()] if sid else [])
        (d / "environ").write_bytes(b"\0".join(env) + b"\0")
        (d / "cmdline").write_bytes(cmd.replace(" ", "\0").encode() + b"\0")
        (d / "status").write_text(f"Name:\tx\nPPid:\t1\nVmRSS:\t{rss} kB\nVmSwap:\t{swap} kB\n")
    (root / "self").mkdir(parents=True, exist_ok=True)
    return str(root)


class Killer:
    """A fake ``os.kill``: TERM removes the pid from the fake /proc unless it is in ``stubborn``."""

    def __init__(self, root, stubborn=()):
        self.root, self.stubborn, self.sent = root, set(stubborn), []

    def __call__(self, pid, sig):
        self.sent.append((pid, sig))
        if sig == 0:
            if not os.path.isdir(os.path.join(self.root, str(pid))):
                raise ProcessLookupError
            return
        if pid not in self.stubborn:
            d = os.path.join(self.root, str(pid))
            for f in os.listdir(d):
                os.remove(os.path.join(d, f))
            os.rmdir(d)


# --- stop means stopped --------------------------------------------------------------------------------------------

def test_session_procs_match_the_exact_id_only(tmp_path):
    root = fake_proc(tmp_path, [(11, SID, "python3 ux_walk.py", 2048, 1024), (12, TWIN, "tail -F x", 1024, 0),
                                (13, None, "bash", 1024, 0)])
    got = pcd.session_procs(SID, proc=root)
    assert [p["pid"] for p in got] == [11] and got[0]["mb"] == 3 and "ux_walk.py" in got[0]["cmd"]
    assert pcd.session_procs("aaaa1111", proc=root) == []  # a short id or a prefix never matches


def test_a_stop_ends_only_the_processes_with_that_exact_id(tmp_path):
    root = fake_proc(tmp_path, [(11, SID, "python3 ux_walk.py", 2048, 0), (12, SID, "chrome --headless", 4096, 0),
                                (21, TWIN, "python3 run_tests.py", 1024, 0)])
    kill = Killer(root)
    ran = []
    rc, _, left = pcd.stop_session(lambda argv, env: (ran.append(argv), (0, "stopped"))[1], "claude", SID,
                                   proc=root, kill=kill, sleep=lambda s: None)
    assert rc == 0 and ran == [["claude", "stop", "aaaa1111"]]
    assert sorted(p for p, s in kill.sent if s) == [11, 12]
    assert sorted(p["pid"] for p in left["ended"]) == [11, 12] and left["left"] == [] and left["kept"] == []
    assert os.path.isdir(os.path.join(root, "21"))  # the twin's process is untouched
    assert "ended 2 leftover processes (6 MB)" in pcd.leftover_line(left)


@pytest.mark.parametrize("cmd", ["git merge --no-ff ops-x", "git -C /r commit -m x", "scripts/restart_web.sh",
                                 "python3 command_center.py deploy-run", "venv/bin/alembic upgrade head",
                                 "scripts/vault_exec.sh python3 migrate.py"])
def test_a_sensitive_command_is_kept_and_reported(tmp_path, cmd):
    root = fake_proc(tmp_path, [(11, SID, cmd, 1024, 0), (12, SID, "tail -F log", 1024, 0)])
    kill = Killer(root)
    got = pcd.end_leftovers(SID, proc=root, kill=kill, sleep=lambda s: None)
    assert [p["pid"] for p in got["kept"]] == [11] and [p["pid"] for p in got["ended"]] == [12]
    assert all(p != 11 for p, s in kill.sent)
    assert "kept 1" in pcd.leftover_line(got)


def test_a_process_that_will_not_end_is_reported_never_killed_hard(tmp_path):
    import signal
    root = fake_proc(tmp_path, [(11, SID, "chrome", 1024, 0)])
    kill = Killer(root, stubborn={11})
    got = pcd.end_leftovers(SID, proc=root, kill=kill, sleep=lambda s: None)
    assert [p["pid"] for p in got["left"]] == [11]
    assert {s for _, s in kill.sent} <= {signal.SIGTERM, 0}  # never SIGKILL
    assert "still running" in pcd.leftover_line(got)


def test_the_tick_never_signals_itself(tmp_path):
    root = fake_proc(tmp_path, [(os.getpid(), SID, "python3 command_center.py conduct", 1024, 0)])
    kill = Killer(root)
    got = pcd.end_leftovers(SID, proc=root, kill=kill, sleep=lambda s: None)
    assert kill.sent == [] and [p["pid"] for p in got["kept"]] == [os.getpid()]


def test_apply_ends_leftovers_after_a_conductor_stop(tmp_path, monkeypatch):
    root = fake_proc(tmp_path, [(11, SID, "python3 run_tests.py", 1024, 0)])
    monkeypatch.setattr(pcd, "PROC", root)
    monkeypatch.setattr(pcd, "_kill", Killer(root))
    monkeypatch.setattr(pcd, "_sleep", lambda s: None)
    out = {"state": {"sessions": {}}, "actions": [{"do": "stop", "ref": "ops/CC1", "sid": SID,
                                                    "argv": ["claude", "stop", "aaaa1111"]}]}
    errors = pcd.apply(out, lambda argv, env: (0, ""), T, lambda r, s: 0)
    assert errors == [] and not os.path.isdir(os.path.join(root, "11"))
    assert any("ops/CC1" in line and "ended 1" in line for line in out["freed"])


# --- waiting sessions give memory back -----------------------------------------------------------------------------

def ask(n, at="2026-10-30T15:59:00+00:00"):
    return {"id": f"a{n}", "at": at, "prompt": f"ops/CC{n}", "session_id": f"s{n}", "kind": "plan",
            "answer_kind": None, "applied_at": None}


def waiting_tick(ns, mem_gb=1.2, idle=None, agents=None, asks=None, cfg=None, **over):
    st = {"sessions": {f"ops/CC{n}": entry(f"ops/CC{n}", f"s{n}", state="waiting_owner", at=T - 3600) for n in ns}}
    agents = agents if agents is not None else [agent(f"cc-ops-CC{n}", f"s{n}", "idle", pid=100 + n) for n in ns]
    idle = idle if idle is not None else {f"s{n}": {"mb": 300, "in_flight": False, "children": 0} for n in ns}
    return pcd.decide(st, inp(cfg=cfg or auto(), asks=asks or [ask(n) for n in ns], agents=agents, mem_gb=mem_gb,
                              idle_procs=idle, status={f"ops/CC{n}": "running" for n in ns}, **over))


def freed(out):
    return [a["ref"] for a in out["actions"] if a["do"] == "free"]


def test_below_the_floor_one_waiting_session_is_freed_per_tick_longest_waiting_first():
    asks = [ask(1, "2026-10-30T15:59:50+00:00"), ask(2, "2026-10-30T15:10:00+00:00"),
            ask(3, "2026-10-30T15:30:00+00:00")]
    out = waiting_tick([1, 2, 3], asks=asks)
    assert freed(out) == ["ops/CC2"]
    a = next(a for a in out["actions"] if a["do"] == "free")
    assert a["sid"] == "s2" and a["mb"] == 300 and a["argv"] == ["claude", "stop", "s2"]
    row = next(r for r in out["rows"] if r["ref"] == "ops/CC2")
    assert row["state"] == "waiting_owner" and "300 MB" in row["why"]
    assert out["state"]["sessions"]["ops/CC2"]["sid"] == "s2"  # kept: the answer resumes this conversation


def test_above_the_floor_nothing_is_freed():
    assert freed(waiting_tick([1], mem_gb=4.0)) == []
    assert freed(waiting_tick([1], mem_gb=None)) == []  # unread memory frees nothing either


def test_fixed_mode_frees_nothing():
    assert freed(waiting_tick([1], cfg=pcd.config({"conduct": {"enabled": True, "cap": 2}}))) == []


@pytest.mark.parametrize("what", ["busy", "in_flight", "children", "hand", "no_pid", "unread"])
def test_a_busy_session_work_in_flight_a_child_or_a_hand_session_is_never_freed(what):
    ag = agent("cc-ops-CC1", "s1", "busy" if what == "busy" else "idle", pid=None if what == "no_pid" else 101,
               kind="interactive" if what == "hand" else "background")
    idle = {"s1": {"mb": 300, "in_flight": what == "in_flight", "children": 1 if what == "children" else 0}}
    out = waiting_tick([1], agents=[ag], idle={} if what == "unread" else idle)
    assert freed(out) == []


def test_the_tick_never_frees_its_own_session():
    out = waiting_tick([1], own_sid="s1")
    assert freed(out) == []


def test_a_freed_session_keeps_its_card_and_no_stalled_card_is_filed():
    out = waiting_tick([1])
    assert freed(out) == ["ops/CC1"]
    # next tick: the process is gone (`claude agents` shows no pid), the card is still open
    gone = [agent("cc-ops-CC1", "s1", "idle", pid=None)]
    nxt = pcd.decide(out["state"], inp(cfg=auto(), asks=[ask(1)], agents=gone, mem_gb=1.2, idle_procs={},
                                       status={"ops/CC1": "running"}))
    assert [a for a in nxt["actions"] if a["do"] in ("ask", "free", "stop")] == []
    assert nxt["state"]["sessions"]["ops/CC1"]["state"] == "waiting_owner"


def test_its_answer_resumes_it():
    out = waiting_tick([1])
    answered = {**ask(1), "answer_kind": "approve", "answer": "", "answered_at": "2026-10-30T15:59:30+00:00"}
    nxt = pcd.decide(out["state"], inp(cfg=auto(), asks=[answered], agents=[agent("cc-ops-CC1", "s1", "idle",
                                                                                   pid=None)],
                                       mem_gb=4.0, idle_procs={}, status={"ops/CC1": "running"}))
    (r,) = [a for a in nxt["actions"] if a["do"] == "resume"]
    assert r["ref"] == "ops/CC1" and "--resume" in r["argv"] and "s1" in r["argv"]


def test_apply_frees_through_stop_session_and_a_refusal_blocks_it(tmp_path, monkeypatch):
    root = fake_proc(tmp_path, [])
    monkeypatch.setattr(pcd, "PROC", root)
    monkeypatch.setattr(pcd, "_kill", Killer(root))
    monkeypatch.setattr(pcd, "_sleep", lambda s: None)
    act = {"do": "free", "ref": "ops/CC1", "sid": SID, "mb": 300, "pid": 101, "argv": ["claude", "stop", "aaaa1111"]}
    ran = []

    def run(argv, env):
        ran.append(argv)
        return 0, ""

    out = {"state": {"sessions": {}}, "actions": [dict(act)]}
    monkeypatch.setattr(pcd, "_stop_refusal", lambda sid, pid: "it is running a merge, commit or deploy now (git merge)")
    assert pcd.apply(out, run, T, lambda r, s: 0) == [] and ran == []
    assert any("not freed" in x and "git merge" in x for x in out["freed"])
    monkeypatch.setattr(pcd, "_stop_refusal", lambda sid, pid: None)
    out = {"state": {"sessions": {}}, "actions": [dict(act)]}
    pcd.apply(out, run, T, lambda r, s: 0)
    assert ran == [["claude", "stop", "aaaa1111"]]
    assert any("freed ops/CC1 aaaa1111" in x and "300 MB" in x for x in out["freed"])


def test_idle_procs_reads_tree_memory_in_flight_and_children(tmp_path):
    import json
    root = fake_proc(tmp_path, [(500, None, "claude bg-spare", 200 * 1024, 100 * 1024),
                                (501, None, "node pty", 10 * 1024, 0), (600, SID, "tail -F x", 1024, 0)])
    jobs = tmp_path / "jobs"
    for short, f, tempo in (("aaaa1111", {"tasks": 0, "queued": 0}, "idle"), ("bbbb", {"tasks": 2}, "idle")):
        (jobs / short).mkdir(parents=True)
        (jobs / short / "state.json").write_text(json.dumps({"inFlight": f, "tempo": tempo}))
    st = {"sessions": {"ops/CC1": entry("ops/CC1", SID), "ops/CC2": entry("ops/CC2", "bbbb-1"),
                       "ops/CC3": entry("ops/CC3", "cccc-1")}}
    ags = [agent("cc-ops-CC1", SID, "idle", pid=500), agent("cc-ops-CC2", "bbbb-1", "idle", pid=None),
           agent("cc-ops-CC3", "cccc-1", "idle", pid=500)]
    got = pcd.idle_procs(st, ags, {500: (1, "claude"), 501: (500, "node"), 600: (1, "tail")}, proc=root, jobs=jobs)
    assert got[SID] == {"mb": 310, "in_flight": False, "children": 1}
    assert "bbbb-1" not in got  # no process: nothing to free
    assert got["cccc-1"]["in_flight"] is True  # no state file: treated as busy


def test_the_action_reads_in_words():
    a = {"do": "free", "ref": "ops/CC1", "sid": SID, "mb": 300, "argv": ["claude", "stop", "aaaa1111"]}
    assert pcd.command_line(a).startswith("free ops/CC1 (~300 MB, waits on its card): claude stop aaaa1111")
