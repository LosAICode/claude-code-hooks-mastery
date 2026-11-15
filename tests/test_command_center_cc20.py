# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC20: a deploy request names the one live /cc session to message (or says queued), and carries its verify state
and proof cost; Needs you and deploy-ready sum the proof costs of the queued requests."""
import json
import os
from pathlib import Path

import pytest

import command_center as cc
import session_tracker as st
from test_command_center_cc18 import add, out_of, section, tracker  # noqa: F401
from test_prompt_join import iso, session, write_sessions
from test_prompt_status_folders import tree  # noqa: F401  (tree: fixture)

ME = "aaaa1111-0000-0000-0000-000000000001"
CC = "cccc3333-0000-0000-0000-000000000003"
OTHER = "dddd4444-0000-0000-0000-000000000004"
DEAD_PID = 4_194_000  # above any pid this box hands out (pid_max 4194304) and never ours


def reqs():
    f = tracker() / "deploys" / "requests.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.exists() else []


@pytest.fixture
def names(tmp_path, monkeypatch):
    """The Claude Code sessions dir (``<pid>.json``: sessionId, name): each fixture session gets a live pid."""
    d = tmp_path / "claude-sessions"
    d.mkdir()
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(d))
    monkeypatch.setenv("CLAUDE_SESSION_ID", ME)

    def put(sid, name, pid=None):
        pid = os.getpid() if pid is None else pid
        (d / f"{pid}-{sid[:4]}.json").write_text(json.dumps({"pid": pid, "sessionId": sid, "name": name}))
    return put


def sessions(*rows):
    write_sessions(tracker(), list(rows))


REQ = ("--verify", "PASS", "--proof-cost", "0")


# --- 1. one target ---------------------------------------------------------------------------------------------------


def test_request_names_no_session_even_when_one_holds_cc(tree, names, capsys):
    """CC40 Do 5 (was CC20's one target): a request only queues; the verdict comes to the requester's inbox."""
    add(tree, "Zeta", "Q", "on-main")
    sessions(session(ME), session(OTHER, cc_at=iso(30)), session(CC, cc_at=iso(10)))
    names(ME, "zeta-q-session")
    names(OTHER, "older cc")
    names(CC, "Command Center")
    out = out_of(capsys, "request", "zeta/Q", *REQ)
    assert "queued" in out and "send to" not in out and "Command Center" not in out
    [r] = reqs()
    assert "target" not in r


def test_a_session_that_never_ran_cc_is_never_the_target(tree, names, capsys):
    add(tree, "Zeta", "Q", "on-main")
    sessions(session(ME), session(OTHER))
    names(OTHER, "prompts pending only")
    out = out_of(capsys, "request", "zeta/Q", *REQ)
    assert "queued: the owner reads /cc" in out and "send to" not in out and "SendMessage" not in out
    assert "target" not in reqs()[0]


@pytest.mark.parametrize("why", ["ended", "stale", "dead pid", "no name entry", "the requester itself"])
def test_no_live_holder_means_queued(tree, names, capsys, why):
    add(tree, "Zeta", "Q", "on-main")
    if why == "ended":
        sessions(session(ME), session(CC, state="ended", cc_at=iso(10)))
        names(CC, "Command Center")
    elif why == "stale":  # CC26 Do 3: stale AND its process gone (a running one is live, see below)
        sessions(session(ME), session(CC, seen=60 * 5, cc_at=iso(60 * 5)))
        names(CC, "Command Center", pid=DEAD_PID)
    elif why == "dead pid":
        sessions(session(ME), session(CC, cc_at=iso(10)))
        names(CC, "Command Center", pid=DEAD_PID)
    elif why == "no name entry":
        sessions(session(ME), session(CC, cc_at=iso(10)))
    else:
        sessions(session(ME, cc_at=iso(1)))
        names(ME, "me")
    out = out_of(capsys, "request", "zeta/Q", *REQ)
    assert "queued: the owner reads /cc" in out and "send to" not in out


def test_a_stale_holder_whose_process_runs_still_holds(tree, names, capsys):
    """CC26 Do 3: L16's holder waited on the owner past 2 h and was counted dead while its session was open."""
    add(tree, "Zeta", "Q", "on-main")
    sessions(session(ME), session(CC, state="waiting_on_owner", seen=60 * 5, cc_at=iso(60 * 5)))
    names(CC, "Command Center")
    out = out_of(capsys, "request", "zeta/Q", *REQ)  # CC40: the holder is still live (cc_holder), but never named
    assert "queued" in out and "send to" not in out


# --- 2. required fields ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("args", [
    ("--proof-cost", "0"),
    ("--verify", "PASS"),
    ("--verify", "maybe", "--proof-cost", "0"),
    ("--verify", "PASS", "--proof-cost", "-1"),
    ("--verify", "PASS", "--proof-cost", "lots"),
])
def test_request_refuses_without_verify_and_a_proof_cost(tree, names, capsys, args):
    add(tree, "Zeta", "Q", "on-main")
    sessions(session(ME))
    with pytest.raises(SystemExit) as e:
        cc.main(["request", "zeta/Q", *args])
    assert e.value.code == 2
    assert reqs() == []


