# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC33: /cc names the right session, prompt and branch for real work (live 2026-11-13: AE1/HF20 told `set … pending`
with edits and commits in their worktrees; HF20 hidden behind HF22's session; a merge credited to HF14)."""
import re

import pytest

import command_center as cc
import prompt_center as pc
import prompt_ready as pr
from conftest import commit_file, git
from test_command_center_cc18 import add, out_of, section, tracker
from test_prompt_join import NOW, session, write_sessions
from test_prompt_status_folders import tree  # noqa: F401  (fixture)


def stalled_block(capsys):
    return re.sub(r"\n +", " ", section(out_of(capsys, "--full"), "  Stalled (1)"))  # long paths wrap; CC39: --full


def worktree(repo, path, branch):
    git(repo, "worktree", "add", "-q", "-b", branch, str(path), "main")
    return path


# --- 1. Stalled never advises `pending` over real work -------------------------------------------------------------


def test_ae1_shape_uncommitted_edits_in_the_prompts_worktree_are_not_pending(tree, capsys, tmp_path):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-csv-exports", "zeta-r-csv-exports")
    (wt / "edit.py").write_text("x\n")
    (wt / "venv").mkdir()  # noise is no work
    block = stalled_block(capsys)
    assert "set zeta/R pending" not in block
    assert f"claim zeta/R --session <yours> to resume, or park {wt} --archive" in block
    assert "zeta-r-csv-exports 1 edit" in block


def test_hf20_shape_a_branch_ahead_with_edits_is_not_pending(tree, capsys, tmp_path):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-fa-version", "zeta-r-fa-version")
    for i in range(3):
        commit_file(wt, f"f{i}.py", "x", f"fix {i}")
    for i in range(4):
        (wt / f"e{i}.py").write_text("y\n")
    block = stalled_block(capsys)
    assert "set zeta/R pending" not in block and "zeta-r-fa-version +3, 4 edits" in block


def test_a_frontmatter_branch_counts_and_another_prompts_tree_does_not(tree, capsys, tmp_path):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111", branch="odd-name")
    commit_file(worktree(tree, tmp_path / "wts" / "odd", "odd-name"), "a.py", "a", "a")
    other = worktree(tree, tmp_path / "wts" / "zeta-r2-other", "zeta-r2-other")  # R2's, not R's
    (other / "edit.py").write_text("x\n")
    block = stalled_block(capsys)
    assert "odd-name +1" in block and "zeta-r2-other" not in block


def test_nothing_found_still_says_pending(tree, capsys, tmp_path):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    worktree(tree, tmp_path / "wts" / "zeta-r-clean", "zeta-r-clean")  # clean, not ahead
    assert "→ set zeta/R pending" in stalled_block(capsys)


def test_an_unreadable_tree_is_never_read_as_empty(tree, capsys, tmp_path, monkeypatch):
    import prompt_cleanup as pcl

    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    worktree(tree, tmp_path / "wts" / "zeta-r-x", "zeta-r-x")
    monkeypatch.setattr(pcl, "tree_work", lambda repo, wt, main="main": {"ahead": None, "edits": None})
    block = stalled_block(capsys)
    assert "set zeta/R pending" not in block and "commits: unreadable ⚠" in block


# --- 2/6. a session holding two prompts shows on each ----------------------------------------------------------------


def test_one_session_named_by_two_running_prompts_joins_both(tree):
    a = add(tree, "Zeta", "R", "running", session_id="live0000-1111")
    b = add(tree, "Zeta", "S", "running", session_id="live0000-1111")
    cfg = cc.load_config()
    runs = pc.join(pc.scan(cfg), [session("live0000-1111")], cfg, NOW.timestamp())
    assert [r["sid8"] for r in runs[a]] == ["live0000"] and [r["sid8"] for r in runs[b]] == ["live0000"]


