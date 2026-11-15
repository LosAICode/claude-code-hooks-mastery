# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC35 (2026-11-13): writes finish and the commands sessions guess work.

A write (`set`, `claim`, `run`, `request`) writes and commits first, prints ``written: …``, then runs its tail
(GitHub comment, stale requests, clean-up, the page), each step bounded and reported; what a killed or timed-out tail
still owes is kept in a journal, and re-running the same command finishes it, once. ``run <path>`` claims for the
caller; ``claim`` finds the caller's id; ``next``/``top`` take a module as typed; ``--progress`` takes its text as
separate words; ``--tests`` takes a directory and names the files it reads; a closed pipe ends a read quietly.
Temp git repos and scratch prompts only; GitHub is faked."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import command_center as cc
import prompt_center as pc
import prompt_issues as pi
import prompt_requests as pq
from conftest import git
from test_command_center_cc9 import LIVE_SID, box, fakebin, run, write_prompt  # noqa: F401
from test_prompt_join import session, write_sessions

SCRIPT = Path(cc.__file__).resolve()
A7 = "docs/Prompts/agents/Agents-A7-X.md"
ME = "cccc3535-0000-0000-0000-000000000035"


@pytest.fixture
def cc35(box, tmp_path, monkeypatch):
    """The cc9 box plus a live session ME (the caller), no Claude Code session files, and prompt A7 (on-branch,
    issue 981) committed."""
    sessions = tmp_path / "claude-sessions"
    sessions.mkdir()
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(sessions))
    write_sessions(tmp_path / "tracker", [session(LIVE_SID, name="a04b-lander", seen=5), session(ME, seen=5)])
    write_prompt(box, "agents/Agents-A7-X.md", {"id": "A7", "status": "on-branch", "issue": '"981"',
                                                "commit": '"abc123456"'})
    write_prompt(box, "agents/Agents-A3-X.md", {"id": "A3", "status": "pending"},
                 "# A3\n\n## Do\n1. a\n2. b\n3. c\n")
    git(box, "add", "-A")
    git(box, "commit", "-q", "-m", "scratch prompts")
    return box


@pytest.fixture
def gh(monkeypatch):
    calls = []

    def fake(repo, *args):
        calls.append(args)
        return ""

    monkeypatch.setattr(pi, "gh", fake)
    return calls


def meta_of(r, rel):
    return pc.parse_frontmatter((r / rel).read_text())[0]


def journal(tmp_path):
    d = tmp_path / "tracker" / "cc-tails"
    return {f.name: json.loads(f.read_text()) for f in d.glob("*.json")} if d.is_dir() else {}


def head_subject(r):
    return git(r, "log", "-1", "--format=%s").strip()


# --- Do 2: write first, then the tail ---------------------------------------------------------------------

def test_set_prints_written_with_its_sha_before_any_github_call(cc35, monkeypatch, capsys):
    monkeypatch.setenv("CC_AUTO_COMMENT", "1")
    seen = []

    def fake(repo, *args):
        seen.append(capsys.readouterr().out)  # what was printed before GitHub was called
        return ""

    monkeypatch.setattr(pi, "gh", fake)
    assert run("set", "agents/A7", "on-main", "--no-tests", "fixture") == 0
    sha = git(cc35, "rev-parse", "HEAD").strip()
    assert len(seen) == 1
    assert f"written: {A7} on-branch → on-main {sha[:9]}" in seen[0]
    assert meta_of(cc35, A7)["status"] == "on-main"
    out = capsys.readouterr().out
    assert "comment: done" in out


