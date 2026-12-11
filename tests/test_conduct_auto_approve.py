"""CC77: auto-approve plans, a toggle with guard rails (``cc conduct auto-approve on|off``).

The pure tests drive ``prompt_conduct.auto_approvable`` / ``auto_approve_pass`` with plain dicts; the CLI tests reuse
CC60's box (a fake ``claude`` that logs its argv, fakes under /dev/shm). Fixed clock."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json

import pytest

import prompt_asks as pa
import prompt_conduct as pcd
import prompt_sync as ps
from test_command_center_cc9 import NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_conduct import T, agent, argv_lines, cbox, conduct_cfg, conductor_state, entry, set_agents  # noqa: F401
from test_prompt_join import session, write_sessions

SID = "dddd4444-0000-0000-0000-000000000004"
AUTO = "answered: auto-approved (owner toggle)"


def plan_ask(aid="a1", kind="plan", file=None, text=None, **kw):
    return {"id": aid, "at": NOW, "prompt": "ops/CC9", "session_id": "s9", "kind": kind, "text": text, "file": file,
            "answer": None, "answer_kind": None, "answered_at": None, "applied_at": None, **kw}


def free(title="Nine"):
    return {"ops/CC9": {"cost": "session tokens only; 0 credits", "needs_owner": "", "title": title}}


class Rec:
    def __init__(self):
        self.calls = []

    def __call__(self, i, t, k):
        self.calls.append((i, t, k))


def a_pass(tmp_path, asks, st=None, prompts=None, dry=False, cap=20000):
    st = st if st is not None else {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    rec = Rec()
    res = pcd.auto_approve_pass(st, asks, free() if prompts is None else prompts, cap, dry, rec, NOW)
    return res, rec, st


def plan_file(tmp_path, text="# plan\n1. write the tests\n2. write the code\n", name="plan.md"):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


# --- the CLI box: a CC99 session at its plan ask --------------------------------------------------------------------

def to_plan_ask(cbox, tmp_path, plan="# plan\n1. write the tests\n", **meta):
    """Launch ops/CC99, then put it at its plan dialog so the next tick asks the plan; the open ask."""
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "pending", **meta})
    assert run("conduct") == 0
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "running", "session_id": SID, **meta})
    write_sessions(tmp_path / "tracker", [session(SID, seen=1)])
    set_agents(tmp_path, [agent("cc-ops-CC99", SID, "waiting", waitingFor="plan approval")])
    (tmp_path / "plans" / f"cc99-plan-{SID}.md").write_text(plan)
    assert run("conduct") == 0
    (ask,) = pa.open_asks()
    assert ask["kind"] == "plan"
    return ask


def resumes(tmp_path, n):
    return [x for x in argv_lines(tmp_path)[n:] if x.startswith("--bg --resume")]


def test_off_by_default_plan_waits(cbox, tmp_path, capsys):
    ask = to_plan_ask(cbox, tmp_path)
    assert "auto_approve_plans" not in conduct_cfg(tmp_path)
    n = len(argv_lines(tmp_path))
    assert run("conduct") == 0
    assert "auto-approve plans OFF" in capsys.readouterr().out
    assert pa.load()[0]["id"] == ask["id"] and pa.load()[0]["answer_kind"] is None
    assert conductor_state(tmp_path)["sessions"]["ops/CC99"]["state"] == "waiting_owner"
    assert resumes(tmp_path, n) == []


def test_on_approves_a_free_plan_and_resumes_into_build(cbox, tmp_path, capsys):
    ask = to_plan_ask(cbox, tmp_path)
    assert run("conduct", "auto-approve", "on") == 0
    n = len(argv_lines(tmp_path))
    capsys.readouterr()
    assert run("conduct") == 0
    out = capsys.readouterr().out
    assert f"auto-approved ops/CC99 plan {ask['id']}" in out
    row = pa.load()[0]
    assert (row["answer"], row["answer_kind"]) == (AUTO, "approve") and row["applied_at"]
    (line,) = resumes(tmp_path, n)
    assert "--model claude-opus-5-5 --effort medium --permission-mode dontAsk" in line
    assert line.endswith("Approved. Go ahead.")
    st = conductor_state(tmp_path)
    e = st["sessions"]["ops/CC99"]
    assert (e["stage"], e["state"], e["auto_approved"]) == ("build", "working", ask["id"])
    (kept,) = st["plans_approved"]
    assert (kept["ref"], kept["ask_id"]) == ("ops/CC99", ask["id"]) and "write the tests" in kept["text"]
    assert run("asks") == 0
    got = capsys.readouterr().out
    assert "auto-approve plans ON" in got and "auto-approved (owner toggle)" in got


def test_dry_run_names_what_it_would_approve_and_answers_nothing(cbox, tmp_path, capsys):
    ask = to_plan_ask(cbox, tmp_path)
    assert run("conduct", "auto-approve", "on") == 0
    capsys.readouterr()
    assert run("conduct", "--dry-run") == 0
    assert f"would auto-approve ops/CC99 plan {ask['id']}" in capsys.readouterr().out
    assert pa.load()[0]["answer_kind"] is None


@pytest.mark.parametrize("kind", ["question", "cost", "review"])
def test_question_cost_and_review_asks_always_wait(tmp_path, kind):
    ok, why = pcd.auto_approvable(plan_ask(kind=kind, text="go?"), "0 credits", "", "", True,
                                  entry("ops/CC9", "s9"))
    assert not ok and "always waits" in why
    res, rec, _ = a_pass(tmp_path, [plan_ask(kind=kind, text="go?", file=plan_file(tmp_path))])
    assert rec.calls == [] and res["approved"] == [] and res["waits"] == {}


@pytest.mark.parametrize("cost,needs,why", [
    ("40 credits per run", "", "costs credits"),
    ("$2 of AI", "", "costs credits"),
    ("0 credits", "yes: pick the probe user", "needs you: yes: pick the probe user"),
])
def test_paid_cost_or_needs_owner_waits(tmp_path, cost, needs, why):
    res, rec, _ = a_pass(tmp_path, [plan_ask(file=plan_file(tmp_path))],
                         prompts={"ops/CC9": {"cost": cost, "needs_owner": needs, "title": "Nine"}})
    assert rec.calls == [] and why in res["waits"]["a1"]
    assert any(line.startswith("auto-approve holds ops/CC9 plan a1") for line in res["lines"])


@pytest.mark.parametrize("word,group", [
    ("migration", "a database migration"), ("migrations", "a database migration"), ("Alembic", "a database migration"),
    ("restart", "a restart or deploy"), ("deploy", "a restart or deploy"), ("Deploy.", "a restart or deploy"),
    ("drop table", "deleting data"), ("DELETE FROM", "deleting data"), ("truncate", "deleting data"),
    ("rm -rf", "deleting data"), ("delete user", "deleting data"),
    ("magnus build", "a site build"), ("start a build", "a site build"),
])
def test_risky_plan_words_wait_and_say_why(tmp_path, word, group):
    ok, why = pcd.auto_approvable(plan_ask(), "0 credits", "", f"# plan\n2. then {word} it\n", True,
                                  entry("ops/CC9", "s9"))
    assert not ok and why == f"the plan mentions {group}"
    assert "magnus" not in why.lower()


@pytest.mark.parametrize("text", ["the redeployment guide", "a deployer field", "restartable"])
def test_risky_words_match_on_word_boundaries(text):
    assert pcd.risky_group(text) == ""
    assert pcd.auto_approvable(plan_ask(), "0 credits", "", text, True, entry("ops/CC9", "s9")) == (True, "")


def test_one_auto_approval_per_session(tmp_path):
    f = plan_file(tmp_path)
    res, rec, st = a_pass(tmp_path, [plan_ask("a1", file=f), plan_ask("a2", file=f)])
    assert [c[0] for c in rec.calls] == ["a1"] and "already had one" in res["waits"]["a2"]
    assert st["sessions"]["ops/CC9"]["auto_approved"] == "a1"
    # the entry lost (a tick died before save_state): the auto answer on an earlier ask still counts
    earlier = plan_ask("a0", file=f, answer=AUTO, answer_kind="approve")
    res, rec, _ = a_pass(tmp_path, [earlier, plan_ask("a3", file=f)])
    assert rec.calls == [] and "already had one" in res["waits"]["a3"]


def test_unreadable_or_capped_plan_waits(tmp_path):
    res, rec, _ = a_pass(tmp_path, [plan_ask("a1", file=str(tmp_path / "gone.md")), plan_ask("a2")])
    assert rec.calls == [] and res["waits"] == {"a1": "the plan file cannot be read",
                                                "a2": "the plan file cannot be read"}
    res, rec, _ = a_pass(tmp_path, [plan_ask(file=plan_file(tmp_path, "x" * 101))], cap=100)
    assert rec.calls == [] and res["waits"]["a1"] == "the plan is too long to show whole"


def test_owner_answer_in_the_same_tick_wins(cbox, tmp_path, capsys):
    ask = to_plan_ask(cbox, tmp_path)
    assert run("conduct", "auto-approve", "on") == 0
    desk = tmp_path / "desk"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"]["desk"] = {"enabled": True, "dir": str(desk)}
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    (desk / "inbox").mkdir(parents=True)
    (desk / "inbox" / "d1.json").write_text(json.dumps({"v": 1, "id": "d1", "kind": "answer", "at": NOW,
                                                         "ask_id": ask["id"], "answer_kind": "change",
                                                         "text": "split step 2"}))
    n = len(argv_lines(tmp_path))
    assert run("conduct") == 0
    row = pa.load()[0]
    assert (row["answer_kind"], row["answer"]) == ("change", "split step 2")
    (line,) = resumes(tmp_path, n)
    assert "--permission-mode plan" in line and line.endswith("split step 2")
    assert "plans_approved" not in conductor_state(tmp_path)


def test_conduct_off_approves_nothing(cbox, tmp_path, capsys):
    to_plan_ask(cbox, tmp_path)
    assert run("conduct", "auto-approve", "on") == 0
    assert run("conduct", "off") == 0
    assert run("conduct") == 0
    assert pa.load()[0]["answer_kind"] is None


def test_switch_writes_only_its_key(cbox, tmp_path, capsys):
    before = json.loads((tmp_path / "config.json").read_text())
    assert run("conduct", "auto-approve", "on") == 0
    assert "auto-approve plans ON" in capsys.readouterr().out
    after = json.loads((tmp_path / "config.json").read_text())
    assert after["prompts"]["conduct"].pop("auto_approve_plans") is True and after == before
    assert run("conduct", "auto-approve", "off") == 0
    after = json.loads((tmp_path / "config.json").read_text())
    assert after["prompts"]["conduct"].pop("auto_approve_plans") is False and after == before
    assert run("conduct", "auto-approve") == 1 and "on or off" in capsys.readouterr().err
    assert pcd.config({}).get("auto_approve_plans") is False


def test_plans_approved_row_is_redacted_and_capped_at_20(tmp_path):
    secret = "API_KEY=sk-live-abcdefghijklmnopqrstuvwxyz0123"
    res, _, st = a_pass(tmp_path, [plan_ask(file=plan_file(tmp_path, f"# plan\nuse {secret} and a@customer.com\n"))],
                        prompts=free(title="Mail a@customer.com"))
    (row,) = st["plans_approved"]
    assert set(row) == {"ref", "title", "at", "ask_id", "text"} and row["at"] == NOW
    assert "abcdefghij" not in row["text"] and "[secret]" in row["text"] and "a@customer.com" not in row["text"]
    assert "a@customer.com" not in row["title"]
    for i in range(25):
        pcd.keep_approved(st, {"ref": "ops/CC9", "ask_id": f"x{i}", "text": "t"})
    assert len(st["plans_approved"]) == 20 and st["plans_approved"][-1]["ask_id"] == "x24"
    board = {"cards": [], "plans_approved": [{"ref": "r", "text": "x" * 20000} for _ in range(20)]}
    assert len(json.dumps(ps.fit(board))) <= ps.BOARD_MAX


def test_board_shows_the_toggle_the_plans_and_why_a_plan_waits(cbox, tmp_path, capsys):
    desk = tmp_path / "desk"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"]["desk"] = {"enabled": True, "dir": str(desk)}
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    ask = to_plan_ask(cbox, tmp_path, plan="# plan\n3. apply the migration\n")
    assert run("conduct", "auto-approve", "on") == 0
    assert run("conduct") == 0
    assert "the plan mentions a database migration" in capsys.readouterr().out
    board = json.loads((desk / "board.json").read_text())["board"]
    assert board["conduct"]["auto_approve_plans"] is True and board["plans_approved"] == []
    (card,) = [x for x in board["cards"] if x.get("id") == ask["id"]]
    assert card["auto_wait"] == "the plan mentions a database migration"
    assert pa.load()[0]["answer_kind"] is None


# --- CC142: named holds, the tick's 24-hour record, the config writers and the CLI twin --------------------------------

ALL_OFF = {"migration": False, "restart_deploy": False, "paid": False}
LATE = "2026-10-31T16:00:01"  # NOW + 1 day + 1 s: past the 24-hour window
SOON = "2026-10-30T17:00:00"  # NOW + 1 h


def approvable(plan, cost="0 credits", needs="", holds=None, e=None):
    return pcd.auto_approvable(plan_ask(), cost, needs, plan, True, e or entry("ops/CC9", "s9"), holds=holds)


@pytest.mark.parametrize("plan,cost,key,why", [
    ("# plan\n2. apply the migration\n", "0 credits", "migration", "the plan mentions a database migration"),
    ("# plan\n2. then restart the web\n", "0 credits", "restart_deploy", "the plan mentions a restart or deploy"),
    ("# plan\n2. write it\n", "40 credits per run", "paid", "the prompt costs credits (credits)"),
])
def test_each_hold_off_lets_its_plan_through(plan, cost, key, why):
    assert approvable(plan, cost) == (False, why)  # today's sentence, every hold on
    assert approvable(plan, cost, holds={}) == (False, why)  # a hold not named stays on
    others = {k: False for k in ALL_OFF if k != key}
    assert approvable(plan, cost, holds={**others, key: True}) == (False, why)  # only its own switch lets it through
    assert approvable(plan, cost, holds={key: False}) == (True, "")


def test_a_risky_hold_off_reports_the_next_group():
    plan = "# plan\n1. write the migration\n2. deploy it\n3. drop table x\n"
    assert approvable(plan) == (False, "the plan mentions a database migration")
    assert approvable(plan, holds={"migration": False}) == (False, "the plan mentions a restart or deploy")
    assert approvable(plan, holds=ALL_OFF) == (False, "the plan mentions deleting data")
    assert pcd.risky_group(plan) == "a database migration"  # filed_gate's one-argument form is unchanged


@pytest.mark.parametrize("plan,needs,why", [
    ("# plan\n1. go\n", "yes: pick the probe user", "the prompt needs you: yes: pick the probe user"),
    ("# plan\n1. drop table users\n", "", "the plan mentions deleting data"),
    ("# plan\n1. truncate the cache\n", "", "the plan mentions deleting data"),
    ("# plan\n1. start a build\n", "", "the plan mentions a site build"),
])
def test_never_switchable_rails_hold_with_every_hold_off(plan, needs, why):
    assert approvable(plan, needs=needs, holds=ALL_OFF) == (False, why)


def test_every_other_rail_holds_with_every_hold_off(tmp_path):
    ok, why = pcd.auto_approvable(plan_ask(kind="question"), "0 credits", "", "", True, entry("ops/CC9", "s9"),
                                  holds=ALL_OFF)
    assert not ok and "always waits" in why
    assert pcd.auto_approvable(plan_ask(answer_kind="hold"), "0 credits", "", "", True, entry("ops/CC9", "s9"),
                               holds=ALL_OFF) == (False, "already answered")
    assert approvable("p", e=entry("ops/CC9", "s9", stage="build"), holds=ALL_OFF) == \
        (False, "the session is not at its plan")
    assert pcd.auto_approvable(plan_ask(), "0 credits", "", None, True, entry("ops/CC9", "s9"),
                               holds=ALL_OFF) == (False, "the plan file cannot be read")
    assert pcd.auto_approvable(plan_ask(), "0 credits", "", "p", False, entry("ops/CC9", "s9"),
                               holds=ALL_OFF) == (False, "the plan is too long to show whole")
    f = plan_file(tmp_path, "# plan\n1. apply the migration\n")
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    rec = Rec()
    res = pcd.auto_approve_pass(st, [plan_ask("a1", file=f), plan_ask("a2", file=f)], free(), 20000, False, rec,
                                NOW, holds=ALL_OFF)
    assert [c[0] for c in rec.calls] == ["a1"] and "already had one" in res["waits"]["a2"]


@pytest.mark.parametrize("plan,cost,needs", [
    ("# plan\n1. go\n", "0 credits", ""), ("# plan\n1. apply the migration\n", "0 credits", ""),
    ("# plan\n1. deploy\n", "0 credits", ""), ("# plan\n1. go\n", "$2 of AI", ""),
    ("# plan\n1. go\n", "0 credits", "yes: a user"), ("# plan\n1. delete from users\n", "40 credits", ""),
])
def test_all_holds_on_is_today(plan, cost, needs):
    today = pcd.auto_approvable(plan_ask(), cost, needs, plan, True, entry("ops/CC9", "s9"))  # the old call
    assert approvable(plan, cost, needs, holds=None) == today
    assert approvable(plan, cost, needs, holds={"migration": True, "restart_deploy": True, "paid": True}) == today


def test_config_merges_a_partial_holds_dict():
    assert pcd.HOLDS == ("migration", "restart_deploy", "paid")
    assert pcd.config({})["auto_approve_holds"] == {"migration": True, "restart_deploy": True, "paid": True}
    got = pcd.config({"conduct": {"auto_approve_holds": {"paid": False, "migration": 0, "bogus": False}}})
    assert got["auto_approve_holds"] == {"migration": False, "restart_deploy": True, "paid": False}
    assert pcd.config({"conduct": {"auto_approve_holds": "off"}})["auto_approve_holds"] == \
        {"migration": True, "restart_deploy": True, "paid": True}
    assert pcd.DEFAULTS["auto_approve_holds"] == {"migration": True, "restart_deploy": True, "paid": True}


def test_auto_holds_record_counts_once_then_drops_on_approval(tmp_path):
    f = plan_file(tmp_path, "# plan\n1. apply the migration\n")
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    asks = [plan_ask("a1", file=f)]
    rec = Rec()
    for at in (NOW, SOON):  # held on two ticks: counted once, at its latest tick
        pcd.auto_approve_pass(st, asks, free(), 20000, False, rec, at)
    assert st["auto_holds"] == {"a1": {"key": "migration", "at": SOON}}
    assert pcd.holds_24h(st, pcd._epoch(SOON)) == {"migration": 1, "restart_deploy": 0, "paid": 0}
    pcd.auto_approve_pass(st, asks, {"ops/CC9": {**free()["ops/CC9"], "needs_owner": "yes: x"}}, 20000, False, rec,
                          SOON)
    assert st["auto_holds"]["a1"]["key"] == "other"  # needs_owner is no named hold
    assert pcd.holds_24h(st, pcd._epoch(SOON)) == {"migration": 0, "restart_deploy": 0, "paid": 0}
    pcd.auto_approve_pass(st, asks, free(), 20000, False, rec, SOON, holds={"migration": False})
    assert [c[0] for c in rec.calls] == ["a1"] and st["auto_holds"] == {}


def test_auto_holds_older_than_24h_are_pruned_and_dry_writes_nothing(tmp_path):
    f = plan_file(tmp_path, "# plan\n1. restart the web\n")
    paid = {"ops/CC9": {"cost": "40 credits", "needs_owner": "", "title": "Nine"}}
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")},
          "auto_holds": {"old": {"key": "paid", "at": NOW}, "junk": "x"}}
    assert pcd.holds_24h(st, pcd._epoch(NOW) + 60) == {"migration": 0, "restart_deploy": 0, "paid": 1}
    assert pcd.holds_24h(st, pcd._epoch(LATE) + 1) == {"migration": 0, "restart_deploy": 0, "paid": 0}
    pcd.auto_approve_pass(st, [plan_ask("a1", file=f)], paid, 20000, False, Rec(), LATE)
    assert st["auto_holds"] == {"a1": {"key": "paid", "at": LATE}}
    pcd.auto_approve_pass(st, [plan_ask("a1", file=f)], free(), 20000, False, Rec(), LATE)
    assert st["auto_holds"] == {"a1": {"key": "restart_deploy", "at": LATE}}
    dry = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    res = pcd.auto_approve_pass(dry, [plan_ask("a1", file=f)], free(), 20000, True, Rec(), NOW)
    assert "auto_holds" not in dry and res["waits"] == {"a1": "the plan mentions a restart or deploy"}
    assert pcd.holds_24h({}, pcd._epoch(NOW)) == {"migration": 0, "restart_deploy": 0, "paid": 0}


def test_auto_holds_are_capped(tmp_path):
    st = {"sessions": {}, "auto_holds": {f"x{i}": {"key": "paid", "at": NOW} for i in range(pcd.AUTO_HOLDS_CAP + 30)}}
    pcd.auto_approve_pass(st, [], free(), 20000, False, Rec(), NOW)
    assert len(st["auto_holds"]) == pcd.AUTO_HOLDS_CAP


def test_hold_and_setting_writers_change_only_their_own_key(cbox, tmp_path):
    import command_center as cc

    path = tmp_path / "config.json"
    before = json.loads(path.read_text())
    cc.set_auto_approve_hold("migration", False)
    cc.set_auto_approve_hold("paid", False)
    after = json.loads(path.read_text())
    assert after["prompts"]["conduct"].pop("auto_approve_holds") == {"migration": False, "paid": False}
    assert after == before
    cc.set_conduct_setting("auto_approve_holds.restart_deploy", False)
    cc.set_conduct_setting("auto_approve_holds.paid", True)
    cc.set_conduct_setting("auto_start", False)
    cc.set_conduct_setting("auto_approve_plans", True)
    cc.set_conduct_setting("enabled", False)
    after = json.loads(path.read_text())
    k = after["prompts"]["conduct"]
    assert k.pop("auto_approve_holds") == {"migration": False, "paid": True, "restart_deploy": False}
    assert (k.pop("auto_start"), k.pop("auto_approve_plans"), k.pop("enabled")) == (False, True, False)
    before["prompts"]["conduct"].pop("enabled")
    assert after == before
    raw = path.read_bytes()
    for key in ("cap", "plan_model", "auto_approve_holds", "auto_approve_holds.bogus", "only"):
        with pytest.raises(ValueError):
            cc.set_conduct_setting(key, True)
    with pytest.raises(ValueError):
        cc.set_auto_approve_hold("deleting data", False)
    assert path.read_bytes() == raw


def test_cli_hold_twin(cbox, tmp_path, capsys):
    path = tmp_path / "config.json"
    before = json.loads(path.read_text())
    assert run("conduct", "auto-approve", "hold", "migration", "off") == 0
    out = capsys.readouterr().out
    assert "prompts.conduct.auto_approve_holds.migration = False" in out and str(path) in out
    assert run("conduct", "auto-approve", "hold", "restart-deploy", "off") == 0
    assert run("conduct", "auto-approve", "hold", "paid", "off") == 0
    assert run("conduct", "auto-approve", "hold", "paid", "on") == 0
    after = json.loads(path.read_text())
    assert after["prompts"]["conduct"].pop("auto_approve_holds") == \
        {"migration": False, "restart_deploy": False, "paid": True}
    assert after == before
    raw = path.read_bytes()
    for bad in (("hold", "deleting", "off"), ("hold", "paid", "maybe"), ("hold", "paid"), ("hold",)):
        capsys.readouterr()
        assert run("conduct", "auto-approve", *bad) == 1
        assert capsys.readouterr().err.strip()
    assert path.read_bytes() == raw
    assert run("conduct", "auto-approve", "on") == 0  # the old form keeps working
    assert json.loads(path.read_text())["prompts"]["conduct"]["auto_approve_plans"] is True


def test_tick_passes_the_config_holds(cbox, tmp_path, capsys):
    ask = to_plan_ask(cbox, tmp_path, plan="# plan\n3. apply the migration\n")
    assert run("conduct", "auto-approve", "on") == 0
    assert run("conduct") == 0
    assert "the plan mentions a database migration" in capsys.readouterr().out
    assert conductor_state(tmp_path)["auto_holds"][ask["id"]]["key"] == "migration"
    assert run("conduct", "auto-approve", "hold", "migration", "off") == 0
    assert run("conduct") == 0
    assert f"auto-approved ops/CC99 plan {ask['id']}" in capsys.readouterr().out
    assert conductor_state(tmp_path)["auto_holds"] == {}
