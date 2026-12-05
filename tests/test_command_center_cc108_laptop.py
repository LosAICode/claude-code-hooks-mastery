# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC108: `claim <ref> --laptop laptop/<name>` reserves a pending prompt for laptop hand work (``holder: laptop``,
``branch``); every holder check treats it as live (claim, run, set, the hook's `run` message, next, the conductor's
pick, `conduct add`), the board lists it under ``laptop``, `claim --release` gives it back, `adopt-branch` brings the
pushed branch into a server worktree under the caller's session, and doctor warns about a stale hold.

Pure: tmp repos only, a bare ``origin`` in tmp_path, no real claude (CC_CLAUDE_BIN names a stub that never runs)."""
import argparse
import json
import os
import time
from pathlib import Path

import pytest

import cc_doctor
import command_center as cc
import prompt_center as pc
import prompt_plan as pp
import prompt_ready as pr
import session_tracker as st
from conftest import git
from test_command_center_cc9 import box, fakebin, write_prompt  # noqa: F401  (fixtures)
from test_command_center_cc9 import run as run9
from test_command_center_cc18 import add
from test_conduct import cbox  # noqa: F401  (fixture)
from test_prompt_join import NOW, session, write_sessions
from test_prompt_status_folders import ROOT, run, tree  # noqa: F401  (tree: fixture)

SID = "cc108000-0000-0000-0000-000000000001"
HOLDER = "live0000-1111"  # the tree fixture's live session
BRANCH = "laptop/cc108-docs"
MSG = f"is held for laptop work on {BRANCH}; adopt-branch zeta/L1 takes it over"


def meta(repo, rel):
    return pc.parse_frontmatter((Path(repo) / rel).read_text())[0]


def out_err(capsys, *args, code=0):
    capsys.readouterr()
    rc = run(*args)
    o = capsys.readouterr()
    assert rc == code, (o.out, o.err)
    return o.out + o.err


@pytest.fixture
def lap(tree, tmp_path, monkeypatch):
    """The status-folders tree plus a live caller session (SID, this process's own), a bare origin, a pending
    zeta/L1, and a worktree root in tmp_path. CC_CLAUDE_BIN names a stub nothing here runs."""
    stub = tmp_path / "claude-stub.py"
    stub.write_text("import sys\nsys.exit(0)\n")
    monkeypatch.setenv("CC_CLAUDE_BIN", str(stub))
    write_sessions(tmp_path / "tracker", [session(HOLDER), session(SID)])
    monkeypatch.setattr(pr, "own_session_ids", lambda: {SID})
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tree, "remote", "add", "origin", str(origin))
    cfg = json.loads((tmp_path / "config.json").read_text())
    cfg["prompts"]["worktree_root"] = str(tmp_path / "wts")
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    rel = add(tree, "Zeta", "L1", "pending")
    git(tree, "push", "-q", "origin", "main")
    return {"repo": tree, "rel": rel, "origin": origin, "tmp": tmp_path}


def push_branch(lap, branch=BRANCH, when=None):
    """A laptop clone pushes ``branch`` with one commit (dated ``when``, an ISO time)."""
    clone = lap["tmp"] / f"laptop-{branch.replace('/', '-')}"
    git(lap["tmp"], "clone", "-q", str(lap["origin"]), str(clone))
    git(clone, "checkout", "-q", "-b", branch)
    (clone / "notes.md").write_text("laptop work\n")
    git(clone, "add", "notes.md")
    env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else None
    git(clone, "commit", "-q", "-m", "laptop work", env=env)
    git(clone, "push", "-q", "origin", branch)
    return git(clone, "rev-parse", "HEAD")


def hold(lap, branch=BRANCH):
    assert run("claim", "zeta/L1", "--laptop", branch) == 0


# --- claim --laptop / --release ------------------------------------------------------------------------------------


def test_claim_laptop_writes_the_hold_and_commits_it(lap, capsys):
    out = out_err(capsys, "claim", "zeta/L1", "--laptop", BRANCH)
    m = meta(lap["repo"], lap["rel"])
    assert m["status"] == "pending" and m["holder"] == "laptop" and m["branch"] == BRANCH and m.get("updated")
    assert "session_id" not in m
    assert BRANCH in out
    assert git(lap["repo"], "status", "--porcelain", "--", lap["rel"]) == ""  # committed by pathspec
    assert "laptop" in git(lap["repo"], "log", "-1", "--format=%s")


@pytest.mark.parametrize("branch", ["feature/x", "laptop/", "laptop/a b", "laptop/a/b", "x/laptop/y"])
def test_claim_laptop_refuses_a_branch_not_named_laptop_name(lap, capsys, branch):
    out = out_err(capsys, "claim", "zeta/L1", "--laptop", branch, code=2)
    assert "laptop/<name>" in out and "holder" not in meta(lap["repo"], lap["rel"])


def test_claim_laptop_refuses_a_prompt_that_is_not_pending(lap, capsys):
    rel = add(lap["repo"], "Zeta", "L2", "on-main")
    out = out_err(capsys, "claim", "zeta/L2", "--laptop", BRANCH, code=2)
    assert "on-main" in out and "holder" not in meta(lap["repo"], rel)


def test_claim_laptop_refuses_a_prompt_a_live_session_holds(lap, capsys):
    rel = add(lap["repo"], "Zeta", "L3", "pending", session_id=HOLDER)
    out = out_err(capsys, "claim", "zeta/L3", "--laptop", BRANCH, code=2)
    assert HOLDER[:8] in out and "holder" not in meta(lap["repo"], rel)


def test_claim_laptop_refuses_a_prompt_already_held_for_the_laptop(lap, capsys):
    hold(lap)
    out = out_err(capsys, "claim", "zeta/L1", "--laptop", "laptop/other", code=2)
    assert "already" in out and BRANCH in out and meta(lap["repo"], lap["rel"])["branch"] == BRANCH


def test_release_returns_it_to_plain_pending(lap, capsys):
    hold(lap)
    out_err(capsys, "claim", "zeta/L1", "--release")
    m = meta(lap["repo"], lap["rel"])
    assert m["status"] == "pending" and "holder" not in m and "branch" not in m
    assert git(lap["repo"], "status", "--porcelain", "--", lap["rel"]) == ""


def test_release_refuses_a_prompt_with_no_laptop_hold(lap, capsys):
    out = out_err(capsys, "claim", "zeta/L1", "--release", code=2)
    assert "no laptop hold" in out


# --- the hold is live everywhere a holder is checked ----------------------------------------------------------------


@pytest.mark.parametrize("args", [
    ("claim", "zeta/L1", "--session", SID),
    ("claim", "zeta/L1", "--session", SID, "--force", "owner said so"),
    ("run", "zeta/L1"),
    ("set", "zeta/L1", "running"),
    ("set", "zeta/L1", "skipped", "--force", "owner said so"),
])
def test_claim_run_and_set_are_refused_even_with_force(lap, capsys, args):
    hold(lap)
    out = out_err(capsys, *args, code=2)
    assert MSG in out
    m = meta(lap["repo"], lap["rel"])
    assert m["status"] == "pending" and m["holder"] == "laptop" and "session_id" not in m


def test_holder_refusal_names_the_branch(lap):
    hold(lap)
    view = cc.View(st.load_config(), NOW.timestamp())
    p = cc.find_prompt(view, "zeta/L1")
    assert MSG in cc.holder_refusal(view, p, argparse.Namespace(force="x"), me=SID)


def test_mark_running_refuses_a_laptop_hold_unless_laptop_ok(lap):
    hold(lap)
    spec = st.load_config()["prompts"]
    assert pc.mark_running(spec, lap["rel"], SID, set()) is None
    assert meta(lap["repo"], lap["rel"])["status"] == "pending"
    assert pc.mark_running(spec, lap["rel"], SID, set(), laptop_ok=True, extra={"holder": None}) == "pending"
    m = meta(lap["repo"], lap["rel"])
    assert m["status"] == "running" and m["session_id"] == SID and "holder" not in m


def test_a_run_message_in_the_hook_is_refused_with_the_message(lap):
    hold(lap)
    notice = st.track("UserPromptSubmit", {"session_id": SID, "cwd": "/elsewhere",
                                           "prompt": f"run {lap['repo'] / lap['rel']}"})
    s = st.load_session(SID)
    assert MSG in (s.get("claim_notice") or notice or "")
    assert not s.get("prompt_claimed")
    m = meta(lap["repo"], lap["rel"])
    assert m["status"] == "pending" and m["holder"] == "laptop"


def test_next_prompts_holds_it_with_the_reason(lap):
    view = cc.View(st.load_config(), NOW.timestamp())
    assert any(r["rel"] == lap["rel"] for r in pp.next_prompts(view, None, True)["start"])
    hold(lap)
    got = pp.next_prompts(cc.View(st.load_config(), NOW.timestamp()), None, True)
    assert not any(r["rel"] == lap["rel"] for r in got["start"])
    why = next(r["why"] for r in got["held"] if r["rel"] == lap["rel"])
    assert f"held for laptop work on {BRANCH}" in why


def test_progress_does_not_offer_it_as_the_modules_next(lap):
    hold(lap)
    view = cc.View(st.load_config(), NOW.timestamp())
    zeta = next(m for m in view.modules if m["module"] == "zeta")
    assert zeta["next"] is None or zeta["next"].rel != lap["rel"]


def test_status_label_shows_the_laptop_branch(lap):
    hold(lap)
    p = next(q for q in pc.scan(st.load_config()) if q.rel == lap["rel"])
    assert pc.status_label(p, []) == f"pending · laptop: {BRANCH}"
    assert pc.status_label(p, [], short=True) == f"pending · laptop: {BRANCH}"


def test_laptop_hold_reads_pending_holds_only():
    assert pc.laptop_hold({"status": "pending", "holder": "laptop", "branch": BRANCH}) == BRANCH
    assert pc.laptop_hold({"holder": "laptop", "branch": BRANCH}) == BRANCH  # no status = pending
    assert pc.laptop_hold({"status": "running", "holder": "laptop", "branch": BRANCH}) is None
    assert pc.laptop_hold({"status": "pending", "branch": BRANCH}) is None


# --- conductor, conduct add, board ----------------------------------------------------------------------------------


LAPTOP_META = {"id": "CC99", "status": "pending", "holder": "laptop", "branch": BRANCH,
               "updated": "\"2026-10-30T15:00:00-04:00\""}


@pytest.fixture
def held_box(cbox, fakebin, monkeypatch):
    """CC60's box (a fake ``claude`` under /dev/shm, which is not noexec) with ops/CC99 held for the laptop."""
    monkeypatch.setenv("CC_CLAUDE_BIN", str(fakebin / "claude"))
    write_prompt(cbox, "ops/Ops-CC99-X.md", LAPTOP_META)
    return cbox


def test_the_conductor_does_not_pick_it(held_box, capsys):
    assert run9("conduct", "--dry-run") == 0
    assert "start  ops/CC99" not in capsys.readouterr().out
    view = cc.View(st.load_config(), time.time())
    assert not any(c["ref"] == "ops/CC99" for c in cc.conduct_candidates(view, None))


def test_conduct_add_refuses_it(held_box, capsys):
    capsys.readouterr()
    assert run9("conduct", "add", "ops/CC99") == 1
    assert f"held for laptop work on {BRANCH}" in capsys.readouterr().err


def test_the_board_lists_it_under_laptop(held_box, tmp_path):
    desk = tmp_path / "desk"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"].update(desk={"enabled": True, "dir": str(desk)}, cap=0)
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    assert run9("conduct") == 0
    board = json.loads((desk / "board.json").read_text())["board"]
    assert board["laptop"] == [{"ref": "ops/CC99", "title": "x", "branch": BRANCH,
                                "since": "2026-10-30T15:00:00-04:00"}]
    assert not any(r["ref"] == "ops/CC99" for r in board["start"])


# --- adopt-branch ---------------------------------------------------------------------------------------------------


def test_adopt_branch_makes_a_worktree_and_runs_it_under_the_caller(lap, capsys):
    head = push_branch(lap)
    hold(lap)
    (lap["repo"] / "venv").mkdir()
    out = out_err(capsys, "adopt-branch", "zeta/L1")
    wt = lap["tmp"] / "wts" / "zeta-l1-laptop"
    assert str(wt) in out and "/verify" in out and "affected_tests.py --run" in out
    assert git(wt, "rev-parse", "--abbrev-ref", "HEAD") == BRANCH
    assert git(wt, "rev-parse", "--abbrev-ref", "@{u}") == f"origin/{BRANCH}"
    assert git(wt, "rev-parse", "HEAD") == head
    assert (wt / "venv").is_symlink() and os.readlink(wt / "venv") == str(lap["repo"] / "venv")
    m = meta(lap["repo"], lap["rel"])
    assert m["status"] == "running" and m["session_id"] == SID and "holder" not in m and m["branch"] == BRANCH
    assert git(lap["repo"], "status", "--porcelain", "--", lap["rel"]) == ""


def test_adopt_branch_without_a_venv_adds_no_symlink(lap, capsys):
    push_branch(lap)
    hold(lap)
    out_err(capsys, "adopt-branch", "zeta/L1")
    assert not os.path.lexists(lap["tmp"] / "wts" / "zeta-l1-laptop" / "venv")


def test_adopt_branch_refuses_a_prompt_with_no_hold(lap, capsys):
    out = out_err(capsys, "adopt-branch", "zeta/L1", code=2)
    assert "no laptop hold" in out and not (lap["tmp"] / "wts").exists()


def test_adopt_branch_refuses_a_branch_missing_on_origin(lap, capsys):
    hold(lap)
    out = out_err(capsys, "adopt-branch", "zeta/L1", code=2)
    assert "not on origin" in out and not (lap["tmp"] / "wts" / "zeta-l1-laptop").exists()
    assert meta(lap["repo"], lap["rel"])["holder"] == "laptop"


def test_adopt_branch_refuses_a_hand_written_branch_that_is_not_laptop(lap, capsys):
    hold(lap)
    path = Path(lap["repo"]) / lap["rel"]
    path.write_text(path.read_text().replace(f"branch: {BRANCH}", "branch: --orphan"))
    out = out_err(capsys, "adopt-branch", "zeta/L1", code=2)
    assert "not a laptop branch" in out and not (lap["tmp"] / "wts" / "zeta-l1-laptop").exists()


def test_adopt_branch_refuses_an_existing_worktree_path(lap, capsys):
    push_branch(lap)
    hold(lap)
    (lap["tmp"] / "wts" / "zeta-l1-laptop").mkdir(parents=True)
    out = out_err(capsys, "adopt-branch", "zeta/L1", code=2)
    assert "exists" in out and meta(lap["repo"], lap["rel"])["holder"] == "laptop"


def test_adopt_branch_refuses_a_caller_that_is_not_a_live_session(lap, capsys, monkeypatch):
    push_branch(lap)
    hold(lap)
    monkeypatch.setattr(pr, "own_session_ids", lambda: {"nobody00-0000"})
    out_err(capsys, "adopt-branch", "zeta/L1", code=2)
    assert meta(lap["repo"], lap["rel"])["holder"] == "laptop"
    assert not (lap["tmp"] / "wts" / "zeta-l1-laptop").exists()


def test_adopt_branch_refuses_a_repo_that_is_not_configured(lap, capsys):
    push_branch(lap)
    hold(lap)
    out = out_err(capsys, "adopt-branch", "zeta/L1", "--repo", str(lap["tmp"]), code=2)
    assert "not a configured repo" in out


# --- doctor ---------------------------------------------------------------------------------------------------------


def _iso_days_ago(days):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - days * 86400))


