"""CC138: the session feed, a scrubbed and bounded "what is this session doing" record built from the tail of its
transcript (scripts/session_feed.py), written by the PostToolUse and Stop hooks."""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

import prompt_asks
import session_feed as sf
import session_tracker as st
from conftest import ROOT, commit_file, write_config
from test_board_gate import cfg_for, session as gate_session

SID = "feed1234-0000-0000-0000-000000000000"
TS = "2026-12-08T10:00:00.000Z"


@pytest.fixture(autouse=True)
def private_tracker(tracker_env):
    """Every test here keeps the tracker (its log, its asks) in tmp."""
    tracker_env.mkdir(parents=True, exist_ok=True)
    return tracker_env


def assistant(block, side=False, model="claude-opus-5-5", effort="medium", ts=TS):
    return {"type": "assistant", "timestamp": ts, "isSidechain": side, "effort": effort,
            "message": {"model": model, "content": [block]}}


def say(text, **kw):
    return assistant({"type": "text", "text": text}, **kw)


def tool(name, tid, **given):
    return assistant({"type": "tool_use", "id": tid, "name": name, "input": given})


def result(tid, content="done", error=False):
    return {"type": "user", "timestamp": TS, "isSidechain": False,
            "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": content,
                                     "is_error": error}]},
            "toolUseResult": {"stdout": "TOOLUSERESULT-MARKER", "stderr": ""}}


