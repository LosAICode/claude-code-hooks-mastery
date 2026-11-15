"""CC15 (2026-11-02): worktrees never pile up. `park` archives every tree (commits, uncommitted edits, untracked
files) and proves the archive rebuilds it; a branch landed by squash or cherry-pick counts as merged; /cc calls an
on-branch prompt idle 3 d+ stalled; a hook asks once for an owner's name on a new worktree."""
import json
import subprocess
import tarfile

import pytest

import prompt_cleanup as pcl
import session_tracker as st
from conftest import git
from test_command_center_cc9 import LIVE_SID, NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_prompt_join import session, write_sessions


@pytest.fixture
def arch(box, tmp_path, monkeypatch):
    monkeypatch.setattr(pcl, "busy_paths", lambda proc="/proc": set())
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["archive_dir"] = str(tmp_path / "archive")
    (tmp_path / "config.json").write_text(json.dumps(c))
    return tmp_path / "archive"


def content(d):
    """Every file under d but .git, as {rel: bytes}."""
    out = {}
    for p in sorted(d.rglob("*")):
        if ".git" not in p.relative_to(d).parts and p.is_file():
            out[str(p.relative_to(d))] = p.read_bytes()
    return out


def restore(rec_path, tmp_path):
    """Run the record's restore line under a new path; returns that path."""
    rec = json.loads(rec_path.read_text())
    cmd = rec["restore"].replace(rec["path"], str(tmp_path / "restored"))
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@x.invalid", "PATH": "/usr/bin:/bin"}
    subprocess.run(cmd, shell=True, check=True, capture_output=True, env=env)
    return tmp_path / "restored"


# --- Do 1: park archives every tree -------------------------------------------------------------------------

def test_a_dirty_tree_with_no_commits_archives_and_restores_byte_identical(box, arch, capsys, tmp_path):
    w = tmp_path / "ng_x_mut1"
    git(box, "worktree", "add", "-q", "--detach", str(w))
    (w / "README.md").write_text("mutated\n")
    (w / "modules/services/x.py").unlink()
    (w / "probe").mkdir()
    (w / "probe" / "out.bin").write_bytes(b"\x00\x01\xff")
    (w / "venv").symlink_to("/nonexistent")  # noise: not archived, not compared
    before = content(w)
    assert run("park", str(w)) == 0
    assert "would archive 2 uncommitted change(s), 1 untracked file(s)" in capsys.readouterr().out
    assert w.is_dir() and not arch.exists()
    assert run("park", str(w), "--archive", "--owner", "park it") == 0
    out = capsys.readouterr().out
    assert not w.exists() and "restore:" in out
    rec = json.loads((arch / "ng_x_mut1.json").read_text())
    assert rec["commits"] == 0 and set(rec["files"]) == {"uncommitted", "untracked"}
    with tarfile.open(rec["files"]["untracked"]) as t:
        assert t.getnames() == ["probe/out.bin"]
    back = restore(arch / "ng_x_mut1.json", tmp_path)
    assert content(back) == before


def test_commits_plus_a_dirty_edit_archive_together_and_the_branch_goes(box, arch, capsys, tmp_path):
    w = tmp_path / "h8c"
    git(box, "worktree", "add", "-q", "-b", "h8c", str(w))
    (w / "new.py").write_text("one\n")
    git(w, "add", "new.py")
    git(w, "commit", "-q", "-m", "wip: snapshot")
    (w / "new.py").write_text("two\n")
    (w / "notes.txt").write_text("mine\n")
    before = content(w)
    assert run("park", str(w), "--archive", "--owner", "park it") == 0
    assert "h8c" not in git(box, "branch", "--list", "h8c")
    rec = json.loads((arch / "h8c.json").read_text())
    assert rec["commits"] == 1 and set(rec["files"]) == {"patch", "uncommitted", "untracked"}
    assert content(restore(arch / "h8c.json", tmp_path)) == before


def test_a_taken_archive_name_gets_a_suffix_and_nothing_to_save_is_refused(box, arch, capsys, tmp_path):
    arch.mkdir()
    (arch / "dup.json").write_text("{}")
    w = tmp_path / "dup"
    git(box, "worktree", "add", "-q", "--detach", str(w))
    assert run("park", str(w), "--archive", "--owner", "park it") == 2
    assert "nothing to archive" in capsys.readouterr().err and w.is_dir()
    (w / "README.md").write_text("e\n")
    assert run("park", str(w), "--archive", "--owner", "park it") == 0
    assert len(list(arch.glob("dup-*.json"))) == 1 and (arch / "dup.json").read_text() == "{}"


