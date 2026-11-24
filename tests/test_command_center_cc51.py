# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC51: a salvage pass over stale work. Each stalled prompt and parked tree is put in one bucket (merged, ready,
conflicting, uncommitted, stale; unknown when git cannot answer) and given one suggested outcome. It only reads:
the merge preview writes into a scratch object store and never checks out, merges or writes the repo."""
import json

import pytest

import prompt_cleanup as pcl
import prompt_salvage as ps
from conftest import commit_file, git
from test_command_center_cc18 import add, out_of
from test_prompt_join import NOW
from test_prompt_status_folders import ROOT, tree  # noqa: F401  (fixture)

FRESH = "2026-10-29T00:00:00"  # a day before NOW
OLD = "2026-10-20T00:00:00"  # 10 days before NOW
NOW_TS = NOW.timestamp()


def worktree(repo, path, branch):
    git(repo, "worktree", "add", "-q", "-b", branch, str(path), "main")
    return path


def bucket_of(repo, wt):
    return ps.tree_bucket(str(repo), {"path": str(wt), "head": git(wt, "rev-parse", "HEAD")}, "main", NOW_TS)["bucket"]


def repo_state(repo, trees=()):
    """Everything a write would change: objects, refs, HEAD and each tree's status."""
    return (git(repo, "count-objects", "-v"), git(repo, "for-each-ref"), git(repo, "rev-parse", "HEAD"),
            [git(t, "status", "--porcelain") for t in trees])


def salvage_json(capsys, *extra):
    return json.loads(out_of(capsys, "salvage", "--json", *extra))


def row_of(data, ref):
    return next(r for r in data["rows"] if r.get("ref") == ref)


# --- 1. the buckets ------------------------------------------------------------------------------------------------


def test_a_branch_merged_with_no_ff_is_merged(tree, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "a.py", "a\n", "a", when=FRESH)
    git(tree, "merge", "--no-ff", "-q", "-m", "land", "zeta-r-a")
    assert bucket_of(tree, wt) == "merged"


def test_a_branch_cherry_picked_onto_main_is_merged(tree, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    sha = commit_file(wt, "a.py", "a\n", "a", when=FRESH)
    git(tree, "cherry-pick", sha)
    assert bucket_of(tree, wt) == "merged"


def test_a_clean_branch_ahead_with_no_conflict_is_ready(tree, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "a.py", "a\n", "a", when=FRESH)
    commit_file(tree, "other.py", "o\n", "main moves on", when=FRESH)
    assert bucket_of(tree, wt) == "ready"


def test_a_branch_whose_merge_conflicts_is_conflicting(tree, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "same.py", "branch\n", "branch side", when=FRESH)
    commit_file(tree, "same.py", "main\n", "main side", when=FRESH)
    assert bucket_of(tree, wt) == "conflicting"


def test_uncommitted_edits_are_uncommitted_even_when_merged(tree, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    (wt / "edit.py").write_text("x\n")
    assert bucket_of(tree, wt) == "uncommitted"
    commit_file(wt, "a.py", "a\n", "a", when=FRESH)
    git(tree, "merge", "--no-ff", "-q", "-m", "land", "zeta-r-a")
    assert bucket_of(tree, wt) == "uncommitted"


def test_an_unmerged_branch_with_no_commit_for_7_days_is_stale(tree, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "a.py", "a\n", "a", when=OLD)
    assert bucket_of(tree, wt) == "stale"


def test_a_preview_git_cannot_answer_is_unknown_never_ready(tree, tmp_path, monkeypatch):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "a.py", "a\n", "a", when=FRESH)
    monkeypatch.setattr(pcl, "merge_preview", lambda repo, main, head: (None, ""))
    assert bucket_of(tree, wt) == "unknown"


def test_an_unreadable_tree_is_unknown(tree, tmp_path, monkeypatch):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    monkeypatch.setattr(pcl, "tree_work", lambda repo, wt, main="main": {"ahead": None, "edits": None})
    assert bucket_of(tree, wt) == "unknown"


# --- 2. it never writes --------------------------------------------------------------------------------------------


def test_merge_preview_writes_no_object_into_the_repo(tree, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "same.py", "branch\n", "branch side", when=FRESH)
    commit_file(wt, "new.py", "n\n", "new", when=FRESH)
    commit_file(tree, "same.py", "main\n", "main side", when=FRESH)
    before = repo_state(tree, [wt])
    assert pcl.merge_preview(str(tree), "main", "zeta-r-a")[0] is False
    assert repo_state(tree, [wt]) == before


def test_landed_writes_no_object_into_the_repo(tree, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "a.py", "a\n", "a", when=FRESH)
    commit_file(tree, "other.py", "o\n", "main moves on", when=FRESH)  # the merge makes a new tree
    before = repo_state(tree, [wt])
    assert pcl.landed(str(tree), "zeta-r-a") is None
    assert repo_state(tree, [wt]) == before


def test_landed_still_finds_a_merge_that_adds_nothing(tree, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "a.py", "a\n", "a", when=FRESH)
    commit_file(tree, "a.py", "a\n", "same content landed another way", when=FRESH)
    assert pcl.landed(str(tree), "zeta-r-a") in ("patch-equivalent", "merge adds nothing")


def test_salvage_changes_nothing_in_any_repo_or_tree(tree, capsys, tmp_path):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    add(tree, "Zeta", "S", "running", session_id="gone0000-2222")
    add(tree, "Zeta", "T", "running", session_id="gone0000-3333")
    ready = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(ready, "a.py", "a\n", "a", when=FRESH)
    clash = worktree(tree, tmp_path / "wts" / "zeta-s-a", "zeta-s-a")
    commit_file(clash, "same.py", "branch\n", "b", when=FRESH)
    dirty = worktree(tree, tmp_path / "wts" / "zeta-t-a", "zeta-t-a")
    (dirty / "edit.py").write_text("x\n")
    commit_file(tree, "same.py", "main\n", "m", when=FRESH)
    trees = [ready, clash, dirty]
    before = repo_state(tree, trees)
    data = salvage_json(capsys)
    assert {row_of(data, f"zeta/{i}")["bucket"] for i in "RST"} == {"ready", "conflicting", "uncommitted"}
    assert repo_state(tree, trees) == before


# --- 3. the suggested outcomes ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("bucket,status,ask,want", [
    ("merged", "running", "", "already present"),
    ("ready", "on-branch", "", "salvage"),
    ("ready", "on-branch", "the owner picks the copy", "needs owner"),
    ("conflicting", "on-branch", "", "rebase"),  # CC55: a session's job
    ("uncommitted", "running", "", "needs owner"),
    ("unknown", "running", "", "needs owner"),
    ("stale", "on-branch", "", "salvage"),  # CC55: a session's job
    ("stale", "done", "", "superseded"),
    ("stale", "deployed", "", "superseded"),
    ("stale", "skipped", "", "superseded"),
    ("none", "running", "", "skip"),
    ("merged", "running", "F3-1: revoke the old keys", "needs owner"),
    ("none", "running", "F3-1: revoke the old keys", "needs owner"),
    ("stale", "done", "F3-1: revoke the old keys", "needs owner"),
])
def test_suggest(bucket, status, ask, want):
    assert ps.suggest(bucket, status, ask) == want