def transcript(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


def payload(path, **kw):
    return {"session_id": SID, "transcript_path": str(path), "hook_event_name": "PostToolUse", **kw}


def test_each_tool_becomes_a_step_of_its_kind(tmp_path):
    rows = [
        say("Looking at the hooks now."),
        tool("Bash", "t1", command="git -C /x status\nsecond line", description="Show status"),
        tool("Edit", "t2", file_path="/w/a.py", old_string="a", new_string="b"),
        tool("Write", "t3", file_path="/w/b.py", content="x"),
        tool("NotebookEdit", "t4", notebook_path="/w/n.ipynb", new_source="x"),
        tool("Read", "t5", file_path="/w/c.py"),
        tool("Grep", "t6", pattern="def main", path="/w"),
        tool("Glob", "t7", pattern="**/*.py"),
        tool("Agent", "t8", description="Build the feed", prompt="long prompt"),
        tool("Task", "t9", description="Old style agent", prompt="p"),
        tool("AskUserQuestion", "t10", questions=[{"question": "Which one?"}]),
        tool("Bash", "t11", command="python3 scripts/command_center.py ask a/B1 --kind plan", description="Ask owner"),
        tool("ScheduleWakeup", "t12", delaySeconds=60, reason="wait for tests"),
        tool("Monitor", "t13", description="watch the run"),
        tool("WebSearch", "t14", query="something"),
    ]
    steps = sf.steps_from(transcript(tmp_path / "t.jsonl", rows))
    assert [s["kind"] for s in steps] == ["say", "run", "edit", "edit", "edit", "read", "read", "read", "agent",
                                          "agent", "ask", "ask", "wait", "wait", "run"]
    assert steps[0]["text"] == "Looking at the hooks now."
    assert steps[1]["text"] == "Show status\ngit -C /x status"
    assert steps[2]["text"] == "/w/a.py" and steps[4]["text"] == "/w/n.ipynb" and steps[5]["text"] == "/w/c.py"
    assert "def main" in steps[6]["text"] and steps[7]["text"] == "**/*.py"
    assert steps[8]["text"] == "Build the feed"
    assert "Which one?" in steps[10]["text"]
    assert steps[14]["text"].startswith("WebSearch")
    assert all(s["at"] == TS for s in steps)
    assert "second line" not in json.dumps(steps)


def test_a_result_reads_ok_or_failed_with_its_first_line_only(tmp_path):
    rows = [tool("Bash", "a", command="true", description="ok one"), result("a", "line one\nline two"),
            tool("Bash", "b", command="false", description="bad one"),
            result("b", [{"type": "text", "text": "\nExit code 1\nTraceback: more"}], error=True),
            tool("Read", "c", file_path="/w/x.py")]
    steps = sf.steps_from(transcript(tmp_path / "t.jsonl", rows))
    assert steps[0]["result"] == "ok"
    assert steps[1]["result"] == "failed: Exit code 1"
    assert "result" not in steps[2]
    assert "line one" not in json.dumps(steps) and "Traceback" not in json.dumps(steps)


def test_only_the_last_twenty_steps_are_kept(tmp_path):
    rows = [say(f"step {i}") for i in range(30)]
    steps = sf.steps_from(transcript(tmp_path / "t.jsonl", rows))
    assert len(steps) == 20
    assert steps[0]["text"] == "step 10" and steps[-1]["text"] == "step 29"


def test_text_is_cut_to_three_lines_and_300_characters(tmp_path):
    rows = [say("one\ntwo\nthree\nfour\nfive"), say("x" * 1000),
            tool("Bash", "a", command="false", description="d"), result("a", "E" * 900 + "\nnext", error=True)]
    steps = sf.steps_from(transcript(tmp_path / "t.jsonl", rows))
    assert steps[0]["text"] == "one\ntwo\nthree"
    assert len(steps[1]["text"]) <= 300
    assert "\n" not in steps[2]["result"] and len(steps[2]["result"]) <= 300


def test_sidechain_thinking_and_messageless_lines_never_become_steps(tmp_path):
    rows = [say("SIDECHAIN-MARKER", side=True), assistant({"type": "thinking", "thinking": "THINKING-MARKER"}),
            {"type": "last-prompt", "lastPrompt": "LASTPROMPT-MARKER"},
            {"type": "system", "content": "SYSTEM-MARKER"}, say("kept")]
    steps = sf.steps_from(transcript(tmp_path / "t.jsonl", rows))
    assert [s["text"] for s in steps] == ["kept"]


def test_last_prompt_and_tool_use_result_never_reach_the_feed(tmp_path):
    rows = [{"type": "last-prompt", "lastPrompt": "LASTPROMPT-MARKER"},
            tool("Bash", "a", command="ls", description="list"), result("a", "fine")]
    path = transcript(tmp_path / "t.jsonl", rows)
    sf.write_for(payload(path))
    text = (Path(os.environ["CC_WATCH_DIR"]) / f"{SID[:8]}.json").read_text()
    assert "LASTPROMPT-MARKER" not in text and "TOOLUSERESULT-MARKER" not in text
    assert "list" in text


def test_a_large_transcript_is_read_from_its_tail_only(tmp_path):
    big = tmp_path / "big.jsonl"
    filler = json.dumps({"type": "system", "content": "f" * 900}) + "\n"
    with open(big, "w") as f:
        f.write(json.dumps(say("EARLY-MARKER")) + "\n")
        f.write(filler * 60_000)  # ~55 MB
        f.write(json.dumps(say("BEFORE-THE-TAIL-MARKER")) + "\n")
        f.write(filler * 80)  # ~72 KB: more than the 64 KB tail
        f.write(json.dumps(say("newest")) + "\n")
    assert big.stat().st_size >= 50_000_000
    start = time.perf_counter()
    sf.write_for(payload(big))
    took = time.perf_counter() - start
    doc = sf.read(SID[:8])
    assert [s["text"] for s in doc["steps"]] == ["newest"]
    assert "EARLY-MARKER" not in json.dumps(doc) and "BEFORE-THE-TAIL-MARKER" not in json.dumps(doc)
    assert took < 0.15, f"write_for took {took * 1000:.0f} ms"


def test_build_has_exactly_the_agreed_fields(tmp_path, tracker_env):
    repo = tmp_path / "proj"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "CC138.md").write_text("---\nmodule: command-center\nid: CC138\nstatus: running\n---\n# x\n")
    write_config(tmp_path, {"prompts": {"repo": str(repo)}})
    st.write_session({"session_id": SID, "state": "working", "worktree": "/wt/cc138",
                      "prompt_file": "docs/CC138.md", "transcript_path": transcript(tmp_path / "t.jsonl", [
                          say("old", model="claude-fable-5-2", effort="high"),
                          tool("Bash", "a", command="ls", description="List files")])})
    doc = sf.build({"session_id": SID})
    assert set(doc) == {"now", "waits", "steps", "ref", "model", "effort", "tty", "worktree", "sid", "written_at"}
    assert doc["now"] == "run: List files"
    assert doc["waits"] == "nothing"
    assert doc["ref"] == "command-center/CC138"
    assert (doc["model"], doc["effort"]) == ("claude-opus-5-5", "medium")
    assert doc["worktree"] == "/wt/cc138" and doc["sid"] == SID
    assert isinstance(doc["tty"], str) and doc["written_at"]


def test_a_session_without_a_prompt_has_an_empty_ref(tmp_path):
    doc = sf.build(payload(transcript(tmp_path / "t.jsonl", [say("hi")])))
    assert doc["ref"] == "" and doc["now"] == "say: hi"


def test_waits_reads_each_state():
    base = {"session_id": SID, "last_seen": "2026-12-08T10:00:00+00:00"}
    assert sf.waits_of({**base, "state": "working"}, "") == "nothing"
    assert sf.waits_of(None, "") == "nothing"
    assert sf.waits_of({**base, "state": "waiting_on_owner", "waiting_reason": "Bash"}, "") == "permission: Bash"
    assert sf.waits_of({**base, "state": "idle"}, "") == "idle since 2026-12-08T10:00:00+00:00"
    by_sid = prompt_asks.add("a/B1", SID, "plan", text="plan?")
    assert sf.waits_of({**base, "state": "idle"}, "") == f"owner ask {by_sid['id']}"
    prompt_asks.answer(by_sid["id"], "ok", "approve")
    by_ref = prompt_asks.add("command-center/CC138", "other-session", "question", text="q?")
    assert sf.waits_of({**base, "state": "working"}, "command-center/CC138") == f"owner ask {by_ref['id']}"


