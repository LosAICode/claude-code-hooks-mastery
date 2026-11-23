# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC52 (2026-11-22): a fail-first proof before an app-repo prompt lands.

``set … on-main`` of a prompt whose code is in the prompts (app) repo needs ``--red <run_tests.py --out json>``, a run of
the branch's test files on the merge base with one of them failing (BROKEN counts), or ``--no-red "<why>"``. A prompt
whose commits are only in another listed repo (the hooks repo) is exempt, and so is a ``--no-tests`` landing.
Temp git repos and scratch prompts only."""
import json

import pytest

import prompt_center as pc
from conftest import commit_file, git
from test_command_center_cc9 import box, fakebin, run, write_prompt  # noqa: F401

C9 = "docs/Prompts/agents/Agents-C9-X.md"


@pytest.fixture
def cc52(box, tmp_path):
    """The cc9 box plus a feature branch merged --no-ff (the merge commit and its merge base), a second listed repo
    with one commit, and prompt C9 (on-branch, the merge commit)."""
    base = git(box, "rev-parse", "HEAD")
    git(box, "checkout", "-q", "-b", "feat")
    commit_file(box, "modules/services/y.py", "y", "feat code")
    commit_file(box, "tests/test_y.py", "def test_y(): pass\n", "feat test")
    git(box, "checkout", "-q", "main")
    commit_file(box, "README.md", "moved on", "main moves on")
    git(box, "merge", "-q", "--no-ff", "feat", "-m", "Merge feat")
    merge = git(box, "rev-parse", "HEAD")
    other = tmp_path / "hooks"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    hooks_sha = commit_file(other, "scripts/x.py", "x", "hooks code")
    cfg = tmp_path / "config.json"
    c = json.loads(cfg.read_text())
    c["prompts"]["repos"] = [{"name": "hooks", "path": str(other)}]
    cfg.write_text(json.dumps(c))
    write_prompt(box, "agents/Agents-C9-X.md", {"id": "C9", "status": "on-branch", "commit": f"\"{merge[:9]}\""})
    write_prompt(box, "agents/Agents-H1-X.md", {"id": "H1", "status": "on-branch", "commit": f"\"{hooks_sha[:9]}\""})
    git(box, "add", "-A")
    git(box, "commit", "-q", "-m", "scratch prompts")
    return {"repo": box, "base": base, "merge": merge, "tmp": tmp_path}


def results(path, tally, head_sha, files=("tests/test_y.py",), verdict=None):
    verdict = verdict or ("PASS" if set(tally) == {"PASS"} else next(k for k in tally if k != "PASS"))
    path.write_text(json.dumps({"tally": tally, "head_sha": head_sha, "files": list(files),
                                "results": [{"file": f, "verdict": verdict} for f in files]}))
    return path


def green(cc52):
    return results(cc52["tmp"] / "green.json", {"PASS": 1}, cc52["merge"])


def meta(cc52, rel=C9):
    return pc.parse_frontmatter((cc52["repo"] / rel).read_text())[0]


def set_c9(cc52, *extra):
    return run("set", "agents/C9", "on-main", "--tests", str(green(cc52)), "--no-commit", *extra)


def test_an_app_repo_landing_without_red_or_no_red_is_refused(cc52, capsys):
    assert set_c9(cc52) == 2
    err = capsys.readouterr().err
    assert "--red" in err and "--no-red" in err
    assert meta(cc52)["status"] == "on-branch"


def test_a_red_run_on_the_merge_base_is_accepted_and_written(cc52, capsys):
    red = results(cc52["tmp"] / "red.json", {"NEW-FAILURES": 1}, cc52["base"])
    assert set_c9(cc52, "--red", str(red)) == 0, capsys.readouterr().err
    m = meta(cc52)
    assert m["status"] == "on-main"
    assert str(red.resolve()) in m["tests_red"] and cc52["base"][:9] in m["tests_red"]
    assert "NEW-FAILURES=1" in m["tests_red"]


def test_a_red_run_on_another_commit_is_refused(cc52, capsys):
    red = results(cc52["tmp"] / "red.json", {"NEW-FAILURES": 1}, cc52["merge"])
    assert set_c9(cc52, "--red", str(red)) == 2
    err = capsys.readouterr().err
    assert cc52["base"][:9] in err  # names the merge base it wanted
    assert "tests_red" not in meta(cc52)


def test_a_red_run_with_nothing_failing_is_refused(cc52, capsys):
    red = results(cc52["tmp"] / "red.json", {"PASS": 1}, cc52["base"])
    assert set_c9(cc52, "--red", str(red)) == 2
    assert "nothing failed" in capsys.readouterr().err


def test_broken_counts_as_red(cc52, capsys):
    red = results(cc52["tmp"] / "red.json", {"BROKEN": 1}, cc52["base"])
    assert set_c9(cc52, "--red", str(red)) == 0, capsys.readouterr().err
    assert "BROKEN=1" in meta(cc52)["tests_red"]


def test_a_red_run_of_other_files_is_refused(cc52, capsys):
    red = results(cc52["tmp"] / "red.json", {"NEW-FAILURES": 1}, cc52["base"], files=("tests/test_other.py",))
    assert set_c9(cc52, "--red", str(red)) == 2
    assert "tests/test_y.py" in capsys.readouterr().err


def test_a_red_file_without_head_sha_is_refused(cc52, capsys):
    red = cc52["tmp"] / "red.json"
    red.write_text(json.dumps({"tally": {"NEW-FAILURES": 1}, "results": [{"file": "tests/test_y.py",
                                                                          "verdict": "NEW-FAILURES"}]}))
    assert set_c9(cc52, "--red", str(red)) == 2
    assert "head_sha" in capsys.readouterr().err


def test_no_red_writes_its_reason(cc52, capsys):
    assert set_c9(cc52, "--no-red", "refactor, behaviour unchanged") == 0, capsys.readouterr().err
    assert meta(cc52)["tests_red"] == "none: refactor, behaviour unchanged"


def test_a_no_tests_landing_needs_no_red(cc52, capsys):
    assert run("set", "agents/C9", "on-main", "--no-tests", "docs only", "--no-commit") == 0, capsys.readouterr().err
    assert "tests_red" not in meta(cc52)


def test_a_hooks_repo_prompt_is_exempt(cc52, capsys):
    rc = run("set", "agents/H1", "on-main", "--tests", str(green(cc52)), "--no-commit")
    assert rc == 0, capsys.readouterr().err
    assert meta(cc52, "docs/Prompts/agents/Agents-H1-X.md")["status"] == "on-main"


def test_a_prompt_that_has_its_red_already_needs_none_again(cc52, capsys):
    assert set_c9(cc52, "--no-red", "config") == 0
    capsys.readouterr()
    assert set_c9(cc52) == 0, capsys.readouterr().err


def test_red_on_a_non_merge_commit_is_its_parent(cc52, capsys):
    r = cc52["repo"]
    parent = git(r, "rev-parse", "HEAD")
    sha = commit_file(r, "modules/services/z.py", "z", "direct fix")
    write_prompt(r, "agents/Agents-D1-X.md", {"id": "D1", "status": "on-branch", "commit": f"\"{sha[:9]}\""})
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "D1")
    red = results(cc52["tmp"] / "red.json", {"NEW-FAILURES": 1}, parent)
    rc = run("set", "agents/D1", "on-main", "--tests", str(green(cc52)), "--red", str(red), "--no-commit")
    assert rc == 0, capsys.readouterr().err
