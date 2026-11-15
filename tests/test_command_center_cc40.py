# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC40 (2026-11-14): a session inbox. The commands write their own ``Tell:`` lines, verdicts and restart-window
notices into ``<tracker>/inbox/<session id>.jsonl``; UserPromptSubmit and SessionStart print what is unread (once),
PreToolUse (Bash) prints an unread restart-window notice mid-turn. ``request`` only queues (no recipient session), a
shipped prompt owes its proof whether its holder is live or not, and a follow-up request survives ``set``."""
import json
import multiprocessing
import os
import subprocess
import sys
from pathlib import Path

import pytest

import command_center as cc
import prompt_center as pc
import prompt_inbox as inbox
import prompt_requests as pq
from test_command_center_cc9 import LIVE_SID, NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_prompt_join import session, write_sessions

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / ".claude" / "hooks"
OTHER = "bbbb2222-0000-0000-0000-000000000002"


@pytest.fixture
def names(tmp_path, monkeypatch):
    """The Claude Code sessions dir: each fixture session gets this process's (live) pid and a name."""
    d = tmp_path / "claude-sessions"
    d.mkdir()
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(d))

    def put(sid, name, former=()):
        (d / f"{os.getpid()}-{sid[:4]}.json").write_text(json.dumps(
            {"pid": os.getpid(), "sessionId": sid, "name": name, "formerNames": list(former)}))
    return put


@pytest.fixture
def two(box, tmp_path, names):
    """Two live scratch sessions: LIVE_SID holds A1 (renamed since), OTHER is a bystander; the window file is set."""
    write_sessions(tmp_path / "tracker", [session(LIVE_SID, name="a04b-lander", seen=1), session(OTHER, seen=1)])
    names(LIVE_SID, "a04b-renamed", former=["a04b-lander"])
    names(OTHER, "bystander")
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["restart_window"] = str(tmp_path / "restart-window")
    (tmp_path / "config.json").write_text(json.dumps(c))
    return box


def kinds(sid):
    return [(r["kind"], r["text"]) for r in inbox.unread(sid)]


# --- 1. deploy-run writes the inbox, by session id ----------------------------------------------------------------

def test_deploy_runs_tell_lands_in_the_holders_inbox_after_a_rename(two, capsys):
    assert run("deploy-run", "--owner-ok", "owner: ship A1 and A2", "--no-commit") == 0, capsys.readouterr()
    out = capsys.readouterr().out
    got = kinds(LIVE_SID)
    assert any(k == "proof" and "agents/A1" in t and "probe 320 sees 200" in t for k, t in got), got
    assert any(k == "window" and "restart window open" in t for k, t in got), got
    assert any(k == "window" and "deploy done" in t for k, t in got), got
    assert any(k == "window" and "deploy done" in t for k, t in kinds(OTHER))
    assert not any(k == "proof" for k, _ in kinds(OTHER))
    assert "Tell: a04b-renamed · agents/A1 · owes: probe 320 sees 200 (delivered to inbox)" in out
    assert not (inbox.inbox_dir() / "a04b-renamed.jsonl").exists()


# --- 2-4. the hooks read it once ------------------------------------------------------------------------------------

def hook(name, payload, tmp_path, *flags):
    env = {**os.environ, "CC_MORNING_SUMMARY": "0", "CLAUDE_PROJECT_DIR": str(tmp_path)}
    return subprocess.run([sys.executable, str(HOOKS / name), *flags], input=json.dumps(payload), text=True,
                          capture_output=True, cwd=tmp_path, env=env, timeout=60)


def context_of(res):
    if not res.stdout.strip():
        return ""
    try:
        return json.loads(res.stdout)["hookSpecificOutput"]["additionalContext"]
    except (ValueError, KeyError):
        return res.stdout


def test_user_prompt_submit_prints_an_unread_message_once(tracker_env, tmp_path):
    inbox.send(OTHER, "proof", "agents/A1 is live; proof owed: probe 320 sees 200")
    payload = {"session_id": OTHER, "prompt": "hello", "hook_event_name": "UserPromptSubmit", "cwd": str(tmp_path)}
    first = hook("user_prompt_submit.py", payload, tmp_path, "--log-only")
    assert first.returncode == 0 and "probe 320 sees 200" in first.stdout, first
    second = hook("user_prompt_submit.py", payload, tmp_path, "--log-only")
    assert second.returncode == 0 and "probe 320 sees 200" not in second.stdout


def test_user_prompt_submit_shows_ten_newest_last_and_names_the_rest(tracker_env, tmp_path):
    for i in range(12):
        inbox.send(OTHER, "proof", f"message {i:02d}", now=1_800_000_000 + i)
    res = hook("user_prompt_submit.py", {"session_id": OTHER, "prompt": "x"}, tmp_path, "--log-only")
    out = res.stdout
    assert "+2 more:" in out and "inbox --mine" in out
    assert "message 00" not in out and "message 01" not in out
    assert out.index("message 02") < out.index("message 11")
    assert inbox.unread(OTHER) == []


