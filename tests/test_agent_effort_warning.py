"""CC132: Fable plans, Opus codes at effort medium.

An Agent call that sends code-writing work from a Fable session must carry ``effort``: without it the subagent
takes the saved per-model level (measured 12-08/12-09). The PreToolUse hook warns with one line (additionalContext) and never blocks.
"""
import json
import os
import subprocess
import sys

import pytest

import agent_effort as st
from conftest import ROOT

SID = "cc132eff-0000-0000-0000-000000000001"


def transcript(tmp_path, model, *, sidechain_model=None):
    lines = [
        {"type": "user", "message": {"role": "user", "content": "run x"}},
        {"type": "assistant", "message": {"model": model, "content": []}, "effort": "medium"},
    ]
    if sidechain_model:  # a subagent's line in the same file must not decide the session's model
        lines.append({"type": "assistant", "isSidechain": True, "message": {"model": sidechain_model}})
    p = tmp_path / "t.jsonl"
    p.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return p


def payload(path, tool_input, tool_name="Agent"):
    return {"session_id": SID, "transcript_path": str(path) if path else None, "tool_name": tool_name,
            "tool_input": tool_input}


CODE_WRITERS = ["builder", "general-purpose", "test-runner", "shield-sentinel", "claude", None]
SILENT_TYPES = ["Explore", "Plan", "claude-code-guide", "code-reviewer", "validator", "ux-ui-reviewer", "web-fetch",
                "statusline-setup", "fork"]


@pytest.mark.parametrize("kind", CODE_WRITERS)
def test_fable_to_a_code_writer_without_effort_warns(tmp_path, kind):
    ti = {"prompt": "do it", "model": "opus"}
    if kind:
        ti["subagent_type"] = kind
    msg = st.agent_effort_warning(payload(transcript(tmp_path, "claude-fable-5-2"), ti))
    assert msg and "effort" in msg and "\n" not in msg.strip()
    assert (kind or "general-purpose") in msg


@pytest.mark.parametrize("kind", SILENT_TYPES)
def test_search_and_review_types_are_silent(tmp_path, kind):
    ti = {"prompt": "look", "subagent_type": kind}
    assert st.agent_effort_warning(payload(transcript(tmp_path, "claude-fable-5-2"), ti)) is None


def test_effort_present_is_silent(tmp_path):
    ti = {"prompt": "do", "subagent_type": "builder", "model": "opus", "effort": "medium"}
    assert st.agent_effort_warning(payload(transcript(tmp_path, "claude-fable-5-2"), ti)) is None


def test_an_opus_session_is_silent(tmp_path):
    ti = {"prompt": "do", "subagent_type": "builder"}
    assert st.agent_effort_warning(payload(transcript(tmp_path, "claude-opus-5-5"), ti)) is None


def test_a_sidechain_line_does_not_decide_the_model(tmp_path):
    ti = {"prompt": "do", "subagent_type": "builder"}
    p = transcript(tmp_path, "claude-fable-5-2", sidechain_model="claude-opus-5-5")
    assert st.agent_effort_warning(payload(p, ti))


@pytest.mark.parametrize("which", ["none", "missing", "garbage"])
def test_no_readable_transcript_is_silent(tmp_path, which):
    path = {"none": None, "missing": tmp_path / "nope.jsonl", "garbage": tmp_path / "g.jsonl"}[which]
    if which == "garbage":
        path.write_text("not json\n{\n")
    ti = {"prompt": "do", "subagent_type": "builder"}
    assert st.agent_effort_warning(payload(path, ti)) is None


def test_other_tools_are_silent(tmp_path):
    p = transcript(tmp_path, "claude-fable-5-2")
    assert st.agent_effort_warning(payload(p, {"command": "ls"}, tool_name="Bash")) is None


def test_a_bad_payload_never_raises():
    assert st.agent_effort_warning({"tool_name": "Agent", "tool_input": "x", "transcript_path": 5}) is None


def run_hook(tmp_path, data):
    env = {**os.environ, "SESSION_TRACKER_DIR": str(tmp_path / "tracker"),
           "SESSION_TRACKER_CONFIG": str(tmp_path / "cfg.json")}
    (tmp_path / "cfg.json").write_text("{}")
    return subprocess.run([sys.executable, str(ROOT / ".claude" / "hooks" / "pre_tool_use.py")],
                          input=json.dumps(data), capture_output=True, text=True, env=env, cwd=tmp_path, timeout=60)


def test_hook_warns_in_additional_context_and_exits_zero(tmp_path):
    p = transcript(tmp_path, "claude-fable-5-2")
    r = run_hook(tmp_path, payload(p, {"prompt": "do", "subagent_type": "builder", "model": "opus"}))
    assert r.returncode == 0
    out = json.loads(r.stdout)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse" and "effort" in ctx


def test_hook_is_silent_for_explore(tmp_path):
    p = transcript(tmp_path, "claude-fable-5-2")
    r = run_hook(tmp_path, payload(p, {"prompt": "find", "subagent_type": "Explore"}))
    assert r.returncode == 0 and r.stdout.strip() == ""
