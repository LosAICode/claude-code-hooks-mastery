# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC29 (2026-11-09, split by the owner): one generated proof-sweep prompt a day with its issue, ``top`` ranks fix
tasks then today's sweep first, the SessionStart summary, one issue comment per stage reached (on-main, deployed,
done), and the morning report (the night's section from CC27's JSON when it exists)."""
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

import command_center as cc
import prompt_center as pc
import prompt_issues as pi
import prompt_morning as pm
from conftest import git
from test_command_center_cc9 import LIVE_SID, NOW, box, fakebin, run, write_prompt  # noqa: F401

TODAY = NOW[:10]
SWEEP = "docs/Prompts/Ops/Ops-PS20261030-Proof-Sweep.md"
DONE_WHEN = "# x\n\n## Done when\n- live: probe 320 sees 200\n"


def view():
    return cc.View(cc.load_config(), datetime.fromisoformat(NOW).timestamp())


def meta_of(box, rel):
    return pc.parse_frontmatter((box / rel).read_text())[0]


def deployed(r, name, pid, when, **extra):
    write_prompt(r, f"agents/{name}", {"id": pid, "status": "deployed", "deployed": f'"{when}"', **extra}, DONE_WHEN)


def sweep_file(r, date, status, issue=None, session=None):
    meta = {"module": "ops", "id": pm.sweep_id(date), "kind": "proof-sweep", "sweep_date": f'"{date}"', "status": status}
    if issue:
        meta["issue"] = f'"{issue}"'
    if session:
        meta["session_id"] = session
    write_prompt(r, f"Ops/Ops-{pm.sweep_id(date)}-Proof-Sweep.md", meta)


@pytest.fixture
def gh(monkeypatch):
    """Fake ``gh``: records each call; ``issue create`` answers with issue 977's URL."""
    calls = []

    def fake(repo, *args):
        calls.append(args)
        return "https://github.com/o/r/issues/977\n" if args[:2] == ("issue", "create") else ""

    monkeypatch.setattr(pi, "gh", fake)
    return calls


@pytest.fixture
def morning_dirs(tmp_path, monkeypatch):
    night, reports = tmp_path / "nightly", tmp_path / "morning"
    night.mkdir()
    monkeypatch.setenv("NIGHTLY_RESULTS_DIR", str(night))
    monkeypatch.setenv("CC_MORNING_DIR", str(reports))
    return night, reports


# --- Do 4: the proof sweep --------------------------------------------------------------------------------

def test_sweep_lists_free_hand_deployed_prompts_once_oldest_first_with_its_issue(box, gh, capsys):
    # CC129: a sweep lists only free-hand proofs; one waiting on the owner (A5) is counted, never listed
    deployed(box, "Agents-A5-X.md", "A5", "2026-10-21T09:00:00", needs_owner='"one real SMS (~2 cr)?"')
    deployed(box, "Agents-A4-X.md", "A4", "2026-10-25T09:00:00", proof='"probe 321 sees the menu"')
    deployed(box, "Agents-A3-X.md", "A3", "2026-10-20T09:00:00", proof_owed='"2026-10-20T09:00:00"', needs_owner="no")
    assert run("proof-sweep") == 0
    text = (box / SWEEP).read_text()
    body = text.split("## The prompts", 1)[1].split("\n## Do\n", 1)[0]
    assert body.index("agents/A3") < body.index("agents/A4")
    assert body.count("agents/A3") == 1 and body.count("agents/A4") == 1
    assert "agents/A1" not in body and "agents/A2" not in body  # on-main: not live yet
    assert "(proof owed)" in body.split("agents/A4")[0]  # A3 had no live holder at deploy
    assert "Proof on record: probe 321 sees the menu" in body
    assert "agents/A5" not in text and "Not in this batch: 1 owner" in text
    assert "No proof written down" in body.split("agents/A4")[0]
    assert "we don't rush through proofs" in text  # the owner's words, verbatim
    meta = meta_of(box, SWEEP)
    assert (meta["id"], meta["kind"], meta["status"], str(meta["issue"])) == ("PS20261030", "proof-sweep", "pending", "977")
    assert [c[:2] for c in gh] == [("issue", "create")]
    assert "proof sweep" in git(box, "log", "-1", "--format=%s")
    assert git(box, "status", "--porcelain", "--", SWEEP) == ""  # committed
    p = cc.find_prompt(view(), "ops/PS20261030")
    assert p.module == "ops" and p.status == "pending"