@pytest.mark.parametrize("source", ["startup", "resume", "clear"])
def test_session_start_prints_unread_messages(tracker_env, tmp_path, source):
    inbox.send(OTHER, "window", "deploy done: commits to main are open again")
    payload = {"session_id": OTHER, "source": source, "hook_event_name": "SessionStart"}
    res = hook("session_start.py", payload, tmp_path)
    assert res.returncode == 0 and "deploy done" in context_of(res), res
    assert "deploy done" not in context_of(hook("session_start.py", payload, tmp_path))


def test_pre_tool_use_bash_gets_only_a_window_message_once(tracker_env, tmp_path):
    inbox.send(OTHER, "window", "restart window open until 16:30: no code commits to main until 'deploy done'")
    inbox.send(OTHER, "proof", "agents/A1 is live")
    payload = {"session_id": OTHER, "tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(tmp_path),
               "hook_event_name": "PreToolUse"}
    first = hook("pre_tool_use.py", payload, tmp_path)
    assert first.returncode == 0, first
    data = json.loads(first.stdout)["hookSpecificOutput"]
    assert data["hookEventName"] == "PreToolUse" and "restart window open" in data["additionalContext"]
    assert "permissionDecision" not in data
    assert "agents/A1" not in data["additionalContext"]
    again = hook("pre_tool_use.py", payload, tmp_path)
    assert again.returncode == 0 and "restart window open" not in again.stdout
    assert [r["kind"] for r in inbox.unread(OTHER)] == ["proof"]  # it waits for the next prompt


def test_a_corrupt_inbox_prints_nothing_and_never_blocks(tracker_env, tmp_path):
    inbox.inbox_dir().mkdir(parents=True)
    inbox.inbox_path(OTHER).write_text("{not json\n\x00\x01")
    for name, payload in (("user_prompt_submit.py", {"session_id": OTHER, "prompt": "x"}),
                          ("session_start.py", {"session_id": OTHER, "source": "startup"}),
                          ("pre_tool_use.py", {"session_id": OTHER, "tool_name": "Bash", "tool_input": {"command": "ls"}})):
        res = hook(name, payload, tmp_path, *(["--log-only"] if name == "user_prompt_submit.py" else []))
        assert res.returncode == 0 and "Inbox" not in res.stdout, (name, res)
    inbox.inbox_path(OTHER).unlink()
    inbox.inbox_path(OTHER).mkdir()  # unreadable: a directory where the file goes
    res = hook("user_prompt_submit.py", {"session_id": OTHER, "prompt": "x"}, tmp_path, "--log-only")
    assert res.returncode == 0


# --- 5. concurrent writers -----------------------------------------------------------------------------------------

def _writer(tag, n):
    for i in range(n):
        inbox.send(OTHER, "proof", f"{tag}-{i}")


def test_two_writers_at_once_lose_no_line(tracker_env):
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_writer, args=(t, 150)) for t in ("a", "b")]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
    texts = {r["text"] for r in inbox.load(OTHER)}
    assert len(texts) == 300 and {f"a-{i}" for i in range(150)} <= texts


def test_read_messages_past_14_days_are_pruned_on_write(tracker_env):
    old = inbox.send(OTHER, "proof", "old", now=1_000_000_000)
    inbox.send(OTHER, "proof", "old but unread", now=1_000_000_001)
    inbox.mark_read(OTHER, [old["id"]], now=1_000_000_002)
    inbox.send(OTHER, "proof", "new", now=1_000_000_000 + 15 * 86400)
    assert [r["text"] for r in inbox.load(OTHER)] == ["old but unread", "new"]


# --- 6. request queues, names no recipient -------------------------------------------------------------------------

def test_request_prints_queued_and_names_no_session(two, tmp_path, monkeypatch, capsys):
    write_sessions(tmp_path / "tracker", [session(LIVE_SID, seen=1), session(OTHER, seen=1, cc_at="2026-10-30T15:59:00")])
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    assert run("request", "agents/A1", "--verify", "PASS", "--proof-cost", "0") == 0
    out = capsys.readouterr().out
    assert "queued" in out and "send to" not in out and "SendMessage" not in out and "bystander" not in out
    assert "target" not in pq.load()[0]


