"""CC48: cross-module ``depends_on`` (``crm/CRM6``), the ``project_order`` rule, prompt order and ``status``."""
import json

import pytest

import cc_render
import command_center as cc
import prompt_center as pc
import prompt_plan as pp
from conftest import commit_file, git, write_config
from test_prompt_join import NOW, session, write_sessions

ROOT = "docs/Prompts"
RULE = {"first": "crm", "then": "engine", "only": ["EC2", "EC3", "EC4"], "until": ["CRM12", "CRM13", "CRM16"]}


def fm(status, order, **meta):
    lines = [f"status: {status}", f"order: \"{order}\""] + [f"{k}: {v}" for k, v in meta.items()]
    return "---\n" + "\n".join(lines) + "\n---\n"


def build(tmp_path, monkeypatch, files, rules=None):
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    for rel, text in files.items():  # the id as live prompts carry it (a 3-letter id is not read from the name)
        ident = rel.rsplit("/", 1)[-1].split("-")[1]
        text = text if "\nid: " in text else text.replace("---\n", f"---\nid: {ident}\n", 1)
        commit_file(r, f"{ROOT}/{rel}", text, f"add {rel}", when="2020-01-01T00:00:00")
    tracker = tmp_path / "tracker"
    write_sessions(tracker, [session("live0000-1111")])
    spec = {"repo": str(r), "root": ROOT, "status_folders": True}
    if rules is not None:
        spec["project_order"] = rules
    write_config(tmp_path, {"prompts": spec})
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tracker))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "config.json"))
    return r


def view():
    return cc.View(cc.load_config(), NOW.timestamp())


def run(*args):
    return cc.main(["--now", NOW.isoformat(timespec="seconds"), *args])


def out_of(capsys, *args, code=0):
    capsys.readouterr()
    assert run(*args) == code
    return capsys.readouterr().out


def by_id(rows):
    return {r["id"]: r for r in rows}


def crm_files(crm6="done", funnels_deps="[crm/CRM6]"):
    return {
        f"CRM/{'Completed' if crm6 == 'done' else 'Pending'}/CRM-CRM6-Funnels-Into-CRM.md": fm(crm6, 6) + "# CRM6\n",
        "Funnels/Pending/Funnels-C1-Automations.md": fm("pending", 110, depends_on=funnels_deps) + "# C1\n",
    }


# --- Do 2: cross-module depends_on --------------------------------------------------------------------------


def test_dep_key_reads_module_slash_id_and_keeps_a_bare_id_in_its_module():
    assert pc.dep_key("funnels", "crm/CRM6") == ("crm", "crm6")
    assert pc.dep_key("funnels", "B19") == ("funnels", "b19")
    assert pc.dep_key("funnels", " CRM/crm6 ") == ("crm", "crm6")


def test_cross_module_dep_clears_once_the_other_module_prompt_is_done(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, crm_files("done"))
    v = view()
    got = pp.next_prompts(v, None, True)
    assert "C1" in by_id(got["start"]), got["held"]
    funnels = next(m for m in v.modules if m["module"] == "funnels")
    assert funnels["next"] is not None and funnels["next"].id == "C1"  # prompt_center.progress resolves it too
    top = {r["id"]: r for r in cc._top_rows(v)["top"]}
    assert top["C1"]["why"] == "can start now"


def test_cross_module_dep_holds_while_the_other_prompt_is_open(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, crm_files("pending"))
    v = view()
    held = by_id(pp.next_prompts(v, None, True)["held"])
    assert held["C1"]["why"] == "waits on crm/CRM6 (not done)"
    funnels = next(m for m in v.modules if m["module"] == "funnels")
    assert funnels["next"] is None
    top = {r["id"]: r for r in cc._top_rows(v)["top"]}
    assert "waits on crm/CRM6 (not done)" in top["C1"]["why"]


def test_a_bare_id_stays_in_its_own_module(tmp_path, monkeypatch):
    """``depends_on: [CRM6]`` in a Funnels prompt names funnels/CRM6, which does not exist: never a silent pass."""
    build(tmp_path, monkeypatch, crm_files("done", funnels_deps="[CRM6]"))
    held = by_id(pp.next_prompts(view(), None, True)["held"])
    assert held["C1"]["why"] == "waits on CRM6 (no such prompt)"


def test_an_unknown_cross_module_ref_says_no_such_prompt(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, crm_files("done", funnels_deps="[crm/CRM99, crm/CRM6]"))
    v = view()
    held = by_id(pp.next_prompts(v, None, True)["held"])
    assert held["C1"]["why"] == "waits on crm/CRM99 (no such prompt)"
    assert next(m for m in v.modules if m["module"] == "funnels")["next"] is None


