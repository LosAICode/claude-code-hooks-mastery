# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC55 (owner 11-23: "too many prompts landing and waiting deploy, some for over 7 days"): finish before start.

No-unit work (docs, tests, scripts) leaves "waits deploy": deploy-check's apply sets it deployed (tidy and the morning
run it too) and the night closes a no-unit fix judged by the unit map, node by node, looking back over every finished
night. Stalled landings go to a session (salvage, rebase), not the owner; ``land-sweep`` writes the day's generated
landing prompt; ``status`` names a stalled landing as Run next ahead of new work; stages past their time carry ⚠."""
import json
from datetime import datetime
from pathlib import Path

import pytest

import cc_render
import command_center as cc
import morning_run as mr
import prompt_morning as pm
import prompt_plan as pp
import prompt_salvage as ps
from conftest import commit_file, git
from test_command_center_cc46 import NIGHT, fix, gh, meta_of, nights, sha_of, view  # noqa: F401  (fixtures)
from test_command_center_cc51 import OLD, row_of, salvage_json, worktree
from test_deploy_check import deploy, ts  # noqa: F401  (fixture)
from test_deploy_check import run as deploy_run
from test_prompt_status_folders import ROOT, run, tree  # noqa: F401  (fixture)

UNITS = {"rules": [{"paths": ["app/**"], "units": ["web"]}]}


def with_unit_map(repo):
    """The tree's tracker config gains a unit map: ``app/**`` needs web; scripts, docs and tests need no unit."""
    commit_file(repo, "units.json", json.dumps(UNITS), "map", when="2020-01-02T12:00:00")
    cfg_path = Path(repo).parent / "config.json"
    cfg = json.loads(cfg_path.read_text())
    cfg["prompts"]["unit_map"] = "units.json"
    cfg_path.write_text(json.dumps(cfg))


def write_night(date, main_sha, rows, status="finished"):
    """A night with full per-file rows (verdict, new_failures, known_failures)."""
    night = Path(__import__("os").environ["NIGHTLY_RESULTS_DIR"])
    (night / f"{date}.json").write_text(json.dumps({"date": date, "status": status, "main_sha": main_sha}))
    (night / date).mkdir(exist_ok=True)
    (night / date / "results.json").write_text(json.dumps({"results": rows}))


def night_of(date):
    return json.loads((Path(__import__("os").environ["NIGHTLY_RESULTS_DIR"]) / f"{date}.json").read_text())


# --- A1/A2: no-unit work leaves waits deploy ------------------------------------------------------------------------


def agents_meta(repo, ident):
    import prompt_center as pc

    (path,) = (repo / "docs/Prompts/agents").rglob(f"Agents-{ident}-X.md")  # tidy's sort may file it in Pending/
    return pc.parse_frontmatter(path.read_text())[0]


def test_apply_sets_a_no_unit_on_main_prompt_deployed_at_its_landing(deploy, capsys):
    assert deploy_run("deploy-check", "--apply") == 0
    m = agents_meta(deploy, "A08")  # docs only: no unit runs it
    assert m["status"] == "deployed"
    assert datetime.fromisoformat(m["deployed"]).timestamp() == ts("2026-10-30T12:30:00")
    for ident in ("A05", "A06", "A11", "A12"):  # waits on a unit, no commit, not in this repo
        assert agents_meta(deploy, ident)["status"] == "on-main", ident
    assert "A08" in git(deploy, "log", "-3", "--format=%s")


def test_tidy_applies_too_and_a_dry_run_writes_nothing(deploy, gh, capsys):
    assert deploy_run("tidy", "--dry-run") == 0
    assert agents_meta(deploy, "A08")["status"] == "on-main"
    assert deploy_run("tidy") == 0
    assert agents_meta(deploy, "A08")["status"] == "deployed"


def test_the_morning_chain_writes_the_land_sweep_after_the_proof_sweep():
    steps = mr.morning_steps("2026-10-30")
    names = [s[0] for s in steps]
    assert names.index("proof-sweep") < names.index("land-sweep") < names.index("morning")
    assert ["land-sweep", "--date", "2026-10-30"] in steps


# --- A3: the night closes no-unit fixes, node by node, looking back --------------------------------------------------


