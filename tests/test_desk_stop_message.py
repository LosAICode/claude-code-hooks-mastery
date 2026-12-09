"""CC89: the desk stops a background session (``stop``) or sends any session a message (``message``).

CLI ticks over CC60's box: ``claude`` is the fake script under /dev/shm (/tmp is noexec, the real binary would run) and
``CC_CLAUDE_BIN`` names it. Fixed clock."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json
import os
import subprocess

import pytest

import prompt_asks as pa
import prompt_conduct as pcd
import prompt_inbox as pin
import prompt_quote as pqt
import prompt_ready as pr
from conftest import ROOT, git
from test_command_center_cc9 import box, fakebin, iso, run, write_prompt  # noqa: F401
from test_conduct import T, agent, argv_lines, cbox, conductor_state, entry, set_agents  # noqa: F401
from test_prompt_desk import desk_config, press, results

SID = "dddd4444-0000-4000-8000-000000000004"
HAND = "eeee5555-0000-4000-8000-000000000005"
SYNC = "ffff6666-0000-4000-8000-000000000006"
BARE = "abab7777-0000-4000-8000-000000000007"
REF = "ops/CC99"
NO_PID = 2 ** 22 + 5


@pytest.fixture
def desk(cbox, fakebin, tmp_path, monkeypatch):
    """The desk on, cap 0, and ops/CC99 running in the conductor's background session SID, waiting on the owner."""
    monkeypatch.setenv("CC_CLAUDE_BIN", str(fakebin / "claude"))
    assert not str(fakebin).startswith("/tmp")
    monkeypatch.setattr(pr, "DEPLOY_RUN_LOCK", str(tmp_path / "deploy-run.lock"))  # never the real one
    _, d = desk_config(tmp_path, cap=0)
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "running", "session_id": SID})
    rows = [agent("cc-ops-CC99", SID, "idle", state="blocked"), agent("term", HAND, "idle", kind="interactive"),
            agent("cc-sync-9", SYNC, "busy"), agent("loose", BARE, "idle", state="blocked")]
    set_agents(tmp_path, [{**a, "pid": NO_PID} for a in rows])  # pid 1 would own every process on the box
    pcd.save_state({"sessions": {REF: entry(REF, SID, state="waiting_owner", at=T - 600)}})
    pa.add(REF, SID, "question", text="which probe user should I use?", now=T - 300)  # CC131: what it waits on
    return d


def stops(tmp_path):
    return [x for x in argv_lines(tmp_path) if x.startswith("stop")]


def tick(d, fid=None, kind=None, **kw):
    if fid:
        press(d, fid, kind, **kw)
    run("conduct")
    return results(d)[-1] if (d / "results.json").exists() else None


def test_stop_runs_one_stop_and_parks_the_entry(desk, tmp_path, capsys):
    q = pa.add(REF, SID, "question", text="stalled: x", now=T - 60)
    rev = pa.add(REF, SID, "review", text="landed", now=T - 50)
    got = tick(desk, "s1", "stop", sid=SID)
    assert got["ok"] is True and REF in got["text"]
    assert argv_lines(tmp_path) == [f"stop {SID.split('-')[0]}"]
    e = conductor_state(tmp_path)["sessions"][REF]
    assert (e["state"], e["sid"]) == ("parked", SID)
    by = {a["id"]: a for a in pa.load()}
    assert (by[q["id"]]["answer"], by[q["id"]]["answer_kind"]) == ("stopped by the owner", "hold")
    assert by[q["id"]]["applied_at"]
    assert by[rev["id"]]["answer_kind"] is None  # its sign-off can still be given: closed, it would never ship
    assert "status: running" in next((tmp_path / "proj").rglob("Ops-CC99-X.md")).read_text()
    rows = {r["sid_full"]: r["group"] for r in json.loads((desk / "board.json").read_text())["sessions"]["rows"]}
    assert rows[SID] == "parked"


def test_a_failed_stop_does_not_park(desk, fakebin, tmp_path, capsys):
    (fakebin / "claude").write_text((fakebin / "claude").read_text().replace('*) echo "stopped $2" ;;', "*) exit 3 ;;"))
    got = tick(desk, "s1", "stop", sid=SID)
    assert got["ok"] is False and "exit 3" in got["text"]
    assert conductor_state(tmp_path)["sessions"][REF]["state"] == "waiting_owner"
    tick(desk)
    assert len(stops(tmp_path)) == 1  # once-only