def test_a_mismatch_keeps_the_tree(box, arch, capsys, tmp_path, monkeypatch):
    w = tmp_path / "odd"
    git(box, "worktree", "add", "-q", "--detach", str(w))
    (w / "README.md").write_text("e\n")
    real = pcl.content_tree
    calls = []

    def lying(d, untracked):
        calls.append(d)
        return real(d, untracked) if len(calls) == 1 else "0" * 40
    monkeypatch.setattr(pcl, "content_tree", lying)
    assert run("park", str(w), "--archive", "--owner", "park it") == 2
    assert "does not rebuild" in capsys.readouterr().err
    assert (w / "README.md").read_text() == "e\n" and (arch / "odd.uncommitted.diff").is_file()
    assert not (arch / "odd.json").exists()


def test_a_tree_in_use_is_refused(box, arch, capsys, tmp_path, monkeypatch):
    w = tmp_path / "busy"
    git(box, "worktree", "add", "-q", "--detach", str(w))
    (w / "README.md").write_text("e\n")
    monkeypatch.setattr(pcl, "busy_paths", lambda proc="/proc": {str(w)})
    assert run("park", str(w), "--archive", "--owner", "park it") == 2
    assert "process" in capsys.readouterr().err and w.is_dir()


# --- Do 2: landed under another sha -------------------------------------------------------------------------

def branch_with_two_commits(box, tmp_path, name):
    w = tmp_path / name
    git(box, "worktree", "add", "-q", "-b", name, str(w))
    for i in range(2):
        (w / f"{name}{i}.py").write_text(f"{i}\n")
        git(w, "add", f"{name}{i}.py")
        git(w, "commit", "-q", "-m", f"{name} {i}")
    return w


def test_a_squash_landed_branch_counts_as_merged_and_goes_with_D(box, tmp_path):
    w = branch_with_two_commits(box, tmp_path, "sq")
    git(box, "merge", "-q", "--squash", "sq")
    git(box, "commit", "-q", "-m", "squash sq")
    (box / "later.txt").write_text("main moved on\n")
    git(box, "add", "later.txt")
    git(box, "commit", "-q", "-m", "later")
    wt = next(t for t in pcl.worktrees(box) if t["path"] == str(w))
    assert git(box, "rev-list", "--count", "main..sq") == "2"
    assert pcl.landed(box, wt["head"]) == "merge adds nothing"
    assert pcl.keep_reason(box, wt, set(), {}) is None
    rows = [{"kind": "worktree", "repo": str(box), "path": str(w), "branch": "sq", "action": "remove"}]
    pcl.apply(rows, say=lambda s: None)
    assert not w.exists() and "sq" not in git(box, "branch", "--list", "sq")


def test_a_cherry_picked_branch_is_patch_equivalent(box, tmp_path):
    w = branch_with_two_commits(box, tmp_path, "cp")
    (box / "first.txt").write_text("main first\n")
    git(box, "add", "first.txt")
    git(box, "commit", "-q", "-m", "first")
    git(box, "cherry-pick", "main..cp")
    head = git(w, "rev-parse", "HEAD")
    assert pcl.landed(box, head) == "patch-equivalent"
    ok, _ = pcl.delete_branch(box, "cp")
    assert not ok  # still checked out in its worktree; git refuses either way


def test_an_unlanded_branch_is_not_merged_and_d_alone_never_forces(box, tmp_path):
    w = branch_with_two_commits(box, tmp_path, "open")
    wt = next(t for t in pcl.worktrees(box) if t["path"] == str(w))
    assert pcl.landed(box, wt["head"]) is None
    assert "2 commit(s) not on main" == pcl.keep_reason(box, wt, set(), {})
    git(w, "checkout", "-q", "--detach")
    ok, err = pcl.delete_branch(box, "open")
    assert not ok and "not fully merged" in err


# --- Do 5: on-branch 3 d+ is stalled ------------------------------------------------------------------------