def test_a_scripts_and_tests_fix_with_no_unit_closes_from_on_main(tree, nights, gh):
    with_unit_map(tree)
    commit_file(tree, "scripts/run_tests.py", "x = 1\n", "harness", when="2020-01-03T00:00:00")
    sha = sha_of(tree)
    commit_file(tree, "tests/test_a.py", "x = 1\n", "test", when="2020-01-03T01:00:00")
    sha2 = sha_of(tree)
    fix(tree, "N7", "on-main", ["tests/test_a.py"], commits=f"[{sha[:9]}, {sha2[:9]}]")
    nights(sha_of(tree), {"tests/test_a.py": "PASS"})
    (row,) = pm.night_closes(view(), NIGHT, night_of(NIGHT))
    assert row["close"] and row["args"][-2:] == ["--no-deploy", "no unit runs it"]


def test_a_code_fix_on_main_is_listed_as_waiting_on_its_units_not_skipped(tree, nights, gh):
    with_unit_map(tree)
    commit_file(tree, "app/code.py", "y = 2\n", "code", when="2020-01-04T00:00:00")
    fix(tree, "N8", "on-main", ["tests/test_a.py"], commits=f"[{sha_of(tree)[:9]}]")
    nights(sha_of(tree), {"tests/test_a.py": "PASS"})
    (row,) = pm.night_closes(view(), NIGHT, night_of(NIGHT))
    assert not row["close"] and row["why"] == "waits deploy of web"


@pytest.mark.parametrize("known,new,closes", [
    (["tests/test_a.py::test_other"], [], True),       # an unrelated known failure: its own node passed
    (["tests/test_a.py::test_mine"], [], False),       # its own node is a known failure
    ([], ["tests/test_a.py::test_other"], False),      # a new failure in the file: never a pass
])
def test_known_failures_count_node_by_node(tree, nights, gh, known, new, closes):
    commit_file(tree, "tests/test_a.py", "x = 1\n", "fix a", when="2020-01-03T00:00:00")
    fix(tree, "N9", "deployed", ["tests/test_a.py"], commits=f"[{sha_of(tree)[:9]}]", nodes="[tests/test_a.py::test_mine]")
    write_night(NIGHT, sha_of(tree), [{"file": "tests/test_a.py", "verdict": "NEW-FAILURES" if new else "KNOWN-FAILURES",
                                      "known_failures": known, "new_failures": new}])
    (row,) = pm.night_closes(view(), NIGHT, night_of(NIGHT))
    assert row["close"] is closes
    if not closes:
        assert "tests/test_a.py" in row["why"]


def test_known_failures_without_nodes_keep_it_open(tree, nights, gh):
    commit_file(tree, "tests/test_a.py", "x = 1\n", "fix a", when="2020-01-03T00:00:00")
    fix(tree, "N10", "deployed", ["tests/test_a.py"], commits=f"[{sha_of(tree)[:9]}]")
    write_night(NIGHT, sha_of(tree), [{"file": "tests/test_a.py", "verdict": "KNOWN-FAILURES",
                                      "known_failures": ["tests/test_a.py::test_other"], "new_failures": []}])
    (row,) = pm.night_closes(view(), NIGHT, night_of(NIGHT))
    assert not row["close"] and row["why"] == "tests/test_a.py KNOWN-FAILURES"


def test_an_unfinished_night_looks_back_to_the_last_finished_one(tree, nights, gh):
    commit_file(tree, "tests/test_a.py", "x = 1\n", "fix a", when="2020-01-03T00:00:00")
    main = sha_of(tree)
    fix(tree, "N11", "deployed", ["tests/test_a.py"], commits=f"[{main[:9]}]",
        stages='{"deployed": "2026-10-27T10:00:00"}')
    write_night("2026-10-28", main, [{"file": "tests/test_a.py", "verdict": "PASS"}])
    write_night(NIGHT, main, [], status="running")
    (row,) = pm.night_closes(view(), NIGHT, night_of(NIGHT))
    assert row["close"] and row["proof"] == f"night 2026-10-28 {main[:9]}: PASS tests/test_a.py"


def test_the_newest_finished_night_decides_and_nights_before_the_stage_do_not_count(tree, nights, gh):
    commit_file(tree, "tests/test_a.py", "x = 1\n", "fix a", when="2020-01-03T00:00:00")
    main = sha_of(tree)
    fix(tree, "N12", "deployed", ["tests/test_a.py"], commits=f"[{main[:9]}]",
        stages='{"deployed": "2026-10-28T10:00:00"}')
    write_night("2026-10-27", main, [{"file": "tests/test_a.py", "verdict": "PASS"}])  # before its stage
    write_night("2026-10-28", main, [{"file": "tests/test_a.py", "verdict": "PASS"}])
    write_night(NIGHT, main, [{"file": "tests/test_a.py", "verdict": "NEW-FAILURES"}])
    (row,) = pm.night_closes(view(), NIGHT, night_of(NIGHT))
    assert not row["close"] and row["why"] == "tests/test_a.py NEW-FAILURES"
    write_night(NIGHT, main, [], status="running")
    write_night("2026-10-28", main, [{"file": "tests/test_a.py", "verdict": "EMPTY"}])
    (row,) = pm.night_closes(view(), NIGHT, night_of(NIGHT))
    assert not row["close"]  # 10-28 decides (EMPTY); 10-27 is before the stage


