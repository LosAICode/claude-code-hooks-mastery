"""CC49 (2026-11-22): a context gate in UserPromptSubmit and a cap on SessionStart context. The gate reads the last
assistant ``usage`` from the end of the transcript; at 250k it adds handoff advice (at 320k, firmer), through
``additionalContext``, never by blocking. Any error adds nothing. SessionStart context is capped at 8000 chars."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import context_gate as cg

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / ".claude" / "hooks"
SID = "cc49aaaa-0000-0000-0000-000000000049"
REL = "Documentation/Prompts/Ops/Pending/Ops-CC49-X.md"


def assistant(ctx, model="claude-opus-5-5", sidechain=False):
    third = ctx // 3
    usage = {"input_tokens": ctx - 2 * third, "cache_read_input_tokens": third, "cache_creation_input_tokens": third,
             "output_tokens": 99}
    return {"type": "assistant", "isSidechain": sidechain, "message": {"model": model, "usage": usage, "content": []}}


def write_transcript(path, entries, raw_tail=""):
    path.write_text("".join(json.dumps(e) + "\n" for e in entries) + raw_tail)
    return path


@pytest.fixture
def tracker(tmp_path, monkeypatch):
    """A tracker dir with a config naming the prompt repo; ``claim()`` gives SID a claimed prompt."""
    d = tmp_path / "tracker"
    d.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"prompts": {"repo": "/opt/neurogenserver", "root": "Documentation/Prompts"}}))
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(d))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(cfg))
    monkeypatch.delenv("NEUROGEN_CONTEXT_GATE", raising=False)

    def claim(rel=REL):
        (d / f"{SID}.json").write_text(json.dumps({"session_id": SID, "prompt_file": rel}))
    return claim


# --- 1. the context number -----------------------------------------------------------------------------------------

def test_context_is_the_last_assistant_usage_summed(tmp_path):
    t = write_transcript(tmp_path / "t.jsonl", [assistant(400_000), {"type": "user", "message": {"content": "hi"}},
                                                 assistant(123_456)])
    assert cg.last_context(t) == 123_456


def test_synthetic_and_sidechain_entries_are_skipped(tmp_path):
    t = write_transcript(tmp_path / "t.jsonl", [assistant(260_000), assistant(5, model="<synthetic>"),
                                                 assistant(7, sidechain=True)])
    assert cg.last_context(t) == 260_000


def test_only_the_tail_is_read_past_a_huge_first_line(tmp_path):
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"type": "user", "pad": "x" * 3_000_000}) + "\n" + json.dumps(assistant(270_000)) + "\n")
    assert cg.last_context(t, tail_bytes=64 * 1024) == 270_000


@pytest.mark.parametrize("make", [
    lambda p: p / "missing.jsonl",
    lambda p: write_transcript(p / "bad.jsonl", [], raw_tail="{not json\n[1,2]\n\"s\"\n"),
    lambda p: write_transcript(p / "nousage.jsonl", [{"type": "user", "message": {"content": "hi"}}]),
    lambda p: p,  # a directory, not a file
])
def test_unreadable_or_empty_transcripts_give_none(tmp_path, make):
    assert cg.last_context(make(tmp_path)) is None


def test_a_bad_last_line_falls_back_to_the_call_before(tmp_path):
    t = write_transcript(tmp_path / "t.jsonl", [assistant(300_000)], raw_tail='{"type": "assist')
    assert cg.last_context(t) == 300_000


# --- 2. the advice -------------------------------------------------------------------------------------------------

def test_below_250k_nothing_is_added(tmp_path, tracker):
    tracker()
    t = write_transcript(tmp_path / "t.jsonl", [assistant(249_999)])
    assert cg.gate_text({"session_id": SID, "transcript_path": str(t)}) == ""


def test_at_250k_advice_names_the_claimed_prompt_by_full_path(tmp_path, tracker):
    tracker()
    t = write_transcript(tmp_path / "t.jsonl", [assistant(250_000)])
    text = cg.gate_text({"session_id": SID, "transcript_path": str(t)})
    assert "250k" in text and "reports/STATUS.md" in text and "--progress" in text
    assert f"run /opt/neurogenserver/{REL}" in text
    assert cg.FIRM_TEXT_MARK not in text


def test_at_320k_the_advice_is_firmer(tmp_path, tracker):
    tracker()
    t = write_transcript(tmp_path / "t.jsonl", [assistant(320_000)])
    text = cg.gate_text({"session_id": SID, "transcript_path": str(t)})
    assert cg.FIRM_TEXT_MARK in text and f"run /opt/neurogenserver/{REL}" in text


def test_no_claim_still_advises_with_a_placeholder(tmp_path, tracker):
    t = write_transcript(tmp_path / "t.jsonl", [assistant(260_000)])
    text = cg.gate_text({"session_id": SID, "transcript_path": str(t)})
    assert "run <full path of the prompt>" in text


def test_the_switch_turns_the_gate_off(tmp_path, tracker, monkeypatch):
    tracker()
    monkeypatch.setenv("NEUROGEN_CONTEXT_GATE", "off")
    t = write_transcript(tmp_path / "t.jsonl", [assistant(400_000)])
    assert cg.gate_text({"session_id": SID, "transcript_path": str(t)}) == ""


@pytest.mark.parametrize("payload", [{}, {"transcript_path": None}, {"transcript_path": 5}, None, "x",
                                     {"session_id": SID, "transcript_path": "/nonexistent/t.jsonl"}])
def test_bad_payloads_add_nothing_and_never_raise(tracker, payload):
    assert cg.gate_text(payload) == ""


def test_a_broken_tracker_config_still_advises(tmp_path, tracker, monkeypatch):
    bad = tmp_path / "bad-config.json"
    bad.write_text("{nope")
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(bad))
    t = write_transcript(tmp_path / "t.jsonl", [assistant(260_000)])
    assert "run <full path of the prompt>" in cg.gate_text({"session_id": SID, "transcript_path": str(t)})


# --- 3. the hook end to end ----------------------------------------------------------------------------------------

def run_hook(name, payload, tmp_path, *flags, **env_extra):
    env = {**os.environ, "CC_MORNING_SUMMARY": "0", "CLAUDE_PROJECT_DIR": str(tmp_path), **env_extra}
    return subprocess.run([sys.executable, str(HOOKS / name), *flags], input=json.dumps(payload), text=True,
                          capture_output=True, cwd=tmp_path, env=env, timeout=60)


def test_hook_adds_the_advice_as_additional_context_past_250k(tmp_path, tracker):
    tracker()
    t = write_transcript(tmp_path / "t.jsonl", [assistant(260_000)])
    res = run_hook("user_prompt_submit.py", {"session_id": SID, "prompt": "go on", "transcript_path": str(t)},
                   tmp_path, "--log-only")
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "UserPromptSubmit"
    assert f"run /opt/neurogenserver/{REL}" in out["additionalContext"]
    assert "decision" not in json.loads(res.stdout)


def test_hook_adds_nothing_for_a_fresh_session(tmp_path, tracker):
    tracker()
    t = write_transcript(tmp_path / "t.jsonl", [assistant(10_000)])
    res = run_hook("user_prompt_submit.py", {"session_id": SID, "prompt": "go on", "transcript_path": str(t)},
                   tmp_path, "--log-only")
    assert res.returncode == 0 and res.stdout.strip() == "", res.stdout


# --- 4. SessionStart cap -------------------------------------------------------------------------------------------

@pytest.fixture
def ss():
    sys.path.insert(0, str(HOOKS))
    import session_start
    return session_start


def test_short_session_start_text_is_unchanged(ss):
    assert ss.cap_context("a" * 8000) == "a" * 8000


def test_long_session_start_text_is_capped_with_a_note(ss):
    out = ss.cap_context("b" * 20_000)
    assert len(out) <= 8000 and out.endswith("… truncated: see /cc") and out.startswith("b" * 7000)


def test_session_start_hook_output_obeys_the_cap(tmp_path, tracker):
    """Ten unread 1200-char inbox messages (about 12k chars) still give at most 8000 chars of context."""
    import prompt_inbox
    sid = "cc49bbbb-0000-0000-0000-000000000049"
    for i in range(10):
        prompt_inbox.send(sid, "proof", f"{i} " + "z" * 1200)
    res = run_hook("session_start.py", {"session_id": sid, "source": "resume"}, tmp_path)
    assert res.returncode == 0, res.stderr
    ctx = json.loads(res.stdout)["hookSpecificOutput"]["additionalContext"]
    assert len(ctx) <= 8000 and ctx.endswith("… truncated: see /cc") and ctx.startswith("Inbox (command center)")