def test_sweep_keeps_a_claimed_sweep_and_dry_run_writes_nothing(box, gh, capsys):
    sweep_file(box, TODAY, "running")
    before = (box / SWEEP).read_text()
    assert run("proof-sweep") == 1
    assert "a session has it" in capsys.readouterr().err
    assert (box / SWEEP).read_text() == before and gh == []
    (box / SWEEP).unlink()
    assert run("proof-sweep", "--dry-run") == 0
    assert "## The prompts" in capsys.readouterr().out
    assert not (box / SWEEP).exists() and gh == []


def test_sweep_supersedes_an_older_pending_sweep_and_closes_its_issue(box, gh, capsys):
    sweep_file(box, "2026-10-29", "pending", issue="970")
    sweep_file(box, "2026-10-28", "running", session=LIVE_SID)  # a live session has it: left alone (CC129)
    assert run("proof-sweep", "--no-commit") == 0
    old = meta_of(box, "docs/Prompts/Ops/Ops-PS20261029-Proof-Sweep.md")
    assert old["status"] == "superseded" and SWEEP in old["notes"]
    assert meta_of(box, "docs/Prompts/Ops/Ops-PS20261028-Proof-Sweep.md")["status"] == "running"
    assert ("issue", "close", "970") in [c[:3] for c in gh]


def test_sweep_rewrites_todays_pending_sweep_and_keeps_its_issue(box, gh, capsys):
    sweep_file(box, TODAY, "pending", issue="975")
    deployed(box, "Agents-A3-X.md", "A3", "2026-10-20T09:00:00")
    assert run("proof-sweep", "--no-commit") == 0
    assert "agents/A3" in (box / SWEEP).read_text()
    assert str(meta_of(box, SWEEP)["issue"]) == "975" and gh == []


# --- Do 5: the queue --------------------------------------------------------------------------------------

def test_top_ranks_fix_tasks_then_todays_sweep_then_the_rest(box, capsys):
    write_prompt(box, "agents/Agents-A6-X.md", {"id": "A6", "status": "pending", "priority": "high"})
    write_prompt(box, "agents/Agents-A5-X.md", {"id": "A5", "status": "pending",
                                                "fix_for": '"nightly 2026-10-30 tests/test_x.py::test_y"'})
    sweep_file(box, TODAY, "pending")
    sweep_file(box, "2026-10-29", "pending")  # yesterday's: no lane
    assert run("top", "--json") == 0
    top = json.loads(capsys.readouterr().out)["top"]
    refs = [f"{r['module']}/{r['id']}" for r in top]
    assert refs[:3] == ["agents/A5", "ops/PS20261030", "agents/A6"]
    assert top[0]["why"].endswith("fix: nightly 2026-10-30 tests/test_x.py::test_y") and top[0]["lane"] == 0
    assert top[1]["why"] == "today's proof sweep"


# --- Do 6: session start ----------------------------------------------------------------------------------

def test_session_summary_is_short_and_names_three_paths_to_run(box, morning_dirs, capsys):
    deployed(box, "Agents-A3-X.md", "A3", "2026-10-20T09:00:00", proof_owed='"2026-10-20T09:00:00"')
    write_prompt(box, "agents/Agents-A6-X.md", {"id": "A6", "status": "pending"})
    assert run("morning", "--summary") == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) <= pm.SUMMARY_MAX_LINES
    assert lines[0].startswith(f"Morning {TODAY}: 1 proofs owed (1 with no live holder) · 0 fix tasks")
    paths = [ln.split("run ", 1)[1].split()[0] for ln in lines if " run " in ln]
    assert all((box / x).is_file() for x in paths)  # CC39: repo-relative, as `run` takes them
    # CC46: the on-main A1/A2 and the deployed A3 wait on a deploy or a proof; only the pending A6 is offered
    assert [Path(x).name for x in paths] == ["Agents-A6-X.md"]


def test_session_start_hook_adds_the_summary_on_startup_not_on_resume(box, morning_dirs, monkeypatch):
    hook = Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "session_start.py"
    sys.path.insert(0, str(hook.parent))
    import session_start as ss

    monkeypatch.setattr(ss.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "Morning x\n  1. run /p", ""))
    assert ss.morning_summary("startup") == "Morning x\n  1. run /p"
    assert ss.morning_summary("resume") == ""

    def slow(*a, **k):
        raise subprocess.TimeoutExpired(a, ss.MORNING_TIMEOUT_S)

    monkeypatch.setattr(ss.subprocess, "run", slow)
    assert ss.morning_summary("startup") == ""  # over budget: the session starts anyway


# --- Do 7: one issue comment per stage reached ------------------------------------------------------------