def test_a_session_the_conductor_does_not_hold_is_stopped_and_parks_nothing(desk, tmp_path, capsys):
    assert tick(desk, "s1", "stop", sid=BARE)["ok"] is True
    assert stops(tmp_path) == [f"stop {BARE.split('-')[0]}"]
    assert conductor_state(tmp_path)["sessions"][REF]["state"] != "parked"


def test_an_entry_whose_process_ended_is_parked_without_a_command(desk, tmp_path, capsys):
    set_agents(tmp_path, [])
    assert tick(desk, "s1", "stop", sid=SID)["ok"] is True
    assert argv_lines(tmp_path) == []
    assert conductor_state(tmp_path)["sessions"][REF]["state"] == "parked"


@pytest.mark.parametrize("paused", [False, True])
def test_stopped_session_is_not_relaunched_next_tick(desk, tmp_path, capsys, paused):
    path = tmp_path / "config.json"
    c = json.loads(path.read_text())
    c["prompts"]["conduct"].update(cap=4, enabled=not paused, only=[REF])
    path.write_text(json.dumps(c))
    tick(desk, "s1", "stop", sid=SID)
    set_agents(tmp_path, [])
    if paused:
        c["prompts"]["conduct"]["enabled"] = True
        path.write_text(json.dumps(c))
    tick(desk)
    tick(desk)
    assert argv_lines(tmp_path) == [f"stop {SID.split('-')[0]}"]
    assert conductor_state(tmp_path)["sessions"][REF]["state"] == "parked"


def test_start_brings_a_stopped_session_back_once(desk, tmp_path, capsys):
    tick(desk, "s1", "stop", sid=SID)
    set_agents(tmp_path, [])
    assert tick(desk, "b1", "start", ref=REF)["ok"] is True
    tick(desk)
    back = [x for x in argv_lines(tmp_path) if "--resume" in x]
    assert len(back) == 1 and f"--resume {SID}" in back[0]
    assert conductor_state(tmp_path)["sessions"][REF]["state"] != "parked"


def test_an_old_answer_from_before_the_launch_does_not_swallow_the_start(desk, tmp_path, capsys):
    old = pa.add(REF, SID, "review", text="an earlier run", now=T - 5000)
    pa.answer(old["id"], "ok", "approve", now=T - 4000)  # before launched_at: decide never applies it
    tick(desk, "s1", "stop", sid=SID)
    assert tick(desk, "b1", "start", ref=REF)["ok"] is True
    assert len([x for x in argv_lines(tmp_path) if "--resume" in x]) == 1


def refused(d, tmp_path, fid, sid, words):
    got = tick(d, fid, "stop", sid=sid)
    assert got["ok"] is False and words in got["text"], got
    assert stops(tmp_path) == []
    assert conductor_state(tmp_path)["sessions"][REF]["state"] != "parked"


def test_stop_refuses_hand_sync_unknown_and_deploying(desk, tmp_path, monkeypatch, capsys):
    refused(desk, tmp_path, "r1", HAND, "close it in its terminal")
    refused(desk, tmp_path, "r2", SYNC, "sync")
    refused(desk, tmp_path, "r3", "12345678-0000-4000-8000-000000000009", "not on the board")
    # the restart window is open and its process names no session: nobody is stopped
    win = tmp_path / "window"
    path = tmp_path / "config.json"
    c = json.loads(path.read_text())
    c["prompts"]["restart_window"] = str(win)
    path.write_text(json.dumps(c))
    win.write_text(json.dumps({"owner_ok": "x", "units": [], "pid": NO_PID, "expires": iso(-10)}))
    refused(desk, tmp_path, "r4", SID, "restart window")
    # it is this session's
    live = tmp_path / "claude-sessions"
    live.mkdir()
    (live / "1.json").write_text(json.dumps({"sessionId": SID, "pid": os.getpid(), "name": "x"}))
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(live))
    win.write_text(json.dumps({"owner_ok": "x", "units": [], "pid": os.getpid(), "expires": iso(-10)}))
    refused(desk, tmp_path, "r5", SID, "restart window")
    # expired: no longer a reason
    win.write_text(json.dumps({"owner_ok": "x", "units": [], "pid": os.getpid(), "expires": iso(10)}))
    assert tick(desk, "r6", "stop", sid=SID)["ok"] is True


