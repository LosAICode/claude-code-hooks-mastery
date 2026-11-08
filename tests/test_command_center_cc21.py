# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC21: the verify gap, named by commit. Every main first-parent commit touching the gate's code paths since the
newest /verify record, each with its prompt (or ``unclaimed``), shown under deploy-ready's verify WAIT, by ``request``
when its --verify is not PASS, and as the first Needs you item."""
import json

import pytest

import command_center as cc
import prompt_ready as pr
import session_tracker as st
from conftest import commit_file, git
from test_command_center_cc9 import box, checks_of, fakebin, run  # noqa: F401  (box, fakebin: fixtures)
from test_command_center_cc11 import write_prompt
from test_command_center_cc12 import gate_on


def commit_all(repo, msg):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def gap(box, tmp_path):
    """The gate on, a verify record at main's tip, then: a modules/ commit a prompt (A3) lists, the prompt file's own
    commit (docs only), and one more docs-only commit. Only the first is in the gap."""
    gate_on(tmp_path)
    st.record_verify(git(box, "rev-parse", "main"), "verify: PASS")
    code = commit_file(box, "modules/services/y.py", "y", "feat(agents): y (A3)")
    write_prompt(box, "agents/Agents-A3-X.md", {"id": "A3", "status": "on-main", "commit": f"\"{code[:9]}\""})
    commit_all(box, "docs(prompts): A3 on-main")
    commit_file(box, "docs/notes.md", "n", "docs: notes")
    return {"repo": box, "code": code}


def cfg():
    return st.load_config()


def view():
    return cc.View(cfg(), 0)


# --- 1. the list -----------------------------------------------------------------------------------------------------


def test_the_gap_lists_only_the_code_commit_with_its_prompt(gap):
    got = pr.verify_gap(cfg(), view().prompts)
    assert [(g["sha"], g["subject"], g["prompt"]) for g in got] == [(gap["code"], "feat(agents): y (A3)", "agents/A3")]


def test_a_code_commit_no_prompt_lists_is_unclaimed(gap):
    other = commit_file(gap["repo"], "modules/services/z.py", "z", "fix: z")
    got = pr.verify_gap(cfg(), view().prompts)
    assert [(g["sha"], g["prompt"]) for g in got] == [(gap["code"], "agents/A3"), (other, "unclaimed")]


def test_a_no_ff_merge_counts_once_by_the_prompt_of_the_commit_it_brings(gap):
    r = gap["repo"]
    git(r, "checkout", "-q", "-b", "feat")
    inner = commit_file(r, "modules/services/w.py", "w", "feat: w (A4)")
    git(r, "checkout", "-q", "main")
    git(r, "merge", "-q", "--no-ff", "-m", "Merge feat (A4)", "feat")
    merge = git(r, "rev-parse", "HEAD")
    write_prompt(r, "agents/Agents-A4-X.md", {"id": "A4", "status": "on-main", "commits": f"[{inner[:9]}]"})
    commit_all(r, "docs(prompts): A4")
    got = pr.verify_gap(cfg(), view().prompts)
    assert [(g["sha"], g["prompt"]) for g in got] == [(gap["code"], "agents/A3"), (merge, "agents/A4")]


def test_no_gap_without_the_gate_or_once_a_verify_covers_main(gap, tmp_path):
    st.record_verify(git(gap["repo"], "rev-parse", "main"), "verify: PASS")
    assert pr.verify_gap(cfg(), view().prompts) == []
    c = json.loads((tmp_path / "config.json").read_text())
    c.pop("board_gate")
    assert pr.verify_gap(c, view().prompts) == []


def test_a_change_undone_since_the_record_is_no_gap(gap):
    """The gate compares the record with main (net diff): code changed and changed back passes it, so no list."""
    git(gap["repo"], "rm", "-q", "modules/services/y.py")
    git(gap["repo"], "commit", "-q", "-m", "revert y")
    assert pr.verify_gap(cfg(), view().prompts) == []


# --- 2. shown where it's needed --------------------------------------------------------------------------------------


def test_deploy_ready_names_the_gap_under_its_verify_wait(gap, capsys):
    code, checks, data = checks_of(capsys)
    assert code == 1 and checks["verify"]["ok"] is False
    assert [(g["sha"], g["prompt"]) for g in data["verify_gap"]] == [(gap["code"], "agents/A3")]
    assert run("deploy-ready") == 1
    lines = capsys.readouterr().out.splitlines()
    at = next(i for i, x in enumerate(lines) if x.startswith("WAIT: verify"))
    assert lines[at + 1].strip().startswith(gap["code"][:9]) and "(agents/A3)" in lines[at + 1]
    st.record_verify(git(gap["repo"], "rev-parse", "main"), "verify: PASS")
    _, checks, data = checks_of(capsys)
    assert checks["verify"]["ok"] is True and data["verify_gap"] == []


def test_request_prints_the_gap_unless_its_verify_is_pass(gap, capsys):
    capsys.readouterr()
    assert run("request", "agents/A3", "--verify", "none", "--proof-cost", "0") == 0
    out = capsys.readouterr().out
    assert "verify gap: 1 commit on main needs /verify" in out and gap["code"][:9] in out
    assert run("request", "agents/A3", "--verify", "PASS", "--proof-cost", "0") == 0
    assert "verify gap" not in capsys.readouterr().out


# --- 3. needs you ----------------------------------------------------------------------------------------------------


def test_needs_you_puts_run_verify_first(gap, capsys):
    assert run("request", "agents/A3", "--verify", "none", "--proof-cost", "0") == 0
    capsys.readouterr()
    items = cc.needs_you(view())
    assert items[0]["kind"] == "verify" and items[0]["ref"] == "main"
    assert items[0]["detail"].startswith("run /verify: covers 1 commit (") and gap["code"][:9] in items[0]["detail"]
    assert "verify_record.py" in items[0]["action"]
    assert items[1]["kind"] == "restart plan"  # CC22: the queued requests merge into one plan, after verify


def test_no_verify_item_when_main_is_covered(gap):
    st.record_verify(git(gap["repo"], "rev-parse", "main"), "verify: PASS")
    assert all(i["kind"] != "verify" for i in cc.needs_you(view()))


def test_the_header_counts_the_verify_item(gap, capsys):
    capsys.readouterr()
    run()
    out = capsys.readouterr().out
    assert "Needs you: 1 verify to run" in out and "run /verify: covers 1 commit" in out
