"""CC140: ``conduct --presses-only``, the desk's fast lane: the inbox applied with the tick's own callbacks, the answered
sessions resumed or parked, ``board.json``'s results refreshed, and nothing else (no launch, no sync).

CLI runs over CC89's desk box: the fake ``claude`` under /dev/shm, the desk folder under tmp_path (never the live inbox).
Fixed clock."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import fcntl
import json
import os
import time

import pytest

import command_center as cc
import prompt_asks as pa
import prompt_inbox as pin
from test_command_center_cc9 import box, fakebin, run, write_prompt  # noqa: F401
from test_conduct import argv_lines, cbox, conductor_state  # noqa: F401
from test_desk_stop_message import REF, SID, desk  # noqa: F401
from test_prompt_desk import press, results

SHORT = SID.split("-")[0]


def fast(d=None, fid=None, kind=None, **kw):
    if fid:
        press(d, fid, kind, **kw)
    return run("conduct", "--presses-only")


def row(d, fid):
    return next(r for r in results(d) if r["id"] == fid)


def resumes(tmp_path):
    return [x for x in argv_lines(tmp_path) if "--resume" in x]


def launches(tmp_path):
    return [x for x in argv_lines(tmp_path) if "--bg" in x and "--resume" not in x]


def config(tmp_path, **conduct):
    path = tmp_path / "config.json"
    c = json.loads(path.read_text())
    c["prompts"]["conduct"].update(conduct)
    path.write_text(json.dumps(c, indent=2))


def open_ask():
    return next(a for a in pa.load() if a.get("prompt") == REF and not a.get("answer_kind"))


def test_applies_a_press_and_launches_nothing(desk, cbox, tmp_path, capsys):
    write_prompt(cbox, "ops/Ops-CC98-X.md", {"id": "CC98", "status": "pending"})  # startable by a tick
    config(tmp_path, cap=4)
    assert fast(desk, "m1", "message", sid=SID, text="hello") == 0
    assert row(desk, "m1")["ok"] is True and (desk / "inbox" / "m1.done").exists()
    assert len(pin.load(SID)) == 1 and argv_lines(tmp_path) == []
    assert "taken 1" in capsys.readouterr().out
    assert not (desk / "board.json").exists()  # no board yet: the tick makes it
    run("conduct")
    assert launches(tmp_path)  # the tick does start it: the fast lane chose not to


def test_the_cc_next_order_is_never_computed(desk, monkeypatch, capsys):
    """~15 s live (12-10 profile): the fast lane launches nothing, so it never orders the candidates."""
    def boom(*a, **kw):
        raise AssertionError("conduct_candidates called")

    monkeypatch.setattr(cc, "conduct_candidates", boom)
    assert fast(desk, "m1", "message", sid=SID, text="hello") == 0 and row(desk, "m1")["ok"] is True


def test_board_results_refreshed_and_nothing_else(desk, tmp_path, capsys):
    run("conduct")
    before = json.loads((desk / "board.json").read_text())
    assert fast(desk, "m1", "message", sid=SID, text="hello") == 0
    after = json.loads((desk / "board.json").read_text())
    assert [r["id"] for r in after["results"]][-1] == "m1"
    assert {k: v for k, v in after.items() if k != "results"} == {k: v for k, v in before.items() if k != "results"}


@pytest.mark.parametrize("make", [
    lambda d: press(d, "{fid}", "start", ref="ops/CC404"),
    lambda d: press(d, "{fid}", "answer", ask_id="nosuchask", answer_kind="approve", text=""),
    lambda d: press(d, "{fid}", "message", sid=SID, text="x" * (17 * 1024)),
    lambda d: press(d, "{fid}", "stop", sid=SID[:8]),
])
def test_the_ticks_refusals_word_for_word(desk, tmp_path, capsys, make):
    def made(fid):
        p = make(desk)
        p.rename(p.with_name(f"{fid}.json"))
        got = json.loads(p.with_name(f"{fid}.json").read_text())
        got["id"] = fid
        p.with_name(f"{fid}.json").write_text(json.dumps(got))

    made("f1")
    assert fast() == 0
    made("t1")
    run("conduct")
    a, b = row(desk, "f1"), row(desk, "t1")
    assert a["ok"] is False and (a["ok"], a["text"]) == (b["ok"], b["text"])
    assert argv_lines(tmp_path) == []


def test_a_symlink_and_a_repeated_id_are_bad(desk, tmp_path, capsys):
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"v": 1, "id": "s1", "kind": "pause", "at": "2026-10-30T16:05:00-04:00"}))
    (desk / "inbox").mkdir(parents=True, exist_ok=True)
    os.symlink(target, desk / "inbox" / "s1.json")
    fast()
    assert (desk / "inbox" / "s1.bad").exists() and "regular file" in row(desk, "s1")["text"]
    fast(desk, "m1", "message", sid=SID, text="once")
    fast(desk, "m1", "message", sid=SID, text="twice")
    assert len(pin.load(SID)) == 1 and (desk / "inbox" / "m1.bad").exists()


def test_a_held_lock_leaves_the_press_for_the_tick(desk, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cc, "PRESS_WAIT_S", 1.0)
    press(desk, "m1", "message", sid=SID, text="hello")
    (tmp_path / "tracker").mkdir(exist_ok=True)
    with open(tmp_path / "tracker" / "conductor.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        t0 = time.monotonic()
        assert fast() == 0
        assert time.monotonic() - t0 < 5
    assert "left for the tick" in capsys.readouterr().out
    assert (desk / "inbox" / "m1.json").exists() and pin.load(SID) == []
    run("conduct")
    assert row(desk, "m1")["ok"] is True and len(pin.load(SID)) == 1


def test_an_answer_resumes_its_session_in_the_same_run_and_once(desk, tmp_path, capsys):
    ask = open_ask()
    assert fast(desk, "a1", "answer", ask_id=ask["id"], answer_kind="approve", text="use probe 321") == 0
    assert row(desk, "a1")["ok"] is True
    assert argv_lines(tmp_path)[0] == f"stop {SHORT}"
    assert len(resumes(tmp_path)) == 1 and f"--bg --resume {SID}" in resumes(tmp_path)[0]
    assert next(a for a in pa.load() if a["id"] == ask["id"])["applied_at"]
    assert conductor_state(tmp_path)["sessions"][REF]["state"] == "working"
    assert f"resume {REF}" in capsys.readouterr().out
    run("conduct")  # the next tick: no second resume, one result row
    assert len(resumes(tmp_path)) == 1 and [r["id"] for r in results(desk)].count("a1") == 1
    assert launches(tmp_path) == []


def test_a_hold_answer_parks(desk, tmp_path, capsys):
    fast(desk, "h1", "answer", ask_id=open_ask()["id"], answer_kind="hold", text="later")
    assert resumes(tmp_path) == [] and f"stop {SHORT}" in argv_lines(tmp_path)
    assert conductor_state(tmp_path)["sessions"][REF]["state"] == "parked"


def test_pause_all_holds_the_resume_and_the_tick_does_it_later(desk, tmp_path, capsys):
    config(tmp_path, enabled=False)
    ask = open_ask()
    fast(desk, "a1", "answer", ask_id=ask["id"], answer_kind="approve", text="go")
    assert row(desk, "a1")["ok"] is True and argv_lines(tmp_path) == []
    assert not next(a for a in pa.load() if a["id"] == ask["id"]).get("applied_at")
    config(tmp_path, enabled=True)
    run("conduct")
    assert len(resumes(tmp_path)) == 1


def test_nothing_waiting_calls_nothing(desk, tmp_path, capsys):
    assert fast() == 0
    assert "no press waiting" in capsys.readouterr().out
    assert not (tmp_path / "state" / "claude-argv").exists()  # not even `claude agents`


def test_desk_off_does_nothing(desk, tmp_path, capsys):
    config(tmp_path, desk={"enabled": False, "dir": str(desk)})
    press(desk, "m1", "message", sid=SID, text="hello")
    assert fast() == 0 and (desk / "inbox" / "m1.json").exists()


@pytest.mark.parametrize("extra", [["--dry-run"], ["--queue"], ["on"]])
def test_presses_only_stands_alone(desk, capsys, extra):
    assert run("conduct", *extra, "--presses-only") == 2


def test_a_press_landing_during_the_run_is_taken_in_the_same_run(desk, monkeypatch, capsys):
    """The path unit's trigger merges into the running job: the run takes another pass itself."""
    real, calls = cc.desk_take_in, []

    def once_more(*a, **kw):
        got = real(*a, **kw)
        calls.append(1)
        if len(calls) == 1:
            press(desk, "m2", "message", sid=SID, text="second")
        return got

    monkeypatch.setattr(cc, "desk_take_in", once_more)
    fast(desk, "m1", "message", sid=SID, text="first")
    assert len(calls) == 2 and row(desk, "m2")["ok"] is True and len(pin.load(SID)) == 2
    assert "taken 2" in capsys.readouterr().out