def test_after_key_and_body_hint_accept_module_slash_id(tmp_path, monkeypatch):
    files = crm_files("pending")
    files["Funnels/Pending/Funnels-C2-Journey.md"] = fm("pending", 111) + "# C2\nRun after crm/CRM6.\n"
    files["Funnels/Pending/Funnels-C3-Results.md"] = fm("pending", 112, after="[crm/CRM6]") + "# C3\n"
    build(tmp_path, monkeypatch, files)
    held = by_id(pp.next_prompts(view(), None, True)["held"])
    assert held["C2"]["why"] == "waits on crm/CRM6 (not done)"
    assert held["C3"]["why"] == "waits on crm/CRM6 (not done)"


# --- Do 3: project order ----------------------------------------------------------------------------------------


def order_files(crm12="on-main", crm16_deps="[]"):
    return {
        "CRM/Pending/CRM-CRM12-Erased.md": fm(crm12, 12) + "# CRM12\n",
        "CRM/Completed/CRM-CRM13-Board.md": fm("done", 13) + "# CRM13\n",
        "CRM/Pending/CRM-CRM16-One-Way-In.md": fm("pending", 16, depends_on=crm16_deps) + "# CRM16\n",
        "CRM/Pending/CRM-CRM24-Later.md": fm("pending", 24) + "# CRM24\n",
        "Engine/Pending/Engine-EC2-Leads.md": fm("pending", 124) + "# EC2\n",
        "Engine/Pending/Engine-EC3-Agents.md": fm("pending", 125) + "# EC3\n",
        "Engine/Pending/Engine-EC4-Knowledge.md": fm("pending", 126) + "# EC4\n",
        "Engine/Pending/Engine-F40-Pages.md": fm("pending", 40) + "# F40\n",
    }


def test_project_order_holds_the_named_prompts_and_leaves_the_rest_running(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, order_files(), rules=[RULE])
    got = pp.next_prompts(view(), None, True)
    held, start = by_id(got["held"]), by_id(got["start"])
    for ident in ("EC2", "EC3", "EC4"):
        assert held[ident]["why"] == "held: crm first (2 of 3 open)", held[ident]
    assert "F40" in start  # not named in `only`: runs in parallel
    assert "CRM16" in start and "CRM24" in start  # the first project itself is never held


def test_project_order_releases_once_until_is_finished(tmp_path, monkeypatch):
    files = order_files(crm12="deployed")
    files["CRM/Completed/CRM-CRM16-One-Way-In.md"] = files.pop("CRM/Pending/CRM-CRM16-One-Way-In.md").replace(
        "status: pending", "status: done")
    build(tmp_path, monkeypatch, files, rules=[RULE])
    start = by_id(pp.next_prompts(view(), None, True)["start"])
    assert {"EC2", "EC3", "EC4", "F40"} <= set(start)


def test_project_order_never_holds_what_an_until_prompt_waits_on(tmp_path, monkeypatch):
    """The deadlock guard (owner 11-22): CRM16 waits on engine/EC2 and engine/EC3, so those two run; EC4 is held."""
    build(tmp_path, monkeypatch, order_files(crm16_deps="[engine/EC2, engine/EC3]"), rules=[RULE])
    v = view()
    got = pp.next_prompts(v, None, True)
    held, start = by_id(got["held"]), by_id(got["start"])
    assert "EC2" in start and "EC4" in held
    assert held["EC4"]["why"] == "held: crm first (2 of 3 open)"
    assert "held: crm first" not in held.get("EC3", {}).get("why", "")  # EC3 may overlap nothing: start or held, never by the rule
    holds = pp.holds_of(v)
    assert holds["exempt"][next(p.rel for p in v.prompts if p.id == "EC2")] == "not held: crm needs it (CRM16)"
    assert holds["rules"][0]["held"] == ["EC4"] and sorted(holds["rules"][0]["exempt"]) == ["EC2", "EC3"]


def test_project_order_without_only_or_until_covers_whole_modules(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, order_files(), rules=[{"first": "crm", "then": "engine"}])
    held = by_id(pp.next_prompts(view(), None, True)["held"])
    assert held["F40"]["why"] == "held: crm first (3 of 4 open)"  # CRM12 on-main, CRM16, CRM24 open; CRM13 done


def test_project_order_names_an_until_id_that_is_no_prompt(tmp_path, monkeypatch):
    rule = {**RULE, "until": ["CRM12", "CRM99"]}
    build(tmp_path, monkeypatch, order_files(), rules=[rule])
    held = by_id(pp.next_prompts(view(), None, True)["held"])
    assert held["EC2"]["why"] == "held: crm first (2 of 2 open) (no such prompt: CRM99)"


def test_top_words_a_project_hold_as_a_wait(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, order_files(), rules=[RULE])
    top = {r["id"]: r for r in cc._top_rows(view())["top"]}
    assert top["EC2"]["tier"] == 4 and "held: crm first" in top["EC2"]["why"]
    assert top["F40"]["why"] == "can start now"


