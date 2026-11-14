# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC33 (tracker side): a commit is credited to the prompt its subject names; a `cd` adopts only a project checkout
(live 11-13: a `cd` into the memory repo made branch `master` a session's worktree)."""
import json

import prompt_center as pc
import session_tracker as st
from conftest import commit_file, git
from test_command_center_cc18 import add
from test_prompt_status_folders import tree  # noqa: F401  (fixture)

SID = "cc330000-0000-0000-0000-000000000000"


def meta(tree, rel):
    return pc.parse_frontmatter((tree / rel).read_text())[0]


def cfg_of(tmp_path):
    return json.loads((tmp_path / "config.json").read_text())


def test_a_commit_naming_another_prompt_goes_to_that_prompt(tree, tmp_path):
    held = add(tree, "Zeta", "HF14", "running", session_id=SID)
    named = add(tree, "Zeta", "HF17", "on-branch")
    mine = commit_file(tree, "modules/a.py", "a", "fix(x): HF14's own fix")
    other = commit_file(tree, "modules/b.py", "b", "Merge zeta-hf17-x: the thing (Zeta HF17, #12)")
    rid = st.repo_id(str(tree), st.run_git)
    rows = [{"sha": s, "subject": subj, "repo": rid, "dir": str(tree)}
            for s, subj in ((mine, "fix(x): HF14's own fix"), (other, "Merge zeta-hf17-x: the thing (Zeta HF17, #12)"))]
    cfg = cfg_of(tmp_path)
    cfg["prompts"]["commit_claims"] = False
    st._credit_prompt({"prompt_claimed": True, "prompt_file": held}, rows, cfg, st.run_git)
    assert pc.commits_of(meta(tree, held)) == [mine[:9]]
    assert pc.commits_of(meta(tree, named)) == [other[:9]]


def _bash(cmd, cwd):
    st.track("PostToolUse", {"session_id": SID, "cwd": cwd, "tool_name": "Bash", "tool_input": {"command": cmd}})
    return st.load_session(SID)


def test_a_cd_into_a_checkout_outside_the_project_is_not_adopted(tree, tmp_path):
    cfg = cfg_of(tmp_path)
    root = tmp_path / "worktrees"
    cfg["prompts"]["worktree_root"] = str(root)
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    memory = tmp_path / "memory"
    memory.mkdir()
    git(memory, "init", "-q", "-b", "master")
    commit_file(memory, "MEMORY.md", "m", "m")
    wt = root / "zeta-r-x"
    git(tree, "worktree", "add", "-q", "-b", "zeta-r-x", str(wt), "main")

    assert _bash(f"cd {wt} && ls", str(tree))["worktree"] == str(wt)
    d = _bash(f"cd {memory} && git log -1", str(wt))
    assert d["worktree"] == str(wt) and d["branch"] == "zeta-r-x"
    d = _bash("git status", str(memory))  # the shell now sits there: still not adopted
    assert d["worktree"] == str(wt)
    assert _bash(f"cd {tree} && ls", str(memory))["worktree"] == str(tree)