# --- B1: stalled landings go to a session --------------------------------------------------------------------------


@pytest.mark.parametrize("bucket,status,ask,want", [
    ("stale", "on-branch", "", "salvage"),
    ("stale", "running", "", "salvage"),
    ("conflicting", "on-branch", "", "rebase"),
    ("conflicting", "running", "", "rebase"),
    ("conflicting", "on-branch", "reconnect Google", "needs owner"),
    ("uncommitted", "on-branch", "", "needs owner"),
    ("stale", "", "", "needs owner"),        # a parked tree no prompt owns
    ("conflicting", "", "", "needs owner"),
])
def test_suggest_sends_resume_and_rebase_to_a_session(bucket, status, ask, want):
    assert ps.suggest(bucket, status, ask) == want


def test_outcomes_are_worst_first_with_rebase_between_owner_and_salvage():
    assert ps.OUTCOMES[:3] == ("needs owner", "rebase", "salvage")


def test_a_conflicting_on_branch_prompt_is_rebase_with_its_run_line(tree, capsys, tmp_path):
    from test_command_center_cc18 import add

    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    sha = commit_file(wt, "same.py", "branch\n", "b", when=OLD)
    commit_file(tree, "same.py", "main\n", "m", when=OLD)
    rel = add(tree, "Zeta", "R", "on-branch", updated=OLD, commits=f"[{sha[:9]}]")
    r = row_of(salvage_json(capsys), "zeta/R")
    assert (r["bucket"], r["outcome"]) == ("conflicting", "rebase")
    assert f"run {tree / rel}" in r["next"] and "merge main" in r["next"] and "owner" not in r["next"]


# --- B2: the land sweep -------------------------------------------------------------------------------------------

LS = f"{ROOT}/Ops/Pending/Ops-LS20261030-Land-Sweep.md"


def stalled(tree, tmp_path, ident="R"):
    from test_command_center_cc18 import add

    wt = worktree(tree, tmp_path / "wts" / f"zeta-{ident.lower()}-a", f"zeta-{ident.lower()}-a")
    sha = commit_file(wt, f"{ident}.py", "a\n", "a", when=OLD)
    return add(tree, "Zeta", ident, "on-branch", updated=OLD, commits=f"[{sha[:9]}]")


def test_land_sweep_lists_stalled_landings_with_full_run_lines_and_files_an_issue(tree, gh, capsys, tmp_path):
    rel = stalled(tree, tmp_path)
    assert run("land-sweep", "--date", "2026-10-30") == 0
    text = (tree / LS).read_text()
    m = meta_of(tree, LS)
    assert (m["id"], m["kind"], m["status"], str(m["issue"])) == ("LS20261030", "land-sweep", "pending", "977")
    body = text.split("## The landings", 1)[1].split("\n## Do\n", 1)[0]
    assert "zeta/R" in body and f"run {tree / rel}" in body and "salvage" in body
    assert "land sweep" in git(tree, "log", "-1", "--format=%s")


def test_land_sweep_orders_salvage_then_rebase_then_owner(tree, gh, capsys, tmp_path):
    from test_command_center_cc18 import add

    stalled(tree, tmp_path, "S")  # stale, clean: salvage
    wt = worktree(tree, tmp_path / "wts" / "zeta-t-a", "zeta-t-a")
    sha = commit_file(wt, "same.py", "branch\n", "b", when=OLD)
    commit_file(tree, "same.py", "main\n", "m", when=OLD)
    add(tree, "Zeta", "T", "on-branch", updated=OLD, commits=f"[{sha[:9]}]")  # conflicting: rebase
    wt = worktree(tree, tmp_path / "wts" / "zeta-u-a", "zeta-u-a")
    sha = commit_file(wt, "u.py", "u\n", "u", when=OLD)
    add(tree, "Zeta", "U", "on-branch", updated=OLD, commits=f"[{sha[:9]}]", needs_owner='"reconnect Google"')
    assert run("land-sweep", "--date", "2026-10-30", "--no-commit") == 0
    body = (tree / LS).read_text().split("## The landings", 1)[1]
    assert body.index("zeta/S") < body.index("zeta/T") < body.index("zeta/U")
    assert "reconnect Google" in body