def test_module_next_skips_a_held_prompt(tmp_path, monkeypatch):
    files = order_files()
    files.pop("Engine/Pending/Engine-F40-Pages.md")
    build(tmp_path, monkeypatch, files, rules=[RULE])
    engine = next(m for m in view().modules if m["module"] == "engine")
    assert engine["next"] is None  # EC2-EC4 held, nothing else pending


# --- Do 4/5: prompt order and status --------------------------------------------------------------------------


def test_collapse_why_keeps_the_first_two_overlaps():
    why = ("waits on A1 (not done); overlaps x 06 (on-branch): a.py; overlaps x 07 (on-branch): b.py; "
           "shares units with x 08 (on-branch): web; overlaps x 09 (on-branch): c.py")
    assert cc.collapse_why(why) == ("waits on A1 (not done); overlaps x 06 (on-branch): a.py; "
                                    "overlaps x 07 (on-branch): b.py; +2 more overlaps")
    assert cc.collapse_why("overlaps a; overlaps b; overlaps c") == "overlaps a; overlaps b; +1 more overlap"
    assert cc.collapse_why("waits on A1 (not done)") == "waits on A1 (not done)"


def test_status_one_module_shape(tmp_path, monkeypatch, capsys):
    files = order_files()
    files["Engine/Pending/Engine-F41-Partials.md"] = fm("pending", 41) + "# F41\n"
    files["Engine/Pending/Engine-AF22-Keys.md"] = fm("blocked", 22, notes='"waits on platform keys"') + "# AF22\n"
    repo = build(tmp_path, monkeypatch, files, rules=[RULE])
    out = out_of(capsys, "status", "engine")
    lines = out.splitlines()
    heads = [x.split(" (")[0] for x in lines if x and not x.startswith(" ")]
    assert heads[0].startswith("engine · ")
    assert heads[1:] == ["Running now", "Run next", "Can also start now", "Held back",
                         "Waiting on land / deploy / proof / owner"]
    assert "held: crm first (2 of 3 open): holds EC2, EC3, EC4" in out
    # Run next is the lowest order that can start, with its full run line; the next one is under Can also start now
    i = lines.index("Run next")
    assert lines[i + 1].split()[0] == "engine/F40"
    assert lines[i + 2] == cc_render.RUN_PREFIX + str(repo / ROOT / "Engine/Pending/Engine-F40-Pages.md")
    assert "engine/F41" in out.split("Can also start now")[1].split("Held back")[0]
    held = out.split("Held back")[1]
    assert "engine/EC2" in held and "held: crm first" in held
    assert "engine/AF22           blocked: waits on platform keys" in held


def test_status_json_keys(tmp_path, monkeypatch, capsys):
    build(tmp_path, monkeypatch, order_files(), rules=[RULE])
    d = json.loads(out_of(capsys, "status", "--module", "engine", "--json"))
    assert {"module", "finished", "total", "stages", "rules", "running", "run_next", "also", "held", "waiting"} <= set(d)
    assert d["run_next"][0]["ref"] == "engine/F40"
    assert d["rules"][0]["held"] == ["EC2", "EC3", "EC4"]


def test_status_without_module_lists_projects_in_project_order(tmp_path, monkeypatch, capsys):
    files = {**order_files(), "Alpha/Pending/Alpha-A1-First.md": fm("pending", 1) + "# A1\n"}
    build(tmp_path, monkeypatch, files, rules=[RULE])
    out = out_of(capsys, "status")
    names = [x.split()[0] for x in out.splitlines()[1:] if x.startswith("  ") and not x.startswith("     ")]
    assert names == ["crm", "engine", "alpha"]
    assert "holds engine (3 held)" in out and "held: crm first (2 of 3 open)" in out


def test_status_unknown_module_exits_2(tmp_path, monkeypatch, capsys):
    build(tmp_path, monkeypatch, order_files(), rules=[RULE])
    assert run("status", "nosuch") == 2


# --- Do 6: plain /cc --------------------------------------------------------------------------------------------


def test_landing_leads_with_the_project_order_projects(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, order_files(), rules=[RULE])
    v = view()
    lines = cc_render.landing(cc.view_sections(v), v.now, w=120, morning=False, on=False)
    i = next(n for n, x in enumerate(lines) if x.startswith("Projects"))
    assert lines[i + 1].split()[0] == "crm" and lines[i + 2].split()[0] == "engine"
    assert "held: crm first" in lines[i + 2]
    assert sum(1 for x in lines if not x.startswith(cc_render.RUN_PREFIX)) <= cc_render.LANDING_LINES


def test_landing_has_no_projects_block_without_rules_or_running(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, order_files())
    v = view()
    lines = cc_render.landing(cc.view_sections(v), v.now, w=120, morning=False, on=False)
    assert not any(x.startswith("Projects") for x in lines)


@pytest.mark.parametrize("ref", ["crm/CRM6", "CRM/crm6"])
def test_unmet_deps_is_case_blind(ref):
    assert pc.unmet_deps("funnels", [ref], {("crm", "crm6")}, {("crm", "crm6")}) == ([], [])
