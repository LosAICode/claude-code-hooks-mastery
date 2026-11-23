"""CC50 (2026-11-22): every session leaves a handoff draft at SessionEnd and PreCompact (never at Stop):
``reports/handoffs/<sid8>.md`` with the claimed prompt (full path), worktree, branch, commits, the files changed since
the fork point, and the last 5 user asks (200 characters each). Deterministic: no model, no network. A line that
looks like a secret is dropped. Any error writes nothing and the hook still exits 0."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import handoff_draft as hd
from conftest import git, write_config

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / ".claude" / "hooks"
SID = "cc50bbbb-0000-0000-0000-000000000050"
REL = "Documentation/Prompts/Ops/Pending/Ops-CC50-X.md"


def user(text, **kw):
    return {"type": "user", "message": {"role": "user", "content": text}, **kw}


def tool_result():
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "ls output"}]}}


@pytest.fixture
def env(tmp_path, tracker_env, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.py").write_text("a\n")
    git(repo, "add", "a.py")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "ops-cc50")
    (repo / "b.py").write_text("b\n")
    git(repo, "add", "b.py")
    git(repo, "commit", "-q", "-m", "feat: b")
    (repo / "a.py").write_text("a changed, not committed\n")
    prompts_repo = tmp_path / "ng"
    write_config(tmp_path, {"prompts": {"repo": str(prompts_repo), "root": "Documentation/Prompts"}})
    tracker_env.mkdir(parents=True, exist_ok=True)
    record = {"session_id": SID, "prompt_file": REL, "worktree": str(repo), "branch": "ops-cc50",
              "commits": [{"sha": "f" * 40, "subject": "feat: b", "repo": "hooks", "dir": str(repo)}]}
    (tracker_env / f"{SID}.json").write_text(json.dumps(record))
    transcript = tmp_path / "t.jsonl"
    entries = [user(f"ask number {i}") for i in range(1, 5)]
    entries += [tool_result(), user("<system-reminder>not an ask</system-reminder>"),
                user("meta", isMeta=True), user("side", isSidechain=True),
                user([{"type": "text", "text": "<command-name>/cc</command-name>"},
                      {"type": "text", "text": "run the CC50 prompt " + "x" * 400}]),
                user("export OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456"),
                user("the last ask")]
    transcript.write_text("".join(json.dumps(e) + "\n" for e in entries))
    out = tmp_path / "handoffs"
    monkeypatch.setenv("HANDOFF_DIR", str(out))
    return {"repo": repo, "ng": prompts_repo, "transcript": transcript, "out": out, "tracker": tracker_env}


def payload(env, **kw):
    return {"session_id": SID, "transcript_path": str(env["transcript"]), "cwd": str(env["repo"]), **kw}


def test_draft_has_prompt_worktree_branch_commits(env):
    path = hd.write(payload(env), "SessionEnd")
    assert path == env["out"] / "cc50bbbb.md"
    text = path.read_text()
    assert SID in text
    assert str(env["ng"] / REL) in text
    assert str(env["repo"]) in text and "ops-cc50" in text
    assert "fffffffff" in text and "feat: b" in text


def test_files_changed_since_fork_point_include_uncommitted(env):
    text = hd.write(payload(env), "SessionEnd").read_text()
    files = text.split("## Files changed", 1)[1].split("##", 1)[0]
    assert "b.py" in files and "a.py" in files


def test_last_five_real_asks_200_chars_each(env):
    text = hd.write(payload(env), "PreCompact").read_text()
    asks = text.split("## Last user asks", 1)[1]
    lines = [ln for ln in asks.splitlines() if ln[:2].rstrip(".").isdigit()]
    assert len(lines) == 4  # 5 asks, the one holding a key is dropped
    assert "the last ask" in lines[-1]
    assert "ask number 1" not in asks
    for bad in ("not an ask", "meta", "side", "ls output", "/cc</command-name>"):
        assert bad not in asks
    cc50 = next(ln for ln in lines if "run the CC50 prompt" in ln)
    assert len(cc50.split(". ", 1)[1]) <= 200


def test_secret_lines_dropped(env):
    (env["repo"] / "token=ghp_abcdefghijklmnopqrstuvwxyz0123.txt").write_text("x")
    git(env["repo"], "add", ".")
    text = hd.write(payload(env), "SessionEnd").read_text()
    assert "sk-abcdefghij" not in text
    assert "ghp_" not in text
    for s in ("sk-ant-api03-abcdefghijklmnop", "AKIAABCDEFGHIJKLMNOP", "Bearer abcdefghijklmnopqrstu",
              "password: hunter22hunter", "xoxb-1234-5678", "-----BEGIN RSA PRIVATE KEY-----", "rk_live_abcdefgh123",
              "whsec_abcdefghijk"):
        assert hd.is_secret(s), s
    assert not hd.is_secret("the token budget for this session")


def test_own_file_only_and_other_sessions_kept(env):
    other = env["out"] / "cc50bbbb.md"
    env["out"].mkdir(parents=True)
    other.write_text("# Handoff draft cc50bbbb\nsession: cc50bbbb-ffff-ffff-ffff-ffffffffffff\n")
    path = hd.write(payload(env), "SessionEnd")
    assert path == env["out"] / f"{SID}.md"
    assert "ffffffffffff" in other.read_text()


def test_overwrites_its_own_file(env):
    first = hd.write(payload(env), "PreCompact")
    second = hd.write(payload(env), "SessionEnd")
    assert first == second
    assert "SessionEnd" in second.read_text()
    assert not [p for p in env["out"].iterdir() if p.name.startswith(".")]


def test_no_record_no_git_still_writes_what_it_knows(env, tmp_path):
    (env["tracker"] / f"{SID}.json").unlink()
    path = hd.write({"session_id": SID, "transcript_path": str(env["transcript"]), "cwd": str(tmp_path / "nogit")},
                    "SessionEnd")
    text = path.read_text()
    assert "none claimed" in text and "the last ask" in text


def test_any_error_writes_nothing(env, monkeypatch):
    monkeypatch.setattr(hd, "_render", lambda *a, **k: 1 / 0)
    assert hd.write(payload(env), "SessionEnd") is None
    assert not env["out"].exists() or not list(env["out"].iterdir())
    assert hd.write({"session_id": "../../etc/x"}, "SessionEnd") is None


@pytest.mark.parametrize("hook", ["session_end.py", "pre_compact.py"])
def test_hooks_write_the_draft_and_exit_0(env, hook, tmp_path):
    p = subprocess.run([sys.executable, str(HOOKS / hook)], input=json.dumps(payload(env, trigger="auto")),
                       capture_output=True, text=True, cwd=tmp_path, timeout=60,
                       env={**__import__("os").environ})
    assert p.returncode == 0, p.stderr
    assert (env["out"] / "cc50bbbb.md").exists()


def test_bad_payload_hook_exits_0(env, tmp_path):
    p = subprocess.run([sys.executable, str(HOOKS / "session_end.py")], input="not json", capture_output=True,
                       text=True, cwd=tmp_path, timeout=60)
    assert p.returncode == 0


def test_not_wired_to_stop():
    assert "handoff_draft" not in (HOOKS / "stop.py").read_text()