def test_a_hung_github_call_is_bounded_owed_and_a_rerun_posts_it_once(cc35, gh, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("CC_AUTO_COMMENT", "1")
    monkeypatch.setitem(cc.TAIL_SECONDS, "comment", 0.5)
    calls = []

    def slow(repo, *args):
        calls.append(args)
        time.sleep(3)

    monkeypatch.setattr(pi, "gh", slow)
    t0 = time.monotonic()
    assert run("set", "agents/A7", "on-main", "--no-tests", "fixture") == 0
    assert time.monotonic() - t0 < 2.5
    out = capsys.readouterr().out
    assert "comment: timed out after 0.5 s" in out and "rerun" in out
    assert meta_of(cc35, A7)["status"] == "on-main"  # written and committed whatever the tail did
    assert head_subject(cc35) == "docs(prompts): agents A7 → on-main"
    owed = journal(tmp_path)
    assert list(owed) == ["agents-A7.json"] and owed["agents-A7.json"]["owed"]["comments"]

    monkeypatch.setattr(pi, "gh", lambda repo, *args: calls.append(args) or "")
    sha_before = git(cc35, "rev-parse", "HEAD").strip()
    assert run("set", "agents/A7", "on-main", "--no-tests", "fixture") == 0
    out = capsys.readouterr().out
    assert "written already" in out and "comment: done" in out
    assert git(cc35, "rev-parse", "HEAD").strip() == sha_before  # the re-run wrote nothing new
    assert [c[:3] for c in calls] == [("issue", "comment", "981")] * 2  # one timed out, one posted
    assert "on-branch → on-main" in calls[-1][4]
    assert journal(tmp_path) == {}
    assert run("set", "agents/A7", "on-main", "--no-tests", "fixture") == 0  # nothing owed: no second post
    assert len(calls) == 2


def test_a_failed_tail_step_says_so_and_keeps_the_exit_code(cc35, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("CC_AUTO_COMMENT", "1")

    def broken(repo, *args):
        raise subprocess.CalledProcessError(1, "gh")

    monkeypatch.setattr(pi, "gh", broken)
    assert run("set", "agents/A7", "on-main", "--no-tests", "fixture") == 0
    captured = capsys.readouterr()
    assert "NOT posted to #981" in captured.err and "written:" in captured.out
    assert journal(tmp_path)  # still owed


def test_a_killed_tail_leaves_the_commit_and_a_rerun_finishes(cc35, fakebin, tmp_path):
    """A real `timeout`-style SIGTERM while GitHub hangs: the prompt is written and committed, the kill says what is
    owed, and the same command re-run posts the comment. The fake ``gh`` lives in the box's fakebin (/dev/shm, first
    on PATH): /tmp is mounted noexec, where a stub would not run and the real gh would."""
    log = tmp_path / "gh.log"
    (fakebin / "gh").write_text(f'#!/bin/sh\necho "$@" >> {log}\n[ -f {tmp_path}/gh-fast ] || sleep 30\n')
    (fakebin / "gh").chmod(0o755)
    assert subprocess.run(["sh", "-c", "command -v gh"], capture_output=True, text=True).stdout.strip() == str(fakebin / "gh")
    env = {**os.environ, "CC_AUTO_COMMENT": "1"}
    cmd = [sys.executable, str(SCRIPT), "set", "agents/A7", "on-main", "--no-tests", "fixture"]
    p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    deadline = time.monotonic() + 20
    while not log.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    if not log.exists():
        p.kill()
        pytest.fail("gh was never called: " + p.communicate()[0])
    p.send_signal(signal.SIGTERM)
    out = p.communicate(timeout=20)[0]
    assert p.returncode == 143, out
    assert "written:" in out and "killed during comment" in out, out
    assert meta_of(cc35, A7)["status"] == "on-main"
    assert head_subject(cc35) == "docs(prompts): agents A7 → on-main"
    assert journal(tmp_path)["agents-A7.json"]["owed"]["comments"]

    (tmp_path / "gh-fast").write_text("")
    out = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60).stdout
    assert "written already" in out and "comment: done" in out, out
    assert len(log.read_text().splitlines()) == 2
    assert journal(tmp_path) == {}


def test_a_kill_during_the_write_waits_for_the_commit():
    got = []
    old = signal.signal(signal.SIGUSR1, lambda *a: got.append("sig"))
    try:
        with cc.signals_held(signal.SIGUSR1):
            os.kill(os.getpid(), signal.SIGUSR1)
            time.sleep(0.05)
            got.append("written")
        time.sleep(0.05)
    finally:
        signal.signal(signal.SIGUSR1, old)
    assert got == ["written", "sig"]


def test_a_same_status_reset_keeps_the_stage_time(cc35, capsys):
    assert run("set", "agents/A7", "on-main", "--no-tests", "fixture", "--no-commit") == 0
    first = meta_of(cc35, A7)["stages"]["on-main"]
    time.sleep(1.1)
    assert run("set", "agents/A7", "on-main", "--commit", "def456789", "--no-commit") == 0
    meta = meta_of(cc35, A7)
    assert meta["stages"]["on-main"] == first and "def456789" in pc.commits_of(meta)


def test_claim_and_request_print_written_first(cc35, monkeypatch, capsys):
    assert run("claim", "agents/A3", "--session", ME[:8]) == 0
    out = capsys.readouterr().out
    sha = git(cc35, "rev-parse", "HEAD").strip()
    assert f"written: docs/Prompts/agents/Agents-A3-X.md pending → running ({ME[:8]}) {sha[:9]}" in out
    assert run("request", "agents/A1", "--verify", "PASS", "--proof-cost", "0") == 0
    out = capsys.readouterr().out
    rid = pq.load()[-1]["id"]
    assert out.splitlines()[0].startswith(f"written: request {rid} agents/A1")


# --- Do 3: the CLI sessions guess ----------------------------------------------------------------------------

def test_run_claims_a_path_for_the_callers_own_session(cc35, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_SESSION_ID", ME)
    path = cc35 / "docs/Prompts/agents/Agents-A3-X.md"
    assert run("run", str(path)) == 0
    meta = meta_of(cc35, "docs/Prompts/agents/Agents-A3-X.md")
    assert meta["status"] == "running" and meta["session_id"] == ME
    assert "pending → running" in capsys.readouterr().out


def test_run_takes_a_repo_relative_path_and_module_id(cc35, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_SESSION_ID", ME)
    assert run("run", "docs/Prompts/agents/Agents-A3-X.md", "--no-commit") == 0
    assert meta_of(cc35, "docs/Prompts/agents/Agents-A3-X.md")["session_id"] == ME
    write_prompt(cc35, "agents/Agents-A4-X.md", {"id": "A4", "status": "pending"})
    assert run("run", "agents/A4", "--no-commit") == 0
    assert meta_of(cc35, "docs/Prompts/agents/Agents-A4-X.md")["session_id"] == ME


def test_claim_without_session_uses_the_callers_id(cc35, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_SESSION_ID", ME)
    assert run("claim", "agents/A3", "--no-commit") == 0
    assert meta_of(cc35, "docs/Prompts/agents/Agents-A3-X.md")["session_id"] == ME


def test_claim_without_session_and_no_caller_id_asks_for_it(cc35, capsys):
    assert run("claim", "agents/A3", "--no-commit") == 2
    assert "--session" in capsys.readouterr().err
    assert meta_of(cc35, "docs/Prompts/agents/Agents-A3-X.md")["status"] == "pending"


def test_a_moved_prompt_path_still_resolves(cc35, monkeypatch, capsys):
    """A path pasted before `sort` filed the prompt (its old folder) resolves through its file name."""
    monkeypatch.setenv("CLAUDE_SESSION_ID", ME)
    assert run("run", "/somewhere/else/docs/Prompts/agents/Pending/Agents-A3-X.md", "--no-commit") == 0
    assert meta_of(cc35, "docs/Prompts/agents/Agents-A3-X.md")["session_id"] == ME


def test_next_takes_a_module_by_flag_or_position(cc35, capsys):
    write_prompt(cc35, "ops/Ops-O1-X.md", {"id": "O1", "status": "pending"})
    for args in (("next", "--module", "ops"), ("next", "ops")):
        assert run(*args, "--json") == 0
        data = json.loads(capsys.readouterr().out)
        assert {r["module"] for r in data["start"] + data["held"]} == {"ops"}, args


def test_top_takes_count_and_module_in_either_order(cc35, capsys):
    write_prompt(cc35, "ops/Ops-O1-X.md", {"id": "O1", "status": "pending"})
    write_prompt(cc35, "ops/Ops-O2-X.md", {"id": "O2", "status": "pending"})
    for args, n in ((("top", "1", "ops"), 1), (("top", "ops", "1"), 1), (("top", "ops"), 2),
                    (("top", "--module", "ops"), 2), (("top", "1"), 1)):
        assert run(*args, "--json") == 0, args
        rows = json.loads(capsys.readouterr().out)["top"]
        assert len(rows) == n, args
        if "ops" in args:
            assert {r["module"] for r in rows} == {"ops"}, args


def test_top_refuses_two_counts_or_two_modules(cc35, capsys):
    with pytest.raises(SystemExit):
        run("top", "3", "4")
    with pytest.raises(SystemExit):
        run("top", "ops", "agents")


def test_progress_takes_its_text_as_separate_words(cc35, capsys, monkeypatch):
    assert run("claim", "agents/A3", "--session", ME, "--no-commit") == 0
    monkeypatch.setenv("CLAUDE_SESSION_ID", ME)  # CC41: the holder sets its own progress
    assert run("set", "agents/A3", "running", "--progress", "1/15", "tests", "red", "--no-commit") == 0
    assert meta_of(cc35, "docs/Prompts/agents/Agents-A3-X.md")["progress"] == "1/15 tests red"
    assert run("set", "agents/A3", "running", "--progress", "2", "--no-commit") == 0
    assert meta_of(cc35, "docs/Prompts/agents/Agents-A3-X.md")["progress"] == "2/3"


def test_help_names_the_forms_the_readme_uses():
    text = "\n".join(cc.subcommand_help(name) for name in ("run", "claim", "next", "top", "set"))
    for form in ("run <path|module/ID>", "--session", "next [module]", "top [N] [module]", "--progress 3/6 text"):
        assert form in text, form


# --- Do 4: --tests -----------------------------------------------------------------------------------------

OK_TXT = "lots of output\nSUMMARY PASS=4 | files=4 | OK\n"
FAIL_TXT = "SUMMARY NEW-FAILURES=1, PASS=3 | files=4 | FAIL\n"


def _tests(cc35, capsys, value):
    rc = run("set", "agents/A7", "on-main", "--tests", str(value), "--no-commit")
    return rc, meta_of(cc35, A7).get("tests"), capsys.readouterr().err


def test_tests_takes_an_affected_tests_directory(cc35, tmp_path, capsys):
    d = tmp_path / "aff"
    d.mkdir()
    (d / "pure.txt").write_text("no summary here\n")
    (d / "results.json").write_text(json.dumps({"tally": {"PASS": 5}, "results": [{}] * 5}))
    rc, tests, err = _tests(cc35, capsys, d)
    assert rc == 0, err
    assert str((d / "results.json").resolve()) in tests and "OK" in tests


def test_tests_takes_the_newest_results_file_in_a_run_tests_directory(cc35, tmp_path, capsys):
    d = tmp_path / "results"
    d.mkdir()
    old, new = d / "20261101T000000-1.txt", d / "20261102T000000-2.txt"
    old.write_text(FAIL_TXT)
    new.write_text(OK_TXT)
    os.utime(old, (time.time() - 100, time.time() - 100))
    rc, tests, err = _tests(cc35, capsys, d)
    assert rc == 0, err
    assert str(new.resolve()) in tests


def test_tests_txt_without_summary_falls_back_to_its_json(cc35, tmp_path, capsys):
    txt = tmp_path / "20261103T000000-3.txt"
    txt.write_text("pytest chatter, no summary\n")
    (tmp_path / "20261103T000000-3.json").write_text(json.dumps({"tally": {"PASS": 2}, "results": [{}, {}]}))
    rc, tests, err = _tests(cc35, capsys, txt)
    assert rc == 0, err
    assert "20261103T000000-3.json" in tests


def test_tests_refusal_names_the_files_it_reads(cc35, tmp_path, capsys):
    d = tmp_path / "empty"
    d.mkdir()
    rc, tests, err = _tests(cc35, capsys, d)
    assert rc == 2 and tests is None
    assert "results.json" in err and "--out" in err and "SUMMARY" in err
    bare = tmp_path / "chatter.txt"
    bare.write_text("no summary\n")
    rc, _, err = _tests(cc35, capsys, bare)
    assert rc == 2 and "results.json" in err and "--out" in err


def test_tests_still_refuses_a_failing_run(cc35, tmp_path, capsys):
    d = tmp_path / "results"
    d.mkdir()
    (d / "20261104T000000-4.txt").write_text(FAIL_TXT)
    rc, tests, err = _tests(cc35, capsys, d)
    assert rc == 2 and "FAIL" in err and tests is None


# --- Do 5: pipes ---------------------------------------------------------------------------------------------

def test_a_closed_pipe_ends_a_read_quietly(cc35):
    for i in range(400):  # well over a pipe buffer of output
        write_prompt(cc35, f"bulk/Pending/Bulk-B{i}-X.md", {"id": f"B{i}", "status": "pending"})
    rd, wr = os.pipe()
    os.close(rd)  # the reader (`head`) is gone before the first write
    p = subprocess.run([sys.executable, str(SCRIPT), "prompts", "pending"], stdout=wr, stderr=subprocess.PIPE,
                       text=True, timeout=60, env=os.environ)
    os.close(wr)
    assert "Traceback" not in p.stderr and "BrokenPipe" not in p.stderr, p.stderr
    assert p.returncode in (0, 1)  # 1 = misfiled scratch prompts, never a crash
