# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC29b (2026-11-10, #985): each NEW failure of a finished night becomes one fix prompt (no duplicates), the morning
report reads the right night and lists the deploy windows and runs of the last 24 h, the morning tidy, and
``morning_run.py`` runs the morning steps and pushes one line."""
import fcntl
import json
from datetime import datetime
from pathlib import Path

import pytest

import morning_run as mr
import prompt_center as pc
import prompt_cleanup as pcl
import prompt_morning as pm
from conftest import commit_file, git
from test_command_center_cc29 import gh, morning_dirs, view  # noqa: F401
from test_command_center_cc9 import LIVE_SID, NOW, box, fakebin, run, write_prompt  # noqa: F401

TODAY = NOW[:10]  # 2026-10-30
NIGHT = "2026-10-29"  # the night the morning of TODAY reads


def night_json(d, date=NIGHT, status="finished", new=None, **extra):
    data = {"date": date, "status": status, "verdict": "new-failures", "main_sha": "abcdef1234567",
            "started": "21:00", "finished": "05:10", "new_failures": new or [], **extra}
    (d / f"{date}.json").write_text(json.dumps(data))
    return data


NEW_X = {"file": "tests/test_x.py", "kind": "pure", "verdict": "NEW-FAILURES",
         "nodes": ["tests/test_x.py::a", "tests/test_x.py::b[p-1]"], "tail": "E   assert 1 == 2",
         "brought_by": {"merge": "0123456789abc", "subject": "Merge agents-a2: y (A2, #916)", "issue": "916",
                        "prompt": "A2"}}
NEW_Y = {"file": "tests/test_y.py", "kind": "full", "nodes": ["tests/test_y.py::c"], "brought_by": None}


def fix_prompts(box):
    return sorted(p.relative_to(box) for p in (box / "docs/Prompts").rglob("*-NF*-Fix-*.md"))


def meta_of(box, rel):
    return pc.parse_frontmatter((box / rel).read_text())[0]


# --- the right night ----------------------------------------------------------------------------------------

def test_the_morning_reads_the_night_named_for_the_evening_before(morning_dirs):
    night_json(morning_dirs[0])
    assert pm.night_for(TODAY)[0] == NIGHT
    night_json(morning_dirs[0], date=TODAY, status="running")  # a night started this afternoon is the newer one
    assert pm.night_for(TODAY)[0] == TODAY
    assert pm.night_for("2026-10-01") == ("2026-09-30", None)


def test_a_dry_run_or_running_night_is_no_night(morning_dirs, box):
    dry = night_json(morning_dirs[0], status="dry-run", new=[NEW_X], dry_run=True)
    assert "was a dry run" in pm.night_lines(dry)[0] and not pm.is_real_night(dry)
    assert pm.fix_rows(view(), dry, NIGHT) == ([], [])
    running = night_json(morning_dirs[0], status="running", new=[NEW_X])
    assert "still running" in pm.night_lines(running)[0]
    assert pm.fix_rows(view(), running, NIGHT) == ([], [])


# --- Do 1: fix prompts --------------------------------------------------------------------------------------

def test_one_fix_prompt_per_new_failure_in_the_module_that_brought_it(box, gh, morning_dirs, capsys):
    night_json(morning_dirs[0], new=[NEW_X, NEW_Y])
    assert run("night-fixes") == 0
    files = fix_prompts(box)
    assert [f.name for f in files] == ["Ops-NF20261029b-Fix-test-y.md", "agents-NF20261029a-Fix-test-x.md"]
    mx = meta_of(box, files[1])
    assert (mx["module"], mx["id"], mx["kind"], mx["status"]) == ("agents", "NF20261029a", "night-fix", "pending")
    assert mx["fix_for"] == f"nightly {NIGHT} tests/test_x.py" and str(mx["issue"]) == "977"
    assert mx["nodes"] == NEW_X["nodes"] and mx["brought_by"]["merge"] == "0123456789abc"
    text = (box / files[1]).read_text()
    assert "`012345678` (Merge agents-a2: y (A2, #916)), prompt A2, issue #916" in text
    assert "E   assert 1 == 2" in text and "- `tests/test_x.py::b[p-1]`" in text
    my = meta_of(box, files[0])
    assert my["module"] == "ops" and "not traced" in (box / files[0]).read_text()
    assert [c[:2] for c in gh] == [("issue", "create")] * 2
    assert git(box, "status", "--porcelain", "--", *map(str, files)) == ""  # committed, these files only
    assert "2 fix prompts from the night of 2026-10-29" in git(box, "log", "-1", "--format=%s")
    capsys.readouterr()
    assert run("top", "--json") == 0
    top = json.loads(capsys.readouterr().out)["top"]
    assert {f"{r['module']}/{r['id']}" for r in top[:2]} == {"agents/NF20261029a", "ops/NF20261029b"}
    assert all(r["lane"] == 0 for r in top[:2])


def test_a_failure_with_an_open_fix_prompt_is_not_filed_twice(box, gh, morning_dirs, capsys):
    write_prompt(box, "agents/Agents-A9-X.md", {"id": "A9", "status": "pending",
                                                "fix_for": '"nightly 2026-10-27 tests/test_x.py::a"'})
    write_prompt(box, "agents/Agents-A8-X.md", {"id": "A8", "status": "done",  # closed: a new failure files again
                                                "fix_for": '"nightly 2026-10-26 tests/test_y.py"'})
    night_json(morning_dirs[0], new=[NEW_X, NEW_Y, dict(NEW_Y)])  # the same file twice in one night: once
    assert run("night-fixes", "--no-commit") == 0
    out = capsys.readouterr().out
    assert "skipped tests/test_x.py: already has an open fix prompt (agents/A9)" in out
    assert [f.name for f in fix_prompts(box)] == ["Ops-NF20261029a-Fix-test-y.md"]
    assert run("night-fixes", "--no-commit") == 0  # a second morning run files nothing new
    assert len(fix_prompts(box)) == 1 and len(gh) == 1


def test_night_fixes_dry_run_writes_nothing_and_no_night_files_nothing(box, gh, morning_dirs, capsys):
    assert run("night-fixes") == 0
    assert "no night results" in capsys.readouterr().out
    night_json(morning_dirs[0], new=[NEW_X])
    assert run("night-fixes", "--dry-run") == 0
    assert "kind: night-fix" in capsys.readouterr().out
    assert fix_prompts(box) == [] and gh == []


def test_the_report_names_the_fix_prompts_of_its_night(box, gh, morning_dirs, capsys):
    night_json(morning_dirs[0], new=[NEW_X])
    assert run("night-fixes", "--no-commit") == 0
    capsys.readouterr()
    assert run("morning") == 0
    out = capsys.readouterr().out
    assert "NEW failure `tests/test_x.py` (2 nodes): brought by A2" in out
    assert "- Fix prompt **agents/NF20261029a** (pending) for `tests/test_x.py`, #977: `run " in out


# --- Do 2: deploy windows in the report ---------------------------------------------------------------------

def _ts(text):
    return datetime.fromisoformat(text).timestamp()


def deploy_records(tmp_path):
    base = tmp_path / "tracker" / "deploys"
    (base / "windows").mkdir(parents=True)

    def win(stamp, **rec):
        (base / "windows" / f"{stamp}.json").write_text(json.dumps(rec))

    def dep(stamp, **rec):
        (base / f"{stamp}.json").write_text(json.dumps({"id": stamp, **rec}))

    win("20261029T1100", window="11:00", start="2026-10-29T11:00:03", result="shipped", why="old")  # > 24 h
    win("20261030T1100", window="11:00", start="2026-10-30T11:00:05", result="shipped",
        why="2 units: web, app-celery", prompts=["agents/A1", "agents/A2"], units=["web", "app-celery"])
    dep("20261030T110010", session="window 11:00", started=str(int(_ts("2026-10-30T11:00:10"))), result="ok",
        steps=[{"unit": "web", "proofs": [
            {"cmd": "systemctl show -p ActiveEnterTimestamp,ActiveState app", "out": "started 2026-10-30T11:01:00"},
            {"cmd": "systemctl show -p ActiveEnterTimestamp,ActiveState app-web@2", "out": "started 2026-10-30T11:01:30"},
            {"cmd": "curl health", "out": "200 200 200"}]},
               {"unit": "app-celery", "proofs": [
            {"cmd": "systemctl show -p ActiveEnterTimestamp,ActiveState app-celery", "out": "started 2026-10-30T11:02:00"}]}])
    win("20261030T1500", window="15:00", start="2026-10-30T15:00:02", result="wait",
        why="a migration ships unapplied: 0042_x", needs="session or owner")
    dep("20261030T093000", session="abcd1234-0000", started=str(int(_ts("2026-10-30T09:30:00"))), result="ok",
        plan={"prompts": ["agents/A7"]}, steps=[{"unit": "app-voice", "proofs": [
            {"cmd": "systemctl show -p ActiveEnterTimestamp,ActiveState app-voice", "out": "started 2026-10-30T09:31:00"}]}])


def test_deploys_lists_what_shipped_with_unit_start_times_and_what_waited(box, tmp_path, morning_dirs, capsys):
    deploy_records(tmp_path)
    lines = pm.deploy_lines(_ts(NOW))
    assert len(lines) == 3 and not any("old" in ln for ln in lines)
    assert lines[0] == ("- 10-30 11:00 window 11:00: **shipped**: 2 units: web, app-celery; deploy 20261030T110010 ok: "
                        "app 2026-10-30T11:01:00, app-web@2 2026-10-30T11:01:30, app-celery 2026-10-30T11:02:00; "
                        "prompts agents/A1, agents/A2")
    assert lines[1] == ("- 10-30 15:00 window 15:00: **wait**: a migration ships unapplied: 0042_x "
                        "(needs: session or owner)")
    assert lines[2] == "- 10-30 09:30 `/deploy` 20261030T093000 (abcd1234): **ok**: app-voice 2026-10-30T09:31:00; prompts agents/A7"
    assert run("morning") == 0
    out = capsys.readouterr().out
    assert "## Deploys (last 24 h)" in out and lines[0] in out and "arrive with CC28" not in out


def test_deploys_says_so_when_nothing_ran(box, morning_dirs):
    assert pm.deploy_lines(_ts(NOW)) == ["- No deploy window or deploy run in the last 24 h."]


# --- Do 3: tidy ----------------------------------------------------------------------------------------------

@pytest.fixture
def trees(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit_file(r, "a.txt", "a", "init")
    wt = tmp_path / "wt"
    for name in ("landed", "dirty", "live", "ahead"):
        git(r, "worktree", "add", "-q", "-b", name, str(wt / name), "main")
    (wt / "dirty" / "a.txt").write_text("edited")
    commit_file(wt / "ahead", "b.txt", "b", "not on main")
    sbx = tmp_path / "sbx"
    git(r, "worktree", "add", "-q", "--detach", str(sbx / "sbx-security-L1-1"), "main")
    (sbx / "sbx-nightly-2026-10-29-1").mkdir(parents=True)
    return r, wt, sbx


def test_tidy_removes_only_landed_clean_trees_nobody_uses(trees, tmp_path):
    r, wt, sbx = trees
    rows = pcl.tidy_plan([str(r)], {str(wt / "live")}, {}, busy=set(), sbx_root=str(sbx),
                         night_lock=str(tmp_path / "no-such.lock"))
    got = {Path(x["path"]).name: (x["action"], x["why"]) for x in rows}
    assert got["landed"] == ("remove", "landed and clean, nobody works here")
    assert got["dirty"][0] == "keep" and "uncommitted" in got["dirty"][1]
    assert got["live"] == ("keep", "a live session works here")
    assert got["ahead"][0] == "keep" and "not on main" in got["ahead"][1]
    assert got["sbx-security-L1-1"][0] == "keep"  # a prompt's frozen copy: its own `set … done` removes it
    assert got["sbx-nightly-2026-10-29-1"] == ("remove", "a night's leftover sandbox copy")
    assert "repo" not in got  # the main tree is never a candidate
    pcl.apply(rows, say=lambda m: None)
    assert not (wt / "landed").exists() and (wt / "dirty").exists() and (wt / "live").exists()
    assert not (sbx / "sbx-nightly-2026-10-29-1").exists()
    assert "landed" not in git(r, "branch", "--list")


def test_tidy_keeps_the_nights_copies_while_the_night_runs(trees, tmp_path):
    r, wt, sbx = trees
    lock = tmp_path / "night.lock"
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        rows = pcl.tidy_plan([str(r)], set(), {}, busy=set(), sbx_root=str(sbx), night_lock=str(lock))
    got = {Path(x["path"]).name: x["action"] for x in rows}
    assert got["sbx-nightly-2026-10-29-1"] == "keep" and got["landed"] == "remove"
    assert not pcl.lock_held(str(lock)) and not pcl.lock_held(str(tmp_path / "absent.lock"))
    assert not (tmp_path / "absent.lock").exists()  # the check never creates the lock file


def test_tidy_dry_run_changes_nothing(box, capsys):
    assert run("tidy", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "dry run: nothing moved" in out or "nothing to move" in out


# --- Do 4: the morning after the night -----------------------------------------------------------------------

class FakeRun:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __call__(self, cmd, **kw):
        import subprocess
        self.calls.append(cmd)
        name = cmd[2] if len(cmd) > 2 and cmd[1].endswith("command_center.py") else cmd[0]
        out = "Morning 2026-10-30: 3 proofs owed (1 with no live holder) · 1 fix tasks · report /r\n" \
            if "--summary" in cmd else "email sent: morning; bell sent: morning\n"
        return subprocess.CompletedProcess(cmd, 1 if name in self.fail else 0, out, "")


def test_report_runs_the_morning_steps_in_order_then_pushes_one_line(tmp_path):
    out = tmp_path / "nightly"
    out.mkdir()
    night_json(out)
    fake, logs = FakeRun(), []
    rc = mr.morning(TODAY, run=fake, report_dir=tmp_path / "m", out_dir=out, lock=str(tmp_path / "l"), log=logs.append)
    assert rc == 0
    cc_steps = [c[2] for c in fake.calls if c[1].endswith("command_center.py")]
    assert cc_steps == ["night-fixes", "tidy", "proof-sweep", "land-sweep", "morning", "morning"]  # CC55: land sweep
    push = fake.calls[-1]
    assert push[0].endswith("scripts/vault_exec.sh") and push[1].endswith("venv/bin/python")
    alert = json.loads(push[-1])
    assert alert["level"] == "ok" and alert["key"] == "morning"
    assert alert["why"] == ("Morning 2026-10-30: 3 proofs owed (1 with no live holder) · 1 fix tasks · report /r"
                            " · night 2026-10-29 new-failures")
    assert "o.send(" in push[-2]


def test_report_names_a_failed_step_waits_out_the_night_and_runs_once_a_day(tmp_path):
    fake, logs = FakeRun(fail={"tidy"}), []
    kw = dict(report_dir=tmp_path / "m", out_dir=tmp_path, log=logs.append)
    assert mr.morning(TODAY, run=fake, lock=str(tmp_path / "l"), **kw) == 1
    assert json.loads(fake.calls[-1][-1])["why"].endswith(" · night none recorded · FAILED: tidy")
    lock = tmp_path / "night.lock"
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fake2 = FakeRun()
        assert mr.morning(TODAY, run=fake2, lock=str(lock), **kw) == 3 and fake2.calls == []
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / f"{TODAY}.md").write_text("x")
    fake3 = FakeRun()
    assert mr.morning(TODAY, run=fake3, lock=str(lock), **kw) == 0 and fake3.calls == []
    assert mr.morning(TODAY, run=fake3, lock=str(lock), again=True, **kw) == 0 and fake3.calls