def test_land_sweep_keeps_a_claimed_one_and_supersedes_an_older_pending_one(tree, gh, capsys, tmp_path):
    stalled(tree, tmp_path)
    older = f"{ROOT}/Ops/Pending/Ops-LS20261029-Land-Sweep.md"
    commit_file(tree, older, '---\nmodule: ops\nid: LS20261029\nkind: land-sweep\nsweep_date: "2026-10-29"\n'
                'status: pending\nissue: "970"\n---\n# old\n', "old", when="2020-01-02T00:00:00")
    assert run("land-sweep", "--date", "2026-10-30", "--no-commit") == 0
    assert meta_of(tree, older)["status"] == "superseded"
    assert ("issue", "close", "970") in [c[:3] for c in gh.calls]
    text = (tree / LS).read_text().replace("status: pending", "status: running")
    (tree / LS).write_text(text)
    assert run("land-sweep", "--date", "2026-10-30", "--no-commit") == 1
    assert "a session has it" in capsys.readouterr().err


def test_land_sweep_dry_run_writes_nothing(tree, gh, capsys, tmp_path):
    stalled(tree, tmp_path)
    capsys.readouterr()
    assert run("land-sweep", "--date", "2026-10-30", "--dry-run") == 0
    assert "## The landings" in capsys.readouterr().out
    assert not (tree / LS).exists() and gh.calls == []


def test_the_land_sweep_is_no_proof_sweep():
    assert pm.SWEEP_KIND != "land-sweep"


# --- B3: finish first ------------------------------------------------------------------------------------------------


def test_status_names_a_stalled_landing_as_run_next_before_new_work(tree, capsys, tmp_path):
    from test_command_center_cc18 import add

    rel = stalled(tree, tmp_path)
    add(tree, "Zeta", "P", "pending")
    st = cc.project_status(view(), "zeta")
    assert [r["ref"] for r in st["run_next"]] == ["zeta/R"] and st["run_next"][0]["land"]
    assert "zeta/P" in [r["ref"] for r in st["also"]]
    out = "\n".join(cc_render.status_lines(st, str(tree), "now", 200))
    assert "land it" in out.split("Run next", 1)[1].split("Can also start", 1)[0] and str(tree / rel) in out


def test_a_landing_waiting_on_the_owner_is_not_run_next(tree, capsys, tmp_path):
    from test_command_center_cc18 import add

    wt = worktree(tree, tmp_path / "wts" / "zeta-r-a", "zeta-r-a")
    sha = commit_file(wt, "r.py", "a\n", "a", when=OLD)
    add(tree, "Zeta", "R", "on-branch", updated=OLD, commits=f"[{sha[:9]}]", needs_owner='"reconnect Google"')
    add(tree, "Zeta", "P", "pending")
    st = cc.project_status(view(), "zeta")
    assert [r["ref"] for r in st["run_next"]] == ["zeta/P"]


def test_a_landing_with_uncommitted_work_is_not_run_next(tree, capsys, tmp_path):
    """Review 11-24: live, ops/HF10 (1 uncommitted edit in a dead tree, salvage says needs owner) was Run next."""
    from test_command_center_cc18 import add

    stalled(tree, tmp_path)
    (tmp_path / "wts" / "zeta-r-a" / "R.py").write_text("half-done edit\n")
    add(tree, "Zeta", "P", "pending")
    st = cc.project_status(view(), "zeta")
    assert [r["ref"] for r in st["run_next"]] == ["zeta/P"]


# --- B4: late marks ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("stage,age_h,late", [
    ("landing", 71, False), ("landing", 73, True),
    ("waits deploy", 23, False), ("waits deploy", 25, True),
    ("proving", 500, False), ("building", 500, False),
])
def test_late_marks_landing_after_3_days_and_waits_deploy_after_1(stage, age_h, late):
    assert pp.is_late(stage, age_h * 3600) is late


# --- CC122: a running prompt whose session waits on an owner ask is not stalled ------------------------------------

HOLDER = "490c7739-aaaa-bbbb-cccc-000000000001"
RESUMED = "5e5e5e5e-0000-0000-0000-000000000002"


def waiting(tree, ident="W", holder=HOLDER):
    from test_command_center_cc18 import add

    return add(tree, "Zeta", ident, "running", session_id=holder)