def test_verify_and_cost_are_stored_and_shown(tree, names, capsys):
    add(tree, "Zeta", "Q", "on-main")
    sessions(session(ME))
    out_of(capsys, "request", "zeta/Q", "--verify", "diff-only", "--proof-cost", "0.05", "--note", "web x3")
    [r] = reqs()
    assert r["verify"] == "diff-only" and r["proof_cost"] == 0.05
    block = section(out_of(capsys), "Needs you (1)")
    assert "verify diff-only · proof 0.05 cr" in block
    assert "verify diff-only" in out_of(capsys, "requests") and "proof 0.05 cr" in out_of(capsys, "requests")


# --- 3. total before OK ----------------------------------------------------------------------------------------------


def test_needs_you_sums_the_proof_costs_of_the_queued_requests(tree, names, capsys):
    add(tree, "Zeta", "Q", "on-main")
    add(tree, "Zeta", "R", "on-main")
    sessions(session(ME))
    out_of(capsys, "request", "zeta/Q", "--verify", "PASS", "--proof-cost", "0")
    out_of(capsys, "request", "zeta/R", "--verify", "none", "--proof-cost", "0.05")
    block = section(out_of(capsys, "--full"), "Needs you (2)")
    assert "proofs: 2, 0.05 credits in all" in block


def test_an_old_request_without_a_cost_is_counted_as_such(tree, names, capsys):
    import prompt_requests as pq

    add(tree, "Zeta", "Q", "on-main")
    add(tree, "Zeta", "R", "on-main")
    sessions(session(ME))
    out_of(capsys, "request", "zeta/Q", "--verify", "PASS", "--proof-cost", "0.1")
    pq.add("zeta/R", "old", ME)
    assert "proofs: 2, 0.1 credits in all, 1 without a cost" in section(out_of(capsys, "--full"), "Needs you (2)")


def test_proof_total_text():
    assert cc.proof_total([]) is None
    assert cc.proof_total([{"proof_cost": 0}, {"proof_cost": 0}]) == "proofs: 2, 0 credits in all"
    assert cc.proof_total([{"proof_cost": 0.02}, {"proof_cost": 0.03}]) == "proofs: 2, 0.05 credits in all"


def test_deploy_ready_answer_shows_the_requests_verify_cost_and_the_total():
    rows = [{"id": "r1", "prompt": "zeta/Q", "verify": "PASS", "proof_cost": 0.05}, {"id": "r2", "proof_cost": 0}]
    lines = cc.request_lines(rows, rows[0])
    assert "request r1 (zeta/Q): verify PASS · proof 0.05 cr" in lines
    assert "proofs: 2, 0.05 credits in all" in lines


# --- 4. who holds /cc (session tracker) ------------------------------------------------------------------------------


def _apply(event, payload):
    data = {"session_id": CC, "worktree": "/nowhere", "last_cwd": "/nowhere"}
    st.apply_event(data, event, {"session_id": CC, "cwd": "/nowhere", **payload}, {}, git=lambda *a, **k: (0, ""))
    return data


@pytest.mark.parametrize("prompt", ["/cc", "  /command-center --all", "<command-name>/cc</command-name>"])
def test_running_cc_marks_the_session(prompt):
    assert _apply("UserPromptSubmit", {"prompt": prompt}).get("cc_at")


@pytest.mark.parametrize("prompt", ["/cc-top", "look at /cc later", "run Documentation/Prompts/x.md"])
def test_other_prompts_do_not(prompt):
    assert not _apply("UserPromptSubmit", {"prompt": prompt}).get("cc_at")


@pytest.mark.parametrize("command,marks", [
    ("python3 /opt/claude-code-hooks-mastery/scripts/command_center.py deploy-ready --answer x", True),
    ("cd /opt && python3 scripts/command_center.py --now 2026-01-01T00:00:00 deploy-run --owner-ok 'yes'", True),
    ("python3 scripts/command_center.py set ops/CC20 on-main", False),
    ("python3 scripts/command_center.py request ops/CC20 --verify PASS --proof-cost 0", False),
    ("python3 scripts/command_center.py", False),
    ("echo deploy-ready", False),
])
def test_deploy_ready_and_deploy_run_mark_the_session(command, marks):
    data = _apply("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": command}})
    assert bool(data.get("cc_at")) is marks


def test_the_restart_gate_message_names_the_new_flags():
    assert "--verify" in st.RESTART_BLOCK_REASON and "--proof-cost" in st.RESTART_BLOCK_REASON


def test_docs_name_the_flags():
    doc = (Path(__file__).resolve().parent.parent / "docs" / "command-center.md").read_text()
    assert "--verify" in doc and "--proof-cost" in doc and "queued: the owner reads /cc" in doc