# --- the unit files and cc doctor -----------------------------------------------------------------------------------

UNITS = cc.Path(cc.__file__).resolve().parents[1] / "deployment" / "systemd"


def test_the_service_has_the_cron_lines_environment_and_the_path_watches_the_inbox():
    svc = (UNITS / "cc-desk-presses.service").read_text()
    doc = (UNITS.parents[1] / "docs" / "command-center.md").read_text()
    cron = next(ln for ln in doc.splitlines() if "PATH=" in ln and "command_center.py conduct" in ln)
    for word in ("PATH=", "CC_CLAUDE_BIN="):
        value = next(w for w in cron.split() if w.startswith(word))
        assert f"Environment={value}" in svc
    assert "Type=oneshot" in svc and "Nice=10" in svc and "conduct --presses-only" in svc
    assert "PathChanged=/opt/neurogenserver/var/cc-desk/inbox" in (UNITS / "cc-desk-presses.path").read_text()


def _lane(tmp_path, monkeypatch, installed, state="active", same=True):
    import cc_doctor as cd

    etc = tmp_path / "etc"
    etc.mkdir(parents=True)
    monkeypatch.setattr(cd, "SYSTEMD_DIR", etc)
    clone = UNITS.parents[1]
    for u in cd.FAST_LANE if installed else ():
        (etc / u).write_bytes((UNITS / u).read_bytes() + (b"" if same else b"# edited\n"))
    conduct = {"desk": {"enabled": True, "dir": str(tmp_path / "desk")}}
    return cd.check_fast_lane("Coordinator", conduct, clone, run=lambda cmd, cwd=None, timeout=30: (0, state + "\n", ""))


def test_doctor_names_the_fast_lanes_state(tmp_path, monkeypatch):
    off = _lane(tmp_path / "a", monkeypatch, False)
    assert off[0].status == "OFF" and "systemctl enable --now cc-desk-presses.path" in off[0].fix
    assert "daemon-reload" in off[0].fix and "deployment/systemd/cc-desk-presses.service" in off[0].fix
    assert _lane(tmp_path / "b", monkeypatch, True)[0].status == "PASS"
    assert _lane(tmp_path / "c", monkeypatch, True, state="inactive")[0].status == "WARN"
    assert "differs" in _lane(tmp_path / "d", monkeypatch, True, same=False)[0].text


def test_doctor_says_nothing_with_the_desk_off(tmp_path):
    import cc_doctor as cd

    assert cd.check_fast_lane("Coordinator", {}, tmp_path) == []