def conductor(ref, **entry):
    import prompt_conduct as pcd

    st = pcd.load_state()
    st["sessions"][ref] = {"ref": ref, "stage": "plan", "launched_at": 0, "stage_at": 0, "retired": [], **entry}
    pcd.save_state(st)


def test_running_prompt_with_open_plan_ask_is_not_skip(tree, capsys):
    """Live 12-06 (LS20261206): comms/27's session waited on its plan ask; the sweep said "set comms/27 pending"."""
    import prompt_asks as pa

    waiting(tree)
    ask = pa.add("zeta/W", HOLDER, "plan", file="/plans/w.md")
    r = row_of(salvage_json(capsys), "zeta/W")
    assert r["outcome"] == "needs owner"
    assert ask["id"] in r["next"] and "490c7739" in r["next"] and "pending" not in r["next"]


def test_running_prompt_with_no_ask_stays_skip(tree, capsys):
    waiting(tree)
    r = row_of(salvage_json(capsys), "zeta/W")
    assert r["outcome"] == "skip" and "set zeta/W pending" in r["next"]


def test_an_ask_from_another_session_does_not_count(tree, capsys):
    import prompt_asks as pa

    waiting(tree)
    pa.add("zeta/W", "someone0-0000-0000-0000-000000000009", "plan")
    assert row_of(salvage_json(capsys), "zeta/W")["outcome"] == "skip"


def test_an_answered_ask_with_no_conductor_entry_stays_stalled(tree, capsys):
    import prompt_asks as pa

    waiting(tree)
    ask = pa.add("zeta/W", HOLDER, "plan")
    pa.answer(ask["id"], "go", "approve")
    assert row_of(salvage_json(capsys), "zeta/W")["outcome"] == "skip"


def test_conductor_waiting_owner_under_a_resumed_sid(tree, capsys):
    import prompt_asks as pa

    waiting(tree)
    conductor("zeta/W", sid=RESUMED, retired=[HOLDER], state="waiting_owner")
    ask = pa.add("zeta/W", RESUMED, "question", text="which one?")
    r = row_of(salvage_json(capsys), "zeta/W")
    assert r["outcome"] == "needs owner" and ask["id"] in r["next"]


def test_conductor_queued_with_no_open_ask_waits(tree, capsys):
    waiting(tree)
    conductor("zeta/W", sid=HOLDER, state="queued")
    r = row_of(salvage_json(capsys), "zeta/W")
    assert r["outcome"] == "needs owner" and "conductor session 490c7739" in r["next"]


def test_a_parked_conductor_entry_stays_stalled(tree, capsys):
    import prompt_asks as pa

    waiting(tree)
    conductor("zeta/W", sid=HOLDER, state="parked")
    pa.add("zeta/W", HOLDER, "plan")  # a desk Stop answers its asks; a stray open one still leaves it parked
    assert row_of(salvage_json(capsys), "zeta/W")["outcome"] == "skip"


def test_land_sweep_and_work_name_the_ask_and_never_say_pending(tree, gh, capsys):
    import prompt_asks as pa
    from test_command_center_cc18 import out_of

    waiting(tree)
    ask = pa.add("zeta/W", HOLDER, "plan")
    body = out_of(capsys, "land-sweep", "--date", "2026-10-30", "--dry-run").split("## The landings", 1)[1]
    body = body.split("\n## Do\n", 1)[0]
    assert "**zeta/W**" in body and "**needs owner**" in body
    assert ask["id"] in body and "set zeta/W pending" not in body
    wq = cc.view_sections(view())["work_queue"]
    assert "zeta/W" not in [cc.ref_of(s["prompt"]) for s in wq["stalled"]]
    assert [(cc.ref_of(w["prompt"]), w["wait"]["ask_id"]) for w in wq["waiting"]] == [("zeta/W", ask["id"])]
    out = out_of(capsys, "work")
    assert "Waiting on the owner (1)" in out and ask["id"] in out


def test_a_waiting_prompt_is_no_stale_claim(tree):
    """/verify 12-07: tidy's STALE CLAIM line ("claim … --force" takes it over) is the same hazard as "set pending"."""
    import prompt_asks as pa
    from test_command_center_cc18 import add

    for ident in "WV":  # V is the control: same holder, no ask on it
        add(tree, "Zeta", ident, "running", session_id=HOLDER, updated=OLD)
    pa.add("zeta/W", HOLDER, "plan")
    assert [c["ref"] for c in cc.stale_claims(view(), edits=False)] == ["zeta/V"]
