# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC42 (#1088): one liveness rule, the restart gate's config, owner quotes checked against the transcript, the
restart window held during the readiness check.

- A session file whose pid is alive but whose ``procStart`` is another process's reads as ended; /sessions and /cc
  agree on who is live; a reused pid keeps no claim alive.
- ``prompts.deploy_coordinator`` has one reader: ``{"mode": "command-center"}`` turns the gate on for every session,
  deploy-run's own restart still passes, and ``cc_holder`` resolves under it.
- An owner quote passes only when one of the owner's own messages in this session's transcript holds the words (not a
  tool result, a system reminder, a task notification or a peer's message).
- deploy-run writes the window before the readiness check starts and removes it on WAIT.
Fakes only: temp tracker dirs, a fake ~/.claude/sessions, a fake projects dir; the gate is fed its payload."""
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import command_center as cc
import prompt_center as pc
import prompt_quote as pqt
import prompt_ready as pr
import session_tracker as st
import sessions as sessions_cli
from test_command_center_cc9 import box, fakebin, run  # noqa: F401
from test_prompt_join import session, write_sessions

ME = "me420000-0000-0000-0000-000000000001"
REUSED = "reused42-0000-0000-0000-000000000002"
NOFILE = "nofile42-0000-0000-0000-000000000003"
DEAD = "dead4200-0000-0000-0000-000000000004"
OLDLIVE = "oldlive4-0000-0000-0000-000000000005"


def iso_ago(now, minutes):
    return datetime.fromtimestamp(now - minutes * 60).astimezone().isoformat(timespec="seconds")


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


@pytest.fixture
def claude(tmp_path, monkeypatch):
    d = tmp_path / "claude-sessions"
    d.mkdir()
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(d))

    def put(sid, pid, proc_start):
        (d / f"{pid}-{sid[:8]}.json").write_text(json.dumps({"pid": pid, "sessionId": sid, "procStart": proc_start}))
    return put


# --- Do 1.1 / 2: one liveness rule ----------------------------------------------------------------------------------


def test_proc_start_reads_this_process_start_time():
    mine = pc.proc_start(os.getpid())
    assert mine and mine.isdigit()
    assert pc.proc_start(dead_pid()) is None


def test_a_reused_pid_reads_as_ended_and_a_matching_one_as_live(claude):
    now = datetime.now().timestamp()
    me = os.getpid()
    claude(OLDLIVE, me, pc.proc_start(me))          # this very process, seen 5 h ago: live (waiting on the owner)
    claude(REUSED, me, "1")                          # same pid, another start time: the pid was reused
    claude(DEAD, dead_pid(), "123")                  # the process is gone
    rows = [session(OLDLIVE), session(REUSED), session(DEAD), session(NOFILE), session("nofile-old-0000")]
    for s, minutes in zip(rows, (300, 1, 1, 5, 180)):
        s["last_seen"] = iso_ago(now, minutes)
    alive = pc.process_states()
    assert alive == {OLDLIVE: True, REUSED: False, DEAD: False}
    assert {s["session_id"] for s in rows if pc.is_live(s, now, alive)} == {OLDLIVE, NOFILE}
    assert pc.live_session_ids(rows, now) == {OLDLIVE, NOFILE}
    assert [d["sessionId"] for d in pc.claude_sessions()] == [OLDLIVE]
    assert pc.session_display_state(rows[1], now) == "stale?"


def test_a_file_from_another_pid_namespace_is_judged_by_last_seen(claude, tmp_path):
    now = datetime.now().timestamp()
    d = Path(os.environ["CLAUDE_SESSIONS_DIR"])
    (d / "x.json").write_text(json.dumps({"pid": dead_pid(), "sessionId": REUSED, "procStart": "1",
                                          "pidDomain": "linux:other-machine:pid:[1]"}))
    assert pc.process_states() == {}
    assert pc.is_live(session(REUSED, last_seen=iso_ago(now, 5)), now)
    assert not pc.is_live(session(REUSED, last_seen=iso_ago(now, 300)), now)


def test_an_unreadable_start_time_falls_back_to_the_signal(claude, monkeypatch):
    now = datetime.now().timestamp()
    claude(REUSED, os.getpid(), "1")
    monkeypatch.setattr(pc, "proc_start", lambda pid: None)
    assert pc.process_states() == {REUSED: True}
    assert pc.is_live(session(REUSED, last_seen=iso_ago(now, 400)), now)


def test_sessions_and_the_command_center_list_the_same_live_set(box, claude, tmp_path):
    now = datetime.now().timestamp()
    me = os.getpid()
    claude(OLDLIVE, me, pc.proc_start(me))
    claude(REUSED, me, "1")
    rows = [session(OLDLIVE), session(REUSED), session(NOFILE), session(DEAD, state="ended"),
            session("nofile-old-0000")]
    for s, minutes in zip(rows, (300, 1, 5, 1, 180)):
        s["last_seen"] = iso_ago(now, minutes)
    tracker = tmp_path / "tracker"
    write_sessions(tracker, rows)
    view = cc.View(st.load_config(), now)
    shown = sessions_cli.visible(pc.load_sessions(tracker), now, show_all=True)
    cli_live = {s["session_id"] for s in shown if sessions_cli.display_state(s, now) not in ("stale?", "ended")}
    assert view.live >= {OLDLIVE, NOFILE} and REUSED not in view.live
    assert cli_live == {s for s in view.live if s in {r["session_id"] for r in rows}}
    out = sessions_cli.render(shown, now)
    assert out.splitlines()[0].startswith(f"{len(cli_live)} live session")


def test_a_reused_pid_keeps_no_claim_alive(claude, tmp_path):
    now = datetime.now().timestamp()
    claude(REUSED, os.getpid(), "1")
    s = session(REUSED)
    s["last_seen"] = iso_ago(now, 1)
    live = pc.live_session_ids([s], now)
    assert pc.live_holder({"session_id": REUSED}, live, ME) is None


# --- Do 1.3 / 3: the coordinator config ----------------------------------------------------------------------------

CC_MODE = {"prompts": {"deploy_coordinator": {"mode": "command-center"}}}


def gate(cmd, cfg, sid=ME):
    payload = {"session_id": sid, "cwd": "/tmp", "tool_name": "Bash", "tool_input": {"command": cmd}}
    return st.restart_gate(payload, cfg, is_active=lambda unit: "active")


def test_the_coordinator_shapes_read_one_way():
    assert pc.deploy_coordinator({})["mode"] == "off"
    assert pc.deploy_coordinator({"deploy_coordinator": {}})["mode"] == "off"
    assert pc.deploy_coordinator({"deploy_coordinator": {"mode": "command-center"}})["mode"] == "command-center"
    got = pc.deploy_coordinator({"deploy_coordinator": {"session": "abcd1234"}})
    assert got["mode"] == "session" and got["session"] == "abcd1234"
    legacy = pc.deploy_coordinator({"deploy_coordinator": "deployer"})
    assert legacy["mode"] == "off" and legacy["name"] == "deployer"


@pytest.mark.parametrize("cmd", ["flock /run/lock/neurogen-aa-deploy.lock scripts/restart_web.sh",
                                 "systemctl restart neurogenserver-celery"])
def test_command_center_mode_refuses_a_restart_outside_deploy_run(tracker_env, cmd):
    reason = gate(cmd, CC_MODE)
    assert reason and "Command Center" in reason


def test_command_center_mode_allows_deploy_runs_own_restart(tracker_env):
    deploys = tracker_env / "deploys"
    deploys.mkdir(parents=True, exist_ok=True)
    (deploys / "20261115T100000-ab12.json").write_text(json.dumps({"id": "20261115T100000-ab12"}))
    assert gate("NEUROGEN_DEPLOY_RUN=20261115T100000-ab12 scripts/restart_web.sh", CC_MODE) is None
    assert gate("NEUROGEN_DEPLOY_RUN=nope-not-open scripts/restart_web.sh", CC_MODE)
    assert gate("systemctl show -p ActiveEnterTimestamp neurogenserver-celery", CC_MODE) is None


def test_cc_holder_resolves_under_each_shape(monkeypatch):
    monkeypatch.setattr(pr, "own_session_ids", lambda: {ME})
    cc_at = datetime.now().astimezone().isoformat(timespec="seconds")
    other, coord = "0ther420-0000-0000-0000-000000000006", "c00rd420-0000-0000-0000-000000000007"

    def view(spec):
        return SimpleNamespace(live={other, coord, ME}, spec=spec,
                               sessions=[{"session_id": other, "cc_at": cc_at}, {"session_id": coord}],
                               claude_sessions=[{"sessionId": other, "name": "lander"},
                                                {"sessionId": coord, "name": "deployer"},
                                                {"sessionId": ME, "name": "me"}])
    assert cc.cc_holder(view({"deploy_coordinator": {"mode": "command-center"}}), None)["session"] == other
    assert cc.cc_holder(view({"deploy_coordinator": {"session": coord[:8]}}), None)["session"] == coord
    assert cc.cc_holder(view({"deploy_coordinator": "deployer"}), None)["session"] == coord
    assert cc.cc_holder(view({"deploy_coordinator": {"session": ME[:8]}}), None)["session"] == other  # never me


# --- Do 1.4 / 4: owner quotes ---------------------------------------------------------------------------------------


def line(**d):
    return json.dumps({"type": "user", "sessionId": ME, **d})


TRANSCRIPT = [
    line(origin={"kind": "human"}, message={"role": "user", "content": "OK,  Ship   it now\n<system-reminder>park the "
                                                                       "tree</system-reminder>"}),
    line(message={"role": "user", "content": "older line, no origin: hold voice please"}),
    line(message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "restart all"}]}),
    line(origin={"kind": "peer"}, message={"role": "user", "content": "deploy the voice unit"}),
    line(message={"role": "user", "content": "Another Claude session sent a message:\n<teammate-message>close it"}),
    line(origin={"kind": "task-notification"}, message={"role": "user", "content": "<task-notification>unhold "
                                                                                    "it</task-notification>"}),
    line(isMeta=True, message={"role": "user", "content": [{"type": "text", "text": "Stop hook feedback: ok to land"}]}),
    line(isCompactSummary=True, message={"role": "user", "content": "summary: the owner said go ahead"}),
    json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "I will merge everything"}]}}),
]


@pytest.fixture
def transcript(tmp_path, monkeypatch):
    proj = tmp_path / "projects"
    (proj / "-opt-x").mkdir(parents=True)
    path = proj / "-opt-x" / f"{ME}.jsonl"
    path.write_text("\n".join(TRANSCRIPT) + "\n")
    monkeypatch.setenv("CLAUDE_PROJECTS_DIR", str(proj))
    monkeypatch.setenv("CLAUDE_SESSION_ID", ME)
    monkeypatch.setattr(pr, "_ancestors", lambda pid, limit=64: [])  # only the env var names the session
    return path


@pytest.mark.parametrize("quote", ["ship it", "  SHIP IT  NOW ", "“ok, ship it”", "hold voice please"])
def test_the_owners_own_words_pass(transcript, quote):
    assert pqt.owner_said(quote, [ME])[0] == "ok"


@pytest.mark.parametrize("quote", ["restart all", "deploy the voice unit", "close it", "unhold it", "ok to land",
                                   "go ahead", "merge everything", "park the tree", "", "ship it later", "hip",
                                   "ship i"])
def test_words_the_owner_did_not_type_are_refused(transcript, quote):
    assert pqt.owner_said(quote, [ME])[0] == "refused"


def test_no_session_or_no_transcript_is_unchecked(transcript, tmp_path):
    verdict, note = pqt.owner_said("anything", [])
    assert verdict == "unchecked" and "standing-OK" in note
    verdict, note = pqt.owner_said("anything", ["n0tr4nsc-0000-0000-0000-000000000000"])
    assert verdict == "unchecked" and "no transcript" in note


def test_the_tracker_records_the_transcript_path_and_it_wins(transcript, tracker_env, tmp_path):
    other = tmp_path / "elsewhere.jsonl"
    other.write_text(line(origin={"kind": "human"}, message={"content": "the real words"}) + "\n")
    st.track("UserPromptSubmit", {"session_id": ME, "cwd": "/tmp", "prompt": "x", "transcript_path": str(other)})
    assert st.load_session(ME)["transcript_path"] == str(other)
    assert pqt.owner_said("the real words", [ME])[0] == "ok"
    assert pqt.owner_said("ship it", [ME])[0] == "refused"


def test_deploy_run_refuses_an_invented_quote_and_takes_a_real_one(box, transcript, capsys):
    assert run("deploy-run", "--owner-ok", "restart all", "--dry-run") == 2
    assert "not in this session's own messages" in capsys.readouterr().err
    code = run("deploy-run", "--owner-ok", "Ship it", "--dry-run")
    assert code != 2 and "not in this session" not in capsys.readouterr().err


@pytest.mark.parametrize("argv", [
    ["hold", "agents/A1", "--owner", "restart all", "--no-commit"],
    ["unhold", "agents/A1", "--owner", "restart all", "--no-commit"],
    ["requests", "--close", "20261115T000000-dead", "--owner", "restart all"],
    ["proofs", "--legacy", "--close", "--owner-ok", "restart all", "--no-commit"],
])
def test_every_quoting_command_refuses_an_invented_quote(box, transcript, capsys, argv):
    assert run(*argv) == 2
    assert "not in this session's own messages" in capsys.readouterr().err


def test_park_archive_needs_and_checks_the_owners_words(transcript, monkeypatch, capsys, tmp_path):
    import prompt_cleanup as pcl

    wt = {"path": str(tmp_path / "wt"), "main": False}
    (tmp_path / "wt").mkdir()
    monkeypatch.setattr(pcl, "worktrees", lambda repo: [wt])
    monkeypatch.setattr(pcl, "archive_plan", lambda repo, w: {"name": "n", "commits": 0, "uncommitted": 1,
                                                              "untracked": [], "base": "0" * 40, "branch": None})
    archived = []
    monkeypatch.setattr(pcl, "archive", lambda *a, **k: archived.append(a) or {})
    view = SimpleNamespace(spec={"repo": str(tmp_path)})
    args = SimpleNamespace(path=str(tmp_path / "wt"), archive=True, owner=None)
    assert cc.cmd_park(view, args) == 2 and "needs --owner" in capsys.readouterr().err
    args.owner = "restart all"
    assert cc.cmd_park(view, args) == 2 and "not in this session's own messages" in capsys.readouterr().err
    assert archived == []


# --- Do 1.5 / 5: the window is open before the readiness check ---------------------------------------------------


@pytest.fixture
def window(box, tmp_path):
    path = tmp_path / "restart-window"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["restart_window"] = str(path)
    (tmp_path / "config.json").write_text(json.dumps(c))
    return path


def test_the_window_exists_before_the_check_and_goes_on_wait(box, window, monkeypatch, capsys):
    seen = []

    def fake_ready(*a, **k):
        seen.append(window.exists())
        return [{"name": "forced", "ok": False, "detail": "a test WAIT"}]
    monkeypatch.setattr(pr, "ready", fake_ready)
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    assert seen == [True], "the window is written before the readiness check runs"
    assert not window.exists(), "a WAIT removes the window it opened"
    assert "restart window open until" not in capsys.readouterr().out  # nobody was told about the held window


def test_a_wait_leaves_a_window_that_was_already_open(box, window, monkeypatch):
    until = (datetime.now().astimezone() + timedelta(minutes=30)).isoformat(timespec="seconds")
    window.write_text(json.dumps({"owner_ok": "go", "units": ["app"], "expires": until}))
    monkeypatch.setattr(pr, "ready", lambda *a, **k: [{"name": "forced", "ok": False, "detail": "wait"}])
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    assert window.exists() and json.loads(window.read_text())["expires"] == until


def test_a_dry_run_writes_no_window(box, window, monkeypatch):
    seen = []
    monkeypatch.setattr(pr, "ready", lambda *a, **k: seen.append(window.exists()) or [])
    run("deploy-run", "--owner-ok", "go", "--dry-run")
    assert seen == [False] and not window.exists()


def test_scripts_path_is_this_tree():
    assert Path(pqt.__file__).resolve().parent == Path(cc.__file__).resolve().parent


def test_the_owners_slash_deploy_is_the_deploy_quote(transcript):
    with open(transcript, "a") as f:
        f.write(line(origin={"kind": "human"},
                     message={"content": "<command-message>deploy</command-message>\n<command-name>/deploy</command-name>"})
                + "\n")
        f.write(line(isMeta=True, message={"content": [{"type": "text", "text": "The owner typed `/deploy`: …"}]}) + "\n")
    assert pqt.owner_said("/deploy", [ME])[0] == "ok"


def test_a_quote_wait_finds_words_written_after_the_launch(transcript, capsys):
    """deploy_launch.sh: Claude Code writes the owner's /deploy line only after the skill's launcher returned."""
    polls = []

    def late(seconds):
        polls.append(seconds)
        if len(polls) == 2:
            with open(transcript, "a") as f:
                f.write(line(origin={"kind": "human"}, message={"content": "<command-name>/deploy</command-name>"}) + "\n")
    assert pqt.check("/deploy", "deploy-run", wait_s=30, sleep=late) is True
    assert len(polls) == 2
    assert pqt.check("never typed", "deploy-run", wait_s=4, sleep=lambda s: None) is False
    assert "not in this session's own messages" in capsys.readouterr().err


def test_the_deploy_skill_quotes_slash_deploy_and_the_launcher_waits():
    root = Path(cc.__file__).resolve().parent.parent
    assert 'deploy_launch.sh "/deploy"' in (root / ".claude" / "commands" / "deploy.md").read_text()
    assert "CC_QUOTE_WAIT_S=" in (root / "scripts" / "deploy_launch.sh").read_text()
