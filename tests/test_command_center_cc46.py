# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC46: close the loop. Each open prompt in one stage (`Flow:`, `flow`); an honest proof rank (proved, free, unknown,
paid, owner) pinned on the 63 live rows of 11-16; Top never says `run` for an on-main or deployed prompt; the night
closes the fixes it proves; `set … done --carry` closes the proven part and opens an Owner to-do; `tidy` closes the
open issues of closed prompts; `/command-center` is `/cc` word for word."""
import json
from pathlib import Path

import pytest

import cc_render
import command_center as cc
import prompt_center as pc
import prompt_issues as pi
import prompt_morning as pm
import prompt_plan as pp
from conftest import commit_file
from test_command_center_cc18 import out_of
from test_prompt_join import NOW
from test_prompt_status_folders import ROOT, run, tree  # noqa: F401  (tree: fixture)

HOOKS = Path(__file__).resolve().parent.parent
FIXTURE = HOOKS / "tests" / "fixtures" / "cc46_live_proofs.json"
NIGHT = "2026-10-29"  # the night a morning on NOW's date (10-30) reads first is 10-30, then 10-29


def put(repo, ident, status, folder="Pending", body="", **meta):
    lines = [f"status: {status}", f"id: {ident}", f"order: {ident[1:]}"] + [f"{k}: {v}" for k, v in meta.items()]
    rel = f"{ROOT}/Alpha/{folder}/Alpha-{ident}-Item.md"
    commit_file(repo, rel, "---\n" + "\n".join(lines) + f"\n---\n# {ident}: item\n{body}", ident, when="2020-01-02T00:00:00")
    return rel


def meta_of(repo, rel):
    path = Path(repo) / rel
    if not path.exists():
        path = Path(repo) / rel.replace("/Pending/", "/Completed/")
    return pc.parse_frontmatter(path.read_text())[0]


def view():
    return cc.View(cc.load_config(), NOW.timestamp())


def sha_of(repo):
    import subprocess

    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


@pytest.fixture
def gh(monkeypatch):
    """Fake ``gh``: records each call; ``issue create`` answers issue 977; ``issue list`` answers ``issues``."""
    calls, issues = [], []

    def fake(repo, *args):
        calls.append(args)
        if args[:2] == ("issue", "create"):
            return "https://github.com/o/r/issues/977\n"
        if args[:2] == ("issue", "list"):
            return json.dumps(issues)
        return ""

    monkeypatch.setattr(pi, "gh", fake)
    fake.calls, fake.issues = calls, issues
    return fake


@pytest.fixture
def nights(tmp_path, monkeypatch):
    night, reports = tmp_path / "nightly", tmp_path / "morning"
    night.mkdir()
    monkeypatch.setenv("NIGHTLY_RESULTS_DIR", str(night))
    monkeypatch.setenv("CC_MORNING_DIR", str(reports))

    def write(main_sha, verdicts, status="finished"):
        (night / f"{NIGHT}.json").write_text(json.dumps({"date": NIGHT, "status": status, "main_sha": main_sha,
                                                         "verdict": "new-failures"}))
        (night / NIGHT).mkdir(exist_ok=True)
        (night / NIGHT / "results.json").write_text(json.dumps(
            {"results": [{"file": f, "verdict": v} for f, v in verdicts.items()]}))
    return write


# --- Do 2: the classifier ------------------------------------------------------------------------------------


def test_the_63_live_rows_of_11_16_rank_as_labelled():
    rows = json.loads(FIXTURE.read_text())["rows"]
    assert len(rows) == 63
    for r in rows:
        rank, _, owner = pp.proof_rank(r["cost"], r["proof"], {"needs_owner": r["needs_owner"]})
        assert (rank, rank == "proved" and bool(owner)) == (r["expected"], r["carry"]), r["ref"]
    ranks = {r["ref"]: r["expected"] for r in rows}
    # the analysis's examples: 0-credit probes were "paid", owner-only calls were "free"
    assert ranks["security/L26"] == ranks["security/L29"] == ranks["security/L8F"] == "free"
    assert ranks["comms/7"] == ranks["comms/8"] == "owner"
    assert ranks["security/L23"] == ranks["security/L14"] == ranks["ops/HF2"] == "proved"
    assert ranks["security/L3"] == "free"  # its recorded proof has a FAIL in it: not proved


@pytest.mark.parametrize("cost,proof,needs_owner,want", [
    ("session tokens only; 0 credits for the fixes and probes (a paid live proof goes to the owner first)",
     "after the deploy, a 0-credit live probe per fixed line; a paid line goes to the owner", "no", "free"),
    ("", "OWED, waits on owner: one real AI call where the callee says 'remove me' (~35-70 cr)", "", "owner"),
    ("session tokens only", "one AI call on a probe (~35 cr)", "no", "paid"),
    ("session tokens only; 0 credits (any paid step named here needs the owner's OK first)", "a probe; 0 credits",
     "no", "free"),
    ("", "LIVE 11-13 after deploy: 10/10 PASS, 0 credits", "6 holds: M13-3 ...?", "proved"),
    ("", "PS20261112: in-process PASS. Refill: FAIL - TypeError", "no", "free"),
    ("", "Part 1 LIVE 11-13: PASS. Part 2 proof owed after its deploy. 0 cr", "no", "free"),
    ("", "the next owner-approved build's page uses it", "no", "owner"),
    ("session tokens only", "a 0-credit probe", "no (the live proof is one chat turn: state it first)", "free"),
    ("session tokens only", "a 0-credit probe", "answered 10-29: yes", "free"),
    ("session tokens only", "a 0-credit probe", "No social keys in the vault (Meta, X)", "owner"),
    ("", "", "", "unknown"),
])
def test_proof_rank(cost, proof, needs_owner, want):
    assert pp.proof_rank(cost, proof, {"needs_owner": needs_owner})[0] == want


def test_proofs_list_proved_first_and_owner_last(tree, capsys):
    put(tree, "A7", "deployed", proof='"probe as 321; 0 credits"')
    put(tree, "A8", "deployed", proof='"one real call (~40 cr)"', needs_owner='"top up the voice account"')
    put(tree, "A9", "deployed", proof='"LIVE 10-29: 5/5 PASS, 0 credits"')
    rows = json.loads(out_of(capsys, "proofs", "--json"))["proofs"]
    order = [(r["id"], r["rank"]) for r in rows if r["id"] in ("A7", "A8", "A9")]
    assert order == [("A9", "proved"), ("A7", "free"), ("A8", "owner")]
    assert "proved first, owner last" in out_of(capsys, "proofs")


# --- Do 1: lanes ---------------------------------------------------------------------------------------------


def test_each_open_prompt_is_in_exactly_one_stage(tree):
    put(tree, "B1", "on-branch")
    put(tree, "B2", "blocked", needs_owner='"which plan?"')
    put(tree, "B3", "blocked", notes='"waits on a fix"')
    put(tree, "B4", "deployed", proof='"LIVE 10-29: PASS, 0 credits"')
    put(tree, "B5", "deployed", proof='"a 0-credit probe"')
    put(tree, "B6", "deployed", proof='"x"', needs_owner='"add the key to the vault"')
    fl = pp.flow(view())
    where = {r["id"]: st["stage"] for st in fl["stages"] for r in st["items"]}
    assert where["B1"] == "landing" and where["B2"] == "owner to-do" and where["B3"] == "building"
    assert where["B4"] == "ready to close" and where["B5"] == "proving" and where["B6"] == "owner to-do"
    assert where["A3"] == "waits deploy" and where["A1"] == "building" and where["A6"] == "building"
    assert "A2" not in where and "A5" not in where  # done, skipped: not open
    opened = [p for p in view().prompts if p.has_frontmatter and not p.legacy and p.status not in pc.CLOSED]
    assert fl["total"] == len(where) == len(opened)
    assert [st["stage"] for st in fl["stages"]] == list(pp.FLOW) and all(st["next"] for st in fl["stages"])


def test_the_landing_header_has_a_flow_line_and_flow_lists_each_stage(tree, capsys):
    lines = out_of(capsys).splitlines()
    assert lines[3].startswith("Flow: building ") and "ready to close" in lines[3] or lines[3].startswith("Flow: build ")
    out = out_of(capsys, "flow")
    for stage in pp.FLOW:
        assert any(ln.startswith(f"{stage} ") and " · next: " in ln for ln in out.splitlines()), stage


def test_the_flow_line_fits_100_columns_with_short_words():
    s = {"flow": {"stages": [{"stage": st, "count": 1234, "oldest_s": 86400 * 40} for st in pp.FLOW]}}
    assert cc_render.flow_line(s, 0, 300).startswith("Flow: building 1234 (40d) · landing")
    assert cc_render.flow_line(s, 0, 105).startswith("Flow: build 1234/40d · land 1234/40d")
    line = cc_render.flow_line(s, 0, 100)  # the ages go last
    assert cc_render.cols(line) <= 100 and line.startswith("Flow: build 1234 · land 1234 · deploy 1234")


# --- Do 3: Top -------------------------------------------------------------------------------------------------


def test_top_words_on_main_and_deployed_by_what_they_wait_on(tree):
    got = pp.top_prompts(view(), [], lambda p: "", waits={"alpha/a3": ["web", "celery"]})
    why = {r["id"] or r["name"]: r["why"] for r in got["top"]}
    assert why["A3"] == "waits deploy: web, celery"
    assert why["C1"].startswith("live, proof owed (")
    got = pp.top_prompts(view(), [], lambda p: "", waits={})
    assert {r["id"]: r["why"] for r in got["top"]}["A3"] == "on main, no unit to restart"


def test_the_landing_top_has_no_run_line_under_an_on_main_or_deployed_row(tree):
    s = cc.view_sections(view())
    out = cc_render.landing(s, NOW.timestamp(), 100, morning=False, on=False)
    tops = [i for i, ln in enumerate(out) if ln.startswith("  #")]
    assert tops
    for i in tops:
        nxt = out[i + 1] if i + 1 < len(out) else ""
        if any(f" {st} · " in out[i] for st in ("on-main", "deployed")):
            assert not nxt.startswith(cc_render.RUN_PREFIX), out[i]
        else:
            assert nxt.startswith(cc_render.RUN_PREFIX), out[i]


def test_a_fix_on_main_is_no_fix_lane_task(tree):
    put(tree, "F1", "on-main", fix_for='"nightly 2026-10-28 tests/test_x.py"', kind="night-fix")
    put(tree, "F2", "pending", fix_for='"nightly 2026-10-28 tests/test_y.py"', kind="night-fix")
    rows = {r["id"]: r for r in pp.top_prompts(view(), [], lambda p: "")["top"]}
    assert rows["F2"]["lane"] == 0 and rows["F1"]["lane"] == 2 and not rows["F1"]["why"].startswith("fix:")
    summary = pm.session_summary(view(), pp.top_prompts(view(), [], lambda p: "")["top"], "2026-10-30")
    assert "Alpha-F2-Item.md" in summary and "Alpha-F1-Item.md" not in summary and "Alpha-A3-Third" not in summary


# --- Do 4: the night closes the fixes it proves ----------------------------------------------------------------


def fix(repo, ident, status, files, **extra):
    proof = f'"{" and ".join(files)} pass on main and the next finished night does not list it"'
    return put(repo, ident, status, kind="night-fix", fix_for=f'"nightly 2026-10-27 {files[0]}"', proof=proof, **extra)


def test_a_deployed_fix_closes_when_each_named_file_passes_on_a_main_with_its_commit(tree, nights, gh, capsys):
    commit_file(tree, "tests/test_a.py", "x = 1\n", "fix a", when="2020-01-03T00:00:00")
    sha = sha_of(tree)
    rel = fix(tree, "N1", "deployed", ["tests/test_a.py", "tests/test_b.py"], commits=f"[{sha[:9]}]", issue='"55"')
    main = sha_of(tree)
    nights(main, {"tests/test_a.py": "PASS", "tests/test_b.py": "PASS"})
    out = out_of(capsys, "morning", "--date", "2026-10-30", "--dry-run")
    assert "WOULD CLOSE `alpha/N1` (deployed)" in out and meta_of(tree, rel)["status"] == "deployed"
    out = out_of(capsys, "morning", "--date", "2026-10-30", "--write")
    m = meta_of(tree, rel)
    assert m["status"] == "done" and m["proof"] == f"night {NIGHT} {main[:9]}: PASS tests/test_a.py tests/test_b.py"
    assert ("issue", "close", "55") in [c[:3] for c in gh.calls]
    report = (Path(__import__("os").environ["CC_MORNING_DIR"]) / "2026-10-30.md").read_text()
    assert "- closed `alpha/N1` (deployed)" in report


@pytest.mark.parametrize("verdicts,why", [
    ({"tests/test_a.py": "KNOWN-FAILURES"}, "tests/test_a.py KNOWN-FAILURES"),
    ({"tests/test_a.py": "EMPTY"}, "tests/test_a.py EMPTY"),
    ({"tests/test_other.py": "PASS"}, "tests/test_a.py not run"),
])
def test_a_fail_an_empty_or_a_missing_file_keeps_it_open(tree, nights, gh, capsys, verdicts, why):
    commit_file(tree, "tests/test_a.py", "x = 1\n", "fix a", when="2020-01-03T00:00:00")
    rel = fix(tree, "N2", "deployed", ["tests/test_a.py"], commits=f"[{sha_of(tree)[:9]}]")
    nights(sha_of(tree), verdicts)
    assert run("morning", "--date", "2026-10-30", "--write") == 0
    assert meta_of(tree, rel)["status"] == "deployed"
    rows = pm.night_closes(view(), NIGHT, json.loads((Path(__import__("os").environ["NIGHTLY_RESULTS_DIR"])
                                                      / f"{NIGHT}.json").read_text()))
    assert [(r["ref"], r["close"], r["why"]) for r in rows] == [("alpha/N2", False, why)]


def test_a_commit_not_in_the_nights_main_or_an_unfinished_night_keeps_it_open(tree, nights, gh):
    before = sha_of(tree)
    commit_file(tree, "tests/test_a.py", "x = 1\n", "fix a", when="2020-01-03T00:00:00")
    fix(tree, "N3", "deployed", ["tests/test_a.py"], commits=f"[{sha_of(tree)[:9]}]")
    nights(before, {"tests/test_a.py": "PASS"})
    night = json.loads((Path(__import__("os").environ["NIGHTLY_RESULTS_DIR"]) / f"{NIGHT}.json").read_text())
    (row,) = pm.night_closes(view(), NIGHT, night)
    assert not row["close"] and "is not in the night's main" in row["why"]
    (row,) = pm.night_closes(view(), NIGHT, {**night, "status": "running"})
    assert not row["close"] and row["why"] == f"no finished night {NIGHT}"


def test_a_test_only_fix_closes_from_on_main_and_a_code_fix_waits_for_its_deploy(tree, nights, gh):
    commit_file(tree, "tests/test_a.py", "x = 1\n", "test only", when="2020-01-03T00:00:00")
    tests_sha = sha_of(tree)
    commit_file(tree, "app/code.py", "y = 2\n", "code", when="2020-01-04T00:00:00")
    code_sha = sha_of(tree)
    only = fix(tree, "N4", "on-main", ["tests/test_a.py"], commits=f"[{tests_sha[:9]}]")
    mixed = fix(tree, "N5", "on-main", ["tests/test_a.py"], commits=f"[{tests_sha[:9]}, {code_sha[:9]}]")
    nights(sha_of(tree), {"tests/test_a.py": "PASS"})
    assert run("morning", "--date", "2026-10-30", "--write") == 0
    m = meta_of(tree, only)
    assert m["status"] == "done" and m["deployed"] == "none: test-only change"
    assert meta_of(tree, mixed)["status"] == "on-main"


def test_proof_files_reads_every_named_file_or_the_fix_for_file():
    p = pc.Prompt.__new__(pc.Prompt)
    p.meta = {"proof": "tests/test_x.py, tests/sub/test_y.py::node and tests/test_x.py pass", "fix_for": "n tests/z.py"}
    assert pm.proof_files(p) == ["tests/test_x.py", "tests/sub/test_y.py"]
    p.meta = {"proof": "the night does not list it", "fix_for": "nightly 2026-10-27 tests/test_z.py::t"}
    assert pm.proof_files(p) == ["tests/test_z.py"]


# --- Do 5: close + carry -----------------------------------------------------------------------------------------


def test_carry_closes_the_proven_part_and_opens_an_owner_todo(tree, gh, capsys):
    rel = put(tree, "C9", "deployed", proof='"probe"', issue='"40"')
    out = out_of(capsys, "set", "alpha/C9", "done", "--carry", "add BRAVE_API_KEY to the vault",
                 "--proof", "PS20261112: 9/10 lines PASS")
    todo = f"{ROOT}/Ops/Pending/Ops-OT-alpha-C9.md"
    m = pc.parse_frontmatter((tree / todo).read_text())[0]
    assert m["status"] == "blocked" and m["kind"] == "owner-todo" and m["parent"] == "alpha/C9"
    assert m["needs_owner"] == "add BRAVE_API_KEY to the vault" and str(m["issue"]) == "977" and m["module"] == "ops"
    create = next(c for c in gh.calls if c[:2] == ("issue", "create"))
    assert "OT-alpha-C9" in create[3] and "(#40)" in create[5] and f"Prompt: {todo}" in create[5]
    close = next(c for c in gh.calls if c[:3] == ("issue", "close", "40"))
    assert "#977" in close[4] and todo in close[4]
    parent = meta_of(tree, rel)
    assert parent["status"] == "done" and parent["proof"] == "PS20261112: 9/10 lines PASS"
    assert "owner to-do: " in out
    tracked = __import__("subprocess").run(["git", "-C", str(tree), "ls-files", todo], capture_output=True, text=True)
    assert tracked.stdout.strip() == todo  # committed with the parent
    # Needs you groups it apart from decisions
    items = cc.needs_you_rows(view())
    assert [it["ref"] for it in items if it["kind"] == "owner-todo"] == ["ops/OT-alpha-C9"]
    block, _, _ = cc_render.needs_you_block(cc.view_sections(view()), 100, False)
    assert any(ln.strip().startswith("Owner to-do (1) →") for ln in block)
    # flow: the owner to-do stage, with its parent
    fl = pp.flow(view())
    todo_stage = next(st for st in fl["stages"] if st["stage"] == "owner to-do")
    assert [(r["id"], r["parent"]) for r in todo_stage["items"]] == [("OT-alpha-C9", "alpha/C9")]


def test_carry_is_refused_unless_done_with_a_proof_and_reuses_an_existing_todo(tree, gh, capsys):
    put(tree, "C8", "deployed", proof='"probe"')
    out_of(capsys, "set", "alpha/C8", "deployed", "--carry", "x", "--proof", "y", code=2)
    out_of(capsys, "set", "alpha/C8", "done", "--carry", "x", code=2)  # no --proof
    out_of(capsys, "set", "alpha/C8", "done", "--carry", "", "--proof", "y", code=2)
    assert not gh.calls
    todo = tree / ROOT / "Ops" / "Pending" / "Ops-OT-alpha-C8.md"
    todo.parent.mkdir(parents=True, exist_ok=True)
    todo.write_text("---\nmodule: ops\nid: OT-alpha-C8\nstatus: blocked\nkind: owner-todo\nissue: \"12\"\n---\n# x\n")
    out = out_of(capsys, "set", "alpha/C8", "done", "--carry", "x", "--proof", "y")
    assert "owner to-do exists" in out and not [c for c in gh.calls if c[:2] == ("issue", "create")]


def test_carry_candidates_lists_proven_prompts_with_an_owner_item(tree, capsys):
    put(tree, "D1", "deployed", proof='"LIVE 10-29: 4/4 PASS, 0 credits"', needs_owner='"add the key"')
    put(tree, "D2", "deployed", proof='"LIVE 10-29: 4/4 PASS, 0 credits"')
    out = out_of(capsys, "proofs", "--carry-candidates")
    assert "alpha D1" in out and "alpha D2" not in out and "set alpha/D1 done --carry" in out


# --- Do 6: issue tidy -------------------------------------------------------------------------------------------


def test_tidy_closes_the_open_issue_of_each_closed_prompt(tree, gh, capsys):
    put(tree, "E1", "done", folder="Completed", issue='"71"')
    put(tree, "E2", "pending", issue='"72"')
    gh.issues += [{"number": 71, "title": "[Alpha] E1: x", "state": "OPEN", "body": ""},
                  {"number": 72, "title": "[Alpha] E2: x", "state": "OPEN", "body": ""}]
    out = out_of(capsys, "tidy", "--dry-run")
    assert "WOULD CLOSE #71: alpha/E1 is done" in out and "#72" not in out
    assert not [c for c in gh.calls if c[:2] == ("issue", "close")]
    out_of(capsys, "tidy")
    closes = [c for c in gh.calls if c[:2] == ("issue", "close")]
    assert [c[2] for c in closes] == ["71"] and "alpha/E1 is done" in closes[0][4]


# --- Do 7: aliases ----------------------------------------------------------------------------------------------


def test_command_center_is_cc_word_for_word():
    def body(name):
        return (HOOKS / ".claude" / "commands" / name).read_text().split("\n---\n", 1)[1]

    head = (HOOKS / ".claude" / "commands" / "command-center.md").read_text().split("\n---\n", 1)[0]
    assert body("command-center.md") == body("cc.md") and "description: Same as /cc." in head
    assert "## Every command on one screen (CC46)" in (HOOKS / "docs" / "command-center.md").read_text()[:4000]


def test_every_listed_commit_must_be_in_the_nights_main_and_a_plain_string_list_reads(tree, nights, gh):
    import subprocess

    commit_file(tree, "tests/test_a.py", "x = 1\n", "fix a", when="2020-01-03T00:00:00")
    in_main = sha_of(tree)
    subprocess.run(["git", "-C", str(tree), "checkout", "-q", "-b", "side"], check=True)
    commit_file(tree, "tests/test_a.py", "x = 2\n", "side fix", when="2020-01-03T01:00:00")
    side = sha_of(tree)
    subprocess.run(["git", "-C", str(tree), "checkout", "-q", "main"], check=True)
    fix(tree, "N6", "deployed", ["tests/test_a.py"], commits=f'"{side[:9]} {in_main[:9]}"')  # a string, not a list
    nights(sha_of(tree), {"tests/test_a.py": "PASS"})
    night = json.loads((Path(__import__("os").environ["NIGHTLY_RESULTS_DIR"]) / f"{NIGHT}.json").read_text())
    (row,) = pm.night_closes(view(), NIGHT, night)
    assert not row["close"] and f"its commit {side[:9]} is not in the night's main" in row["why"]