def test_auto_comment_rules(monkeypatch):
    monkeypatch.setenv("CC_AUTO_COMMENT", "1")
    assert cc.auto_comment("on-branch", "on-main") and cc.auto_comment("on-main", "deployed") \
        and cc.auto_comment("deployed", "done")
    assert not cc.auto_comment("on-main", "on-main")  # a re-set (a new --commit) posts nothing
    assert not cc.auto_comment("running", "on-branch") and not cc.auto_comment("pending", "running")
    assert not cc.auto_comment("on-branch", "on-main", no_comment=True)
    monkeypatch.setenv("CC_AUTO_COMMENT", "0")
    assert not cc.auto_comment("on-branch", "on-main")


def test_set_posts_once_per_stage_and_never_fails_on_gh(box, gh, monkeypatch, capsys):
    monkeypatch.setenv("CC_AUTO_COMMENT", "1")
    write_prompt(box, "agents/Agents-A7-X.md", {"id": "A7", "status": "on-branch", "issue": '"981"'})
    assert run("set", "agents/A7", "on-main", "--no-tests", "fixture", "--no-commit") == 0
    assert [c[:3] for c in gh] == [("issue", "comment", "981")] and "on-branch → on-main" in gh[0][4]
    assert run("set", "agents/A7", "on-main", "--notes", "again", "--no-commit") == 0
    assert run("set", "agents/A7", "deployed", "--no-comment", "--no-commit") == 0
    assert len(gh) == 1

    def broken(repo, *args):
        raise subprocess.CalledProcessError(1, "gh")

    monkeypatch.setattr(pi, "gh", broken)
    assert run("set", "agents/A7", "done", "--proof", "probe 320 sees 200", "--keep-worktree", "--no-commit") == 0
    assert "NOT posted to #981" in capsys.readouterr().err
    assert meta_of(box, "docs/Prompts/agents/Agents-A7-X.md")["status"] == "done"


def test_deploy_check_apply_posts_one_comment_per_prompt_it_deploys(box, gh, monkeypatch, capsys):
    monkeypatch.setenv("CC_AUTO_COMMENT", "1")
    write_prompt(box, "agents/Agents-A8-X.md", {"id": "A8", "status": "on-main", "issue": '"982"'})
    v = view()
    results = [{"state": "live", "status": "on-main", "rel": "docs/Prompts/agents/Agents-A8-X.md", "module": "agents",
                "id": "A8", "name": "Agents-A8-X.md", "live_since": datetime.fromisoformat(NOW).timestamp()}]
    assert cc.apply_live(v, results, no_commit=True) == ["docs/Prompts/agents/Agents-A8-X.md"]
    assert [c[:3] for c in gh] == [("issue", "comment", "982")] and "on-main → deployed" in gh[0][4]


# --- Do 1 (the part with data now): the morning report + the /cc card ---------------------------------------

def test_report_without_a_night_says_so_and_lists_proofs_and_queue(box, morning_dirs, capsys):
    deployed(box, "Agents-A3-X.md", "A3", "2026-10-20T09:00:00", proof_owed='"2026-10-20T09:00:00"')
    assert cc.view_sections(view())["header"]["morning"] is None  # no report yet: no card
    assert run("morning", "--write") == 0
    text = (morning_dirs[1] / f"{TODAY}.md").read_text()
    assert "No night run recorded" in text
    assert "- agents/A3: deployed 2026-10-20T09:00:00, 10 d · owed · no proof written down" in text
    queue = text.split("## Today's queue")[1]
    assert "## Today's queue (top 5)" in text and "agents/A1 (on-main): " in queue
    assert "run " not in queue  # CC46: every row here is on-main or deployed: nothing to run
    card = cc.view_sections(view())["header"]["morning"]
    assert card.startswith(f"Morning {TODAY} · 1 proofs owed · report ")
    assert card in cc.render_html(view())


def test_report_reads_the_nights_json(box, morning_dirs, capsys):
    (morning_dirs[0] / f"{TODAY}.json").write_text(json.dumps({
        "date": TODAY, "main_sha": "abcdef1234567", "started": "21:00", "finished": "05:10", "verdict": "new-failures",
        "new_failures": [{"file": "tests/test_x.py", "nodes": ["tests/test_x.py::a", "tests/test_x.py::b"], "kind": "pure",
                          "brought_by": {"merge": "0123456789", "prompt": "agents/A2"}},
                         {"file": "tests/test_y.py", "nodes": ["tests/test_y.py::c"], "brought_by": None}]}))
    assert run("morning") == 0
    out = capsys.readouterr().out
    assert "Verdict **new-failures** on main `abcdef123`, 21:00 → 05:10." in out
    assert "NEW failure `tests/test_x.py` (2 nodes): brought by agents/A2 (merge `012345678`)" in out
    assert "NEW failure `tests/test_y.py` (1 node): cause not traced" in out