def test_deploy_ready_answer_writes_the_requesters_inbox(two, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    assert run("request", "agents/A1", "--verify", "PASS", "--proof-cost", "0") == 0
    rid = pq.load()[0]["id"]
    monkeypatch.setenv("CLAUDE_SESSION_ID", OTHER)
    run("deploy-ready", "--answer", rid)
    out = capsys.readouterr().out
    got = kinds(LIVE_SID)
    assert any(k == "request" and rid in t and ("OK" in t or "WAIT" in t) for k, t in got), (got, out)


# --- 7. proof owed for every shipped prompt ------------------------------------------------------------------------

def test_a_live_holders_shipped_prompt_gets_proof_owed(two, capsys):
    assert run("deploy-run", "--owner-ok", "owner: ship A1 and A2", "--no-commit") == 0, capsys.readouterr()
    meta = pc.parse_frontmatter((two / "docs/Prompts/agents/Agents-A1-X.md").read_text())[0]
    assert meta["status"] == "deployed" and meta.get("proof_owed"), meta


# --- senders: hold, claim --session, set on another's prompt -------------------------------------------------------

def test_hold_and_unhold_write_the_holders_inbox(two, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_SESSION_ID", OTHER)
    assert run("hold", "agents/A1", "--owner", "wait for Monday", "--no-commit") == 0
    assert run("unhold", "agents/A1", "--owner", "let it ship", "--no-commit") == 0
    got = kinds(LIVE_SID)
    assert any(k == "hold" and "wait for Monday" in t for k, t in got) and any(k == "hold" and "unheld" in t for k, t in got)
    assert kinds(OTHER) == []


def test_set_on_a_prompt_another_session_holds_tells_it(two, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_SESSION_ID", OTHER)  # CC41: over a live holder only with --force, told as `forced`
    assert run("set", "agents/A1", "on-branch", "--force", "fixture", "--no-commit") == 0, capsys.readouterr()
    assert any(k == "forced" and "agents/A1" in t and "on-branch" in t for k, t in kinds(LIVE_SID))
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    before = len(inbox.load(LIVE_SID))
    assert run("set", "agents/A1", "on-main", "--no-commit", "--no-tests", "fixture") == 0
    assert len(inbox.load(LIVE_SID)) == before  # its own set: nothing to tell


def test_claim_for_another_session_tells_it(two, monkeypatch, capsys):
    write_prompt(two, "agents/Agents-A3-X.md", {"id": "A3", "status": "pending"})
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    assert run("claim", "agents/A3", "--session", OTHER, "--no-commit") == 0, capsys.readouterr()
    assert any(k == "claim" and "agents/A3" in t for k, t in kinds(OTHER))


# --- follow-up requests survive set --------------------------------------------------------------------------------

def test_a_follow_up_stays_open_through_set_deployed_and_closes_only_with_its_proof(two, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    assert run("request", "agents/A1", "--verify", "PASS", "--proof-cost", "0", "--kind", "follow-up",
               "--note", "install the beat unit") == 0
    assert run("request", "agents/A1", "--verify", "PASS", "--proof-cost", "0") == 0
    rows = pq.load()  # same pinned time: load() orders these two by their random id suffix, so pick by kind
    [fu] = [r for r in rows if r.get("kind") == "follow-up"]
    [plain] = [r for r in rows if r.get("kind") == "deploy"]
    assert run("set", "agents/A1", "deployed", "--no-commit") == 0
    state = {r["id"]: r["state"] for r in pq.load()}
    assert state[plain["id"]] == "done" and state[fu["id"]] == "open"
    assert run("requests", "--close-stale") == 0
    assert {r["id"]: r["state"] for r in pq.load()}[fu["id"]] == "open"
    capsys.readouterr()
    assert run("deploy-plan") == 0
    plan = capsys.readouterr().out
    assert "Follow-up steps" in plan and fu["id"] in plan and "install the beat unit" in plan
    assert run("requests", "--close", fu["id"], "--owner", "done it") == 2  # a follow-up closes with its proof
    assert run("requests", "--close", fu["id"], "--owner", "done it", "--proof", "systemctl is-enabled: enabled") == 0
    row = next(r for r in pq.load() if r["id"] == fu["id"])
    assert row["state"] == "done" and row["proof"] == "systemctl is-enabled: enabled"


def test_requests_reopen_shows_a_closed_request_again(two, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    assert run("request", "agents/A1", "--verify", "PASS", "--proof-cost", "0") == 0
    rid = pq.load()[0]["id"]
    assert run("requests", "--close", rid, "--owner", "close it") == 0
    capsys.readouterr()
    assert run("requests") == 0 and rid not in capsys.readouterr().out
    assert run("requests", "--reopen", rid) == 0
    assert run("requests") == 0 and rid in capsys.readouterr().out
    assert next(r for r in pq.load() if r["id"] == rid)["state"] == "open"


# --- inbox --mine ---------------------------------------------------------------------------------------------------

def test_inbox_mine_lists_this_sessions_messages(two, monkeypatch, capsys):
    inbox.send(OTHER, "proof", "agents/A1 proof owed")
    monkeypatch.setenv("CLAUDE_SESSION_ID", OTHER)
    assert run("inbox", "--mine") == 0
    assert "agents/A1 proof owed" in capsys.readouterr().out
    assert cc.main(["--now", NOW, "inbox"]) == 0  # the owner's inbox stays as it was