def test_write_for_writes_one_private_file_atomically(tmp_path):
    sf.write_for(payload(transcript(tmp_path / "t.jsonl", [say("hello")])))
    d = Path(os.environ["CC_WATCH_DIR"])
    assert sorted(p.name for p in d.iterdir()) == [f"{SID[:8]}.json"]
    f = d / f"{SID[:8]}.json"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert json.loads(f.read_text())["steps"][0]["text"] == "hello"
    assert sf.read(SID[:8])["sid"] == SID
    assert sf.read("nothere0") is None


def test_a_new_feed_folder_is_made_private(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_WATCH_DIR", str(tmp_path / "desk" / "watch"))
    sf.write_for(payload(transcript(tmp_path / "t.jsonl", [say("hello")])))
    assert stat.S_IMODE((tmp_path / "desk" / "watch").stat().st_mode) == 0o700


def test_the_feed_folder_is_the_desk_folders_watch(tmp_path, monkeypatch):
    monkeypatch.delenv("CC_WATCH_DIR")
    write_config(tmp_path, {"prompts": {"conduct": {"desk": {"dir": str(tmp_path / "desk")}}}})
    assert sf.feed_dir() == tmp_path / "desk" / "watch"
    write_config(tmp_path, {})
    assert sf.feed_dir() == Path("/opt/neurogenserver/var/cc-desk/watch")


def test_prune_keeps_fresh_files_and_removes_day_old_ones():
    d = Path(os.environ["CC_WATCH_DIR"])
    (d / "fresh000.json").write_text("{}")
    (d / "old00000.json").write_text("{}")
    day_ago = time.time() - 86_400 - 60
    os.utime(d / "old00000.json", (day_ago, day_ago))
    assert sf.prune() == ["old00000.json"]
    assert sorted(p.name for p in d.iterdir()) == ["fresh000.json"]


def test_write_for_never_raises_or_prints(tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setenv("CC_WATCH_DIR", str(blocker / "watch"))
    assert sf.write_for(payload(transcript(tmp_path / "t.jsonl", [say("hello")]))) is None
    assert sf.write_for({"session_id": None, "transcript_path": 5}) is None
    assert capsys.readouterr() == ("", "")
    assert "session_feed" in (Path(os.environ["SESSION_TRACKER_DIR"]) / "tracker.log").read_text()


# --- the hooks ------------------------------------------------------------------------------------------------------

def run_hook(name, data, cwd, *args):
    return subprocess.run([sys.executable, str(ROOT / ".claude" / "hooks" / name), *args], input=json.dumps(data),
                          capture_output=True, text=True, cwd=cwd, timeout=60)


def test_a_post_tool_use_run_writes_the_feed_file(tmp_path):
    path = transcript(tmp_path / "t.jsonl", [tool("Bash", "a", command="ls", description="List files")])
    r = run_hook("post_tool_use.py", {**payload(path), "tool_name": "Bash", "tool_input": {"command": "ls"}},
                 tmp_path)
    assert (r.returncode, r.stdout) == (0, "")
    doc = json.loads((Path(os.environ["CC_WATCH_DIR"]) / f"{SID[:8]}.json").read_text())
    assert doc["now"] == "run: List files"


@pytest.fixture
def broken_feed(tmp_path, monkeypatch):
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setenv("CC_WATCH_DIR", str(blocker / "watch"))
    bad = tmp_path / "bad.jsonl"
    bad.write_bytes(b"\x00\xff not json\n{\"type\": \"assistant\", \"message\": 7}\n")
    return bad


def test_a_failing_feed_never_changes_the_post_tool_use_hook(tmp_path, broken_feed):
    r = run_hook("post_tool_use.py", {**payload(broken_feed), "tool_name": "Bash", "tool_input": {}}, tmp_path)
    assert (r.returncode, r.stdout) == (0, "")
    assert "session_feed" not in r.stderr and "Traceback" not in r.stderr


def test_a_failing_feed_never_changes_the_stop_hooks_exit_status_or_stdout(tmp_path, repo, monkeypatch):
    write_config(tmp_path, cfg_for(repo))
    sha = commit_file(repo, "modules/a.py", "x", "code")
    stop_session = gate_session(repo, [sha])
    st.write_session(stop_session)
    path = transcript(tmp_path / "t.jsonl", [say("done")])
    data = {"session_id": stop_session["session_id"], "stop_hook_active": False, "transcript_path": path}
    good = run_hook("stop.py", data, tmp_path)
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setenv("CC_WATCH_DIR", str(blocker / "watch"))
    (tmp_path / "t.jsonl").write_bytes(b"\x00\xff not json\n")
    st.write_session(stop_session)  # the gate fires once per session: the same session again
    bad = run_hook("stop.py", data, tmp_path)
    assert good.returncode == bad.returncode == 0
    assert good.stdout == bad.stdout
    assert json.loads(bad.stdout)["decision"] == "block"
    assert "session_feed" not in bad.stderr and "Traceback" not in bad.stderr