def test_a_stalled_prompt_with_nothing_on_it_is_skip_release_it(tree, capsys):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    r = row_of(salvage_json(capsys), "zeta/R")
    assert (r["bucket"], r["outcome"]) == ("none", "skip") and "set zeta/R pending" in r["next"]


def test_a_stalled_prompt_with_a_ready_tree_is_salvage_with_its_full_path(tree, capsys, tmp_path):
    rel = add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "a.py", "a\n", "a", when=FRESH)
    r = row_of(salvage_json(capsys), "zeta/R")
    assert (r["bucket"], r["outcome"]) == ("ready", "salvage")
    assert r["prompt"] == str(tree / rel)
    assert [t["path"] for t in r["trees"]] == [str(wt)] and r["trees"][0]["ahead"] == 1
    assert f"run {tree / rel}" in r["next"]


def test_an_owner_ask_turns_salvage_into_needs_owner(tree, capsys, tmp_path):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111", needs_owner="the owner picks the copy")
    commit_file(worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a"), "a.py", "a\n", "a", when=FRESH)
    assert row_of(salvage_json(capsys), "zeta/R")["outcome"] == "needs owner"


def test_an_on_branch_prompt_3_days_idle_is_judged_by_its_branch(tree, capsys, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    sha = commit_file(wt, "a.py", "a\n", "a", when=OLD)
    add(tree, "Zeta", "R", "on-branch", updated=OLD, commits=f"[{sha[:9]}]")
    r = row_of(salvage_json(capsys), "zeta/R")
    assert (r["kind"], r["bucket"], r["outcome"]) == ("on-branch", "stale", "salvage")  # CC55
    assert r["age_days"] == 10


def test_an_on_branch_prompt_with_only_a_tip_sha_is_judged_by_that_sha(tree, capsys):
    git(tree, "checkout", "-q", "-b", "gone-branch")
    sha = commit_file(tree, "a.py", "a\n", "a", when=FRESH)
    git(tree, "checkout", "-q", "main")
    git(tree, "merge", "--no-ff", "-q", "-m", "land", "gone-branch")
    git(tree, "branch", "-q", "-D", "gone-branch")
    add(tree, "Zeta", "R", "on-branch", updated=OLD, commits=f"[{sha[:9]}]")
    r = row_of(salvage_json(capsys), "zeta/R")
    assert (r["bucket"], r["outcome"]) == ("merged", "already present")


# --- 4. parked trees from the nightly disk report (CC33b maps each to its owning prompt) -----------------------------


def with_report(tmp_path, rows):
    path = tmp_path / "disk_report.json"
    path.write_text(json.dumps({"generated": "2026-10-30T04:30:00", "kept": rows}))
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["disk_report"] = str(path)
    (tmp_path / "config.json").write_text(json.dumps(c))


def kept(path, prompt, size=250_000_000, unmerged=2, age=9.0):
    return {"path": str(path), "kind": "worktree", "prompt": prompt, "branch": None, "age_days": age, "size": size,
            "why": "x commit(s) not on main", "unmerged": unmerged}


def test_a_parked_tree_of_a_done_prompt_is_superseded_with_its_size(tree, capsys, tmp_path):
    wt = worktree(tree, tmp_path / "wts" / "old-fix", "old-fix")
    commit_file(wt, "a.py", "a\n", "a", when=OLD)
    a2 = f"{ROOT}/Alpha/Alpha-A2-Second.md"  # status done
    with_report(tmp_path, [kept(wt, a2)])
    data = salvage_json(capsys)
    r = next(r for r in data["rows"] if r["kind"] == "tree")
    assert (r["path"], r["prompt"], r["bucket"], r["outcome"]) == (str(wt), str(tree / a2), "stale", "superseded")
    assert r["size"] == 250_000_000 and r["age_days"] == 10 and r["branch"] == "old-fix"
    assert data["totals"]["superseded"] == {"count": 1, "bytes": 250_000_000}


def test_a_tree_of_a_stalled_prompt_is_listed_once_under_the_prompt(tree, capsys, tmp_path):
    rel = add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    commit_file(wt, "a.py", "a\n", "a", when=OLD)
    with_report(tmp_path, [kept(wt, rel, size=123)])
    data = salvage_json(capsys)
    assert [r["kind"] for r in data["rows"] if str(wt) in json.dumps(r)] == ["running"]
    assert row_of(data, "zeta/R")["size"] == 123


def test_a_report_row_whose_tree_is_gone_is_not_listed(tree, capsys, tmp_path):
    with_report(tmp_path, [kept(tmp_path / "wts" / "removed-since", f"{ROOT}/Alpha/Alpha-A2-Second.md")])
    assert not [r for r in salvage_json(capsys)["rows"] if r["kind"] == "tree"]


def test_module_filters_and_text_names_each_row(tree, capsys, tmp_path):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    add(tree, "Omega", "Q", "running", session_id="gone0000-2222")
    data = salvage_json(capsys, "--module", "zeta")
    assert {r["ref"] for r in data["rows"]} == {"zeta/R"}
    out = out_of(capsys, "salvage", "--module", "zeta")
    assert "zeta/R" in out and "omega/Q" not in out and "Skip (1" in out


# --- 5. live 11-23 shapes ----------------------------------------------------------------------------------------------


def test_a_stalled_running_prompt_with_commits_but_no_tree_is_judged_by_its_tip(tree, capsys):
    """security/F: commits on main, no worktree; /cc says `set on-branch`, so `nothing on it` would be wrong."""
    sha = commit_file(tree, "f.py", "f\n", "owner actions", when=FRESH)
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111", commits=f"[{sha[:9]}]")
    r = row_of(salvage_json(capsys), "zeta/R")
    assert (r["bucket"], r["outcome"]) == ("merged", "already present")


def test_a_tree_two_stalled_prompts_share_counts_its_size_once(tree, capsys, tmp_path):
    """HF14 and L8M both name security-l8m."""
    wt = worktree(tree, tmp_path / "wts" / "shared-x", "shared-x")
    commit_file(wt, "a.py", "a\n", "a", when=OLD)
    for ident, sid in (("R", "gone0000-1111"), ("S", "gone0000-2222")):
        add(tree, "Zeta", ident, "running", session_id=sid, worktree=str(wt))
    with_report(tmp_path, [kept(wt, f"{ROOT}/Zeta/Pending/Zeta-R-Item.md", size=500)])
    data = salvage_json(capsys)
    assert all(row_of(data, f"zeta/{i}")["trees"][0]["path"] == str(wt) for i in "RS")
    assert sum(t["bytes"] for t in data["totals"].values()) == 500


def test_a_bare_branch_needing_the_owner_is_named_in_the_next_step(tree, capsys):
    git(tree, "branch", "zeta-r-left", "main")
    git(tree, "checkout", "-q", "zeta-r-left")
    commit_file(tree, "same.py", "branch\n", "b", when=OLD)
    git(tree, "checkout", "-q", "main")
    add(tree, "Zeta", "R", "on-branch", updated=OLD)
    r = row_of(salvage_json(capsys), "zeta/R")
    # CC55: a clean stale branch is a session's to land (salvage), named so the session finds it
    assert r["outcome"] == "salvage" and "zeta-r-left" in r["next"] and "ask the owner" not in r["next"]