def test_the_module_line_names_each_prompt_and_flags_a_session_with_two(tree, capsys):
    add(tree, "Zeta", "R", "running", session_id="live0000-1111")
    add(tree, "Zeta", "S", "running", session_id="live0000-1111")
    line = next(ln for ln in out_of(capsys, "--full").splitlines() if ln.startswith("zeta ") and "running" in ln)  # CC39
    assert re.search(r"2 running \(R@live0000 \S+, S@live0000 \S+\) ⚠ live0000: 2 prompts", line), line


# --- 3. commits go to the prompt their subject names ------------------------------------------------------------


@pytest.mark.parametrize("subject, ref", [
    ("Merge zeta-hf17-x: the thing (Zeta HF17, #1040)", "zeta/HF17"),
    ("Merge zeta-hf17-x: the thing (Ops HF17, #1040)", None),  # Ops is no module here,
    ("fix(x): the thing (HF17, #1040)", "zeta/HF17"),
    ("fix: zeta/HF17 follow-up", "zeta/HF17"),
    ("fix: the thing (Other HF17, #1)", None),  # a module that names no prompt here
    ("fix: HF17 alone in prose", None),
    ("fix: the thing (Zeta HF1, #1)", None),  # no such prompt
])
def test_prompt_named_in(tree, subject, ref):
    add(tree, "Zeta", "HF17", "on-main")
    add(tree, "Zeta", "HF14", "running")
    p = pc.prompt_named_in(subject, pc.scan(cc.load_config()))
    assert (f"{p.module}/{p.id}" if p else None) == ref


def test_the_verify_gap_credits_a_commit_to_the_prompt_its_subject_names(tree):
    add(tree, "Zeta", "HF14", "running", commits="[abcdef123]")  # the hook put HF17's merge here
    add(tree, "Zeta", "HF17", "on-main")
    prompts = pc.scan(cc.load_config())
    assert pr.gap_prompt(["abcdef1234567"], "Merge zeta-hf17: x (Zeta HF17, #9)", prompts) == "zeta/HF17"
    assert pr.gap_prompt(["abcdef1234567"], "Merge zeta-hf14: x", prompts) == "zeta/HF14"
    assert pr.gap_prompt(["0000000"], "chore: x", prompts) is None


# --- 7. unknown is not empty ----------------------------------------------------------------------------------------


def test_a_git_error_shows_the_verify_gap_as_unreadable(monkeypatch):
    import session_tracker as st

    def boom(*a, **k):
        raise st.GitError("timeout")

    monkeypatch.setattr(st, "_unverified_code", boom)
    gap = pr.verify_gap({"board_gate": {"repo": "/nowhere", "code_paths": ["x/"]}}, [])
    assert gap and gap[0]["prompt"] == pr.UNREADABLE
    assert pr.gap_summary(gap) == "verify: unreadable ⚠ (git failed; run /verify to be safe)"
    assert pr.gap_lines(gap) == ["      verify: unreadable ⚠ (git failed)"]


# --- 9. clean-up on done keeps a tree another live session works in (live 11-13: CC32's done took CC33's) -----------


def test_cleanup_keeps_a_tree_another_live_session_records(tree, capsys, tmp_path):
    tip = git(tree, "rev-parse", "HEAD")
    add(tree, "Zeta", "Q", "on-main", commits=f"[{tip[:9]}]")
    wt = tmp_path / "wts" / "zeta-z-new"
    git(tree, "worktree", "add", "-q", "--detach", str(wt), tip)  # HEAD = Q's landing: matches Q by sha
    write_sessions(tracker(), [session("live0000-1111"), session("othr0000-2222", worktree=str(wt))])
    view = cc.View(cc.load_config(), NOW.timestamp())
    p = next(x for x in view.prompts if x.id == "Q")
    capsys.readouterr()
    cc.cleanup_after(view, p, dry_run=True)
    out = capsys.readouterr().out
    assert f"KEEP   worktree {wt}" in out and "live session othr0000 works in it" in out