def test_stop_refuses_a_session_that_is_merging(desk, tmp_path, capsys):
    set_agents(tmp_path, [{**agent("cc-ops-CC99", SID, "busy", state="working"), "pid": os.getpid()}])
    p = subprocess.Popen(["bash", "-c", "sleep 60; : git merge --no-ff some-branch"])
    try:
        refused(desk, tmp_path, "m1", SID, "merge")
    finally:
        p.kill()
        p.wait()


def test_stop_refuses_while_a_merge_is_half_done(desk, cbox, tmp_path, capsys):
    (cbox / ".git" / "MERGE_HEAD").write_text(git(cbox, "rev-parse", "HEAD") + "\n")
    refused(desk, tmp_path, "m1", SID, "half done")


def test_message_is_delivered_once_and_is_not_an_owner_ok(desk, tmp_path, monkeypatch, capsys):
    words = "restart the web units now"
    got = tick(desk, "t1", "message", sid=SID, text=words)
    tick(desk)
    assert got["ok"] is True
    rows = pin.load(SID)
    assert len(rows) == 1 and rows[0]["kind"] == "owner" and words in rows[0]["text"]
    assert "not an owner OK" in rows[0]["text"]
    assert argv_lines(tmp_path) == []
    # a busy session reads it at its next Bash call, once
    payload = json.dumps({"session_id": SID, "tool_name": "Bash", "tool_input": {"command": "ls"}})
    hook = [subprocess.run(["python3", str(ROOT / ".claude/hooks/pre_tool_use.py")], input=payload, text=True,
                           capture_output=True, cwd=tmp_path).stdout for _ in range(2)]
    assert words in hook[0] and words not in hook[1]
    assert pin.unread(SID) == []
    # as a session has it (hook context, an attachment), it is no quote of the owner
    projects = tmp_path / "projects" / "p"
    projects.mkdir(parents=True)
    (projects / f"{SID}.jsonl").write_text(
        json.dumps({"type": "user", "message": {"content": "hello"}, "origin": {"kind": "human"}}) + "\n"
        + json.dumps({"type": "attachment", "attachment": {"type": "hook_additional_context", "content": [hook[0]]}})
        + "\n")
    monkeypatch.setenv("CLAUDE_PROJECTS_DIR", str(tmp_path / "projects"))
    assert pqt.owner_said(words, [SID])[0] == pqt.REFUSED


def test_message_reaches_a_hand_terminal_and_never_a_sync_session(desk, tmp_path, capsys):
    assert tick(desk, "t1", "message", sid=HAND, text="hi")["ok"] is True
    assert tick(desk, "t2", "message", sid=SYNC, text="hi")["ok"] is False
    assert len(pin.load(HAND)) == 1 and pin.load(SYNC) == []


@pytest.mark.parametrize("bad", [SID[:8], SID[:-1], SID + "\n", SID.upper(), "$(touch x)", "--all", "", None, 7])
@pytest.mark.parametrize("kind", ["stop", "message"])
def test_sid_must_be_a_full_id_on_the_board(desk, tmp_path, capsys, kind, bad):
    got = tick(desk, "x1", kind, sid=bad, text="hi")
    assert got["ok"] is False and "sid must be" in got["text"]
    assert (desk / "inbox" / "x1.bad").exists() and argv_lines(tmp_path) == []


def test_a_full_id_not_on_the_board_gets_nothing(desk, tmp_path, capsys):
    other = SID[:8] + "-9999-4000-8000-000000000009"  # the same short id as a real one
    for fid, kind in (("y1", "stop"), ("y2", "message")):
        got = tick(desk, fid, kind, sid=other, text="hi")
        assert got["ok"] is False and "not on the board" in got["text"]
    assert argv_lines(tmp_path) == [] and pin.load(other) == []


def test_a_message_needs_words(desk, capsys):
    assert "missing text" in tick(desk, "z1", "message", sid=SID, text="  ")["text"]