def test_doctor_warns_for_a_stale_hold_and_not_for_a_fresh_one(lap):
    push_branch(lap, BRANCH, when=_iso_days_ago(10))
    push_branch(lap, "laptop/fresh", when=_iso_days_ago(1))
    hold(lap)
    rel2 = add(lap["repo"], "Zeta", "L4", "pending")
    assert run("claim", "zeta/L4", "--laptop", "laptop/fresh") == 0
    checks = cc_doctor.check_laptop_holds(st.load_config(), time.time())
    warns = [c for c in checks if c.status == "WARN"]
    assert len(warns) == 1 and "zeta/L1" in warns[0].text and BRANCH in warns[0].text
    assert "claim zeta/L1 --release" in warns[0].fix
    assert "zeta/L4" not in " ".join(c.text for c in warns) and meta(lap["repo"], rel2)["holder"] == "laptop"


def test_doctor_warns_for_a_hold_never_pushed_after_7_days(lap):
    add(lap["repo"], "Zeta", "L5", "pending", holder="laptop", branch="laptop/never",
        updated=f"\"{_iso_days_ago(8)}\"")
    add(lap["repo"], "Zeta", "L6", "pending", holder="laptop", branch="laptop/new",
        updated=f"\"{_iso_days_ago(2)}\"")
    warns = [c for c in cc_doctor.check_laptop_holds(st.load_config(), time.time()) if c.status == "WARN"]
    assert len(warns) == 1 and "zeta/L5" in warns[0].text and "never pushed" in warns[0].text


def test_doctor_passes_with_no_holds(lap):
    checks = cc_doctor.check_laptop_holds(st.load_config(), time.time())
    assert [c.status for c in checks] == ["PASS"]


def test_status_next_module_and_work_show_the_laptop_branch(lap, capsys):
    hold(lap)
    for args in (("status", "zeta"), ("next",), ("--module", "zeta"), ("work",)):
        o = out_err(capsys, *args)
        assert f"laptop work on {BRANCH}" in o or f"laptop: {BRANCH}" in o, args


def test_the_board_always_has_a_laptop_list(cbox, fakebin, tmp_path, monkeypatch):
    """The desk reads ``data.board.laptop``: inside the board dict, beside ``next``/``start``, ``[]`` with no hold."""
    monkeypatch.setenv("CC_CLAUDE_BIN", str(fakebin / "claude"))
    desk = tmp_path / "desk"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"].update(desk={"enabled": True, "dir": str(desk)}, cap=0)
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    assert run9("conduct") == 0
    doc = json.loads((desk / "board.json").read_text())
    assert doc["board"]["laptop"] == [] and {"next", "start"} <= set(doc["board"]) and "laptop" not in doc
