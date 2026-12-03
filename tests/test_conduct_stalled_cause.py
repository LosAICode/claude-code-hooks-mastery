"""CC91: a stalled ask says why its session stopped, and a conductor session's hooks find their programs.

The cause found 2026-12-02: the background daemon a cron tick starts has cron's ``PATH=/usr/bin:/bin``, so every
``uv run`` hook exited 127, no session-tracker file was written and every claim was refused. Transcripts here are
small files in the shape of the real ones; nothing launches."""
import json
import re
import shutil
from pathlib import Path

import pytest

import prompt_asks as pa
import prompt_conduct as pcd

REPO = Path(__file__).resolve().parents[1]
CRON_PATH = "/usr/bin:/bin"
STALLED = "stalled: the session ended its turn with no ask; the prompt is pending. Retry or park?"
UV = "Failed with non-blocking status code: /bin/sh: line 1: uv: command not found"
NO_TRACKER = "Exit code 2\nthis session (c8e7594a) has no live tracker file: pass --session <id or prefix>"
DENIED = "Permission to use Bash has been denied because Claude Code is running in don't ask mode. IMPORTANT: …"


def prompt(text="Approved. Go ahead."):
    return {"type": "user", "message": {"content": text}}


def hook(stderr=UV, code=127):
    return {"type": "attachment", "attachment": {"type": "hook_non_blocking_error", "hookEvent": "PreToolUse",
                                                 "stderr": stderr, "exitCode": code}}


def result(text, error=True):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": text,
                                                     "is_error": error}]}}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    monkeypatch.setattr(pcd, "PROJECTS", tmp_path / "projects")
    (tmp_path / "projects" / "p").mkdir(parents=True)

    def write(sid, *rows):
        (tmp_path / "projects" / "p" / f"{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        return sid
    return write


def test_stalled_ask_names_the_cause(store):
    sid = store("s1", prompt(), hook(), result(NO_TRACKER), hook())
    pa.add("ux/UX19", sid, "question", text=STALLED)
    pcd.name_causes(pa.load())
    text = pa.load()[0]["text"]
    assert text.startswith("stalled: ") and "`uv` was not found" in text[:160]
    assert text.endswith("the prompt is pending. Retry or park?")


def test_unknown_cause_says_so(store):
    store("s1", prompt(), result("fine", error=False))
    pa.add("ops/CC1", "s1", "question", text=STALLED)
    pa.add("ops/CC2", "gone", "question", text=STALLED)
    pa.add("ops/CC3", None, "question", text=STALLED)
    pcd.name_causes(pa.load())
    assert all("cause not known" in a["text"] for a in pa.load())


def test_conductor_settings_path_finds_every_hook_program():
    """The cause itself: the settings' PATH must find what the hook commands run (cron's PATH does not)."""
    env = json.loads((REPO / ".claude" / "conductor-settings.json").read_text())["env"]
    hooks = json.loads((REPO / ".claude" / "settings.json").read_text())["hooks"]
    programs = {h["command"].split()[0] for groups in hooks.values() for g in groups for h in g["hooks"]}
    assert "uv" in programs
    path = env.get("PATH", CRON_PATH)
    if not shutil.which("uv"):
        pytest.skip("uv is not installed on this machine")
    assert [p for p in sorted(programs) if not shutil.which(p, path=path)] == []
    assert path.startswith(CRON_PATH)  # what the sessions resolved before, they resolve the same way


def test_cause_is_set_once_and_the_ask_stays_open(store, monkeypatch):
    sid = store("s1", prompt(), hook(), result(NO_TRACKER))
    pa.add("ux/UX19", sid, "question", text=STALLED)
    pa.add("ux/UX20", sid, "question", text="Which colour?")
    done = pa.add("ux/UX21", sid, "question", text=STALLED)
    pa.answer(done["id"], "Retry", "approve")
    pcd.name_causes(pa.load())
    first = pa.load()
    assert first[0]["answer_kind"] is None and first[0]["applied_at"] is None
    assert first[1]["text"] == "Which colour?" and first[2]["text"] == STALLED
    monkeypatch.setattr(pcd, "stall_cause", lambda sid: pytest.fail("read again"))
    pcd.name_causes(pa.load())
    assert pa.load() == first


def test_an_answer_that_landed_meanwhile_is_left_alone(store):
    sid = store("s1", prompt(), hook())
    row = pa.add("ux/UX19", sid, "question", text=STALLED)
    asks = pa.load()
    pa.answer(row["id"], "Retry", "approve")
    pcd.name_causes(asks)
    assert pa.load()[0]["text"] == STALLED and pa.load()[0]["answer_kind"] == "approve"


def test_dont_ask_refusal_names_the_tool_only(store):
    sid = store("s1", prompt(), hook(), result(DENIED + " psql password=hunter2"))
    cause = pcd.stall_cause(sid)
    assert "Bash" in cause and "don't-ask" in cause and "hunter2" not in cause


def test_the_last_refusal_wins_and_text_that_quotes_one_does_not_count(store):
    assert "`uv`" in pcd.stall_cause(store("s1", prompt(), hook(), result(DENIED), result(NO_TRACKER)))
    assert "don't-ask" in pcd.stall_cause(store("s2", prompt(), hook(), result(NO_TRACKER), result(DENIED)))
    quoted = result("1\tnote: " + DENIED + NO_TRACKER, error=False)
    assert pcd.stall_cause(store("s3", prompt(), quoted)) == "cause not known"


def test_a_refused_claim_with_working_hooks_is_its_own_cause(store):
    cause = pcd.stall_cause(store("s1", prompt(), result(NO_TRACKER)))
    assert "claim was refused" in cause and "hooks" not in cause


def test_only_the_last_turn_counts(store):
    sid = store("s1", prompt(), hook(), result(DENIED), prompt("Retry"), result("ok", error=False))
    assert pcd.stall_cause(sid) == "cause not known"


def test_the_tick_names_causes_after_the_state_is_saved():
    """A failure here must not lose the state: an untracked launch would start again next tick."""
    src = (REPO / "scripts" / "command_center.py").read_text()
    assert re.search(r'pcd\.save_state\(out\["state"\]\)\n\s+try:.*\n\s+pcd\.name_causes\(pa\.load\(\)\)\n\s+except', src)