def test_an_on_branch_prompt_idle_3_days_is_stalled_not_parked(box, capsys):
    write_prompt(box, "agents/Agents-A3-X.md", {"id": "A3", "status": "on-branch", "commits": '["abc123456"]',
                                                "updated": "2026-10-26T09:00:00"})
    write_prompt(box, "agents/Agents-A4-X.md", {"id": "A4", "status": "on-branch", "commits": '["def123456"]',
                                                "updated": "2026-10-29T09:00:00"})
    run("--full")
    out = capsys.readouterr().out
    stalled = out.split("Stalled")[1].split("\n\n")[0]
    parked = out.split("Parked (")[1].split("\n\n")[0]
    assert "A3" in stalled and "on-branch 4d, land or park" in stalled and "A3" not in parked
    assert "A4" in parked and "A4" not in stalled
    run("--json")
    data = json.loads(capsys.readouterr().out)
    assert [p["id"] for p in data["stale_branches"]] == ["A3"] and [p["id"] for p in data["parked"]] == ["A4"]


# --- Do 4: a new worktree names its owner -------------------------------------------------------------------

SID = "cccc3333-0000-0000-0000-000000000003"


@pytest.fixture
def gate(box, tmp_path):
    write_prompt(box, "ops/Ops-CC15-X.md", {"module": "ops", "id": "CC15", "status": "running"})
    write_sessions(tmp_path / "tracker", [session(SID, prompt_file="docs/Prompts/ops/Ops-CC15-X.md",
                                                  prompt_claimed=True)])
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["worktree_root"] = "/var/lib/wts"
    return c


def ask(cfg, command, sid=SID):
    return st.worktree_name_gate({"session_id": sid, "cwd": "/opt/x", "tool_input": {"command": command}}, cfg)


def test_the_hook_refuses_an_unnamed_worktree_once_with_the_right_name(gate):
    why = ask(gate, "git -C /opt/x worktree add -q --detach /var/lib/wts/ng_mut1 main")
    assert why and "/var/lib/wts/ops-cc15-<what>" in why and "scratch-" in why
    assert ask(gate, "git -C /opt/x worktree add -q --detach /var/lib/wts/ng_mut1 main") is None
    assert st.load_session(SID)["worktree_gate_blocked"] is True


def test_the_hook_passes_owner_and_scratch_names_and_other_dirs(gate):
    for cmd in ("git worktree add -b ops-cc15-hooks /var/lib/wts/ops-cc15-hooks main",
                "cd /var/lib/wts && git -C /opt/x worktree add --detach scratch-mut2",
                "git worktree add /var/tmp/anything main",
                "git worktree list",
                "echo 'git worktree add /var/lib/wts/nope'"):
        assert ask(gate, cmd) is None, cmd
    assert "worktree_gate_blocked" not in st.load_session(SID)


def test_a_path_built_from_a_shell_variable_is_checked_too(gate, monkeypatch):
    def ask_fresh(command):
        s = st.load_session(SID)
        s["worktree_gate_blocked"] = False
        st.write_session(s)
        return ask(gate, command)

    assert ask_fresh("W=/var/lib/wts; git worktree add -q --detach $W/ng_mut2 main")  # live 11-02: this slipped by
    monkeypatch.setenv("WTS", "/var/lib/wts")
    assert ask_fresh("git worktree add ${WTS}/ng_mut3 main")
    assert ask_fresh("W=/var/lib/wts && git worktree add $W/ops-cc15-y main") is None


def test_an_unknown_variable_is_skipped_not_guessed(gate):
    assert ask(gate, "git worktree add $NOPE_UNSET/ng_mut4 main") is None
    assert "worktree_gate_blocked" not in st.load_session(SID)


def test_a_session_with_no_prompt_is_told_scratch_or_claim(gate, tmp_path):
    other = "dddd4444-0000-0000-0000-000000000004"
    write_sessions(tmp_path / "tracker", [session(other)])
    why = ask(gate, "flock /run/l git worktree add -b x /var/lib/wts/ops-cc15-x main", sid=other)
    assert why and "holds no prompt" in why


def test_the_hook_is_off_without_the_config_key_or_a_session(gate):
    del gate["prompts"]["worktree_root"]
    assert ask(gate, "git worktree add /var/lib/wts/x main") is None
    gate["prompts"]["worktree_root"] = "/var/lib/wts"
    assert ask(gate, "git worktree add /var/lib/wts/x main", sid="eeee-unknown") is None
