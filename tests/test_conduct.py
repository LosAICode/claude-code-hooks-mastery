"""CC60: ``cc conduct``, the tick that starts prompts in background sessions and resumes them on the owner's answer.

Nothing real launches: ``claude`` is a fake script first on PATH that logs its argv (and CC_CONDUCTOR) and serves
``agents --json`` from a file. ``decide`` tests feed plain dicts with a fixed clock; the CLI tests reuse the CC9 box
(fakes under /dev/shm: /tmp is noexec)."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import fcntl
import json
import re
from datetime import datetime
from pathlib import Path

import pytest

try:
    import prompt_conduct as pcd
except ImportError:  # before CC60: the tests fail one by one, not at collection
    pcd = None
import prompt_asks as pa
from test_command_center_cc9 import NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_prompt_join import session, write_sessions

T = datetime.fromisoformat(NOW).timestamp()
REPO = Path(__file__).resolve().parents[1]


# --- decide(): pure ----------------------------------------------------------------------------------------------

def cand(n, needs_owner="", cost=""):
    return {"ref": f"ops/CC{n}", "path": f"/r/docs/Prompts/ops/Ops-CC{n}-X.md", "needs_owner": needs_owner,
            "cost": cost}


def entry(ref, sid, state="working", stage="plan", at=T - 60, **kw):
    return {"ref": ref, "name": pcd.session_name(ref), "sid": sid, "stage": stage, "state": state,
            "launched_at": at, "stage_at": at, "retired": [], **kw}


def agent(name, sid, status="busy", started=T - 60, **kw):
    return {"pid": 1, "kind": "background", "sessionId": sid, "name": name, "status": status,
            "startedAt": int(started * 1000), **kw}


def inp(**over):
    base = {"now": T, "cfg": pcd.config({"conduct": {"enabled": True}}), "agents": [], "asks": [], "status": {},
            "holder": {}, "live": set(), "candidates": [], "guard": None, "pace": 10.0, "plan_files": {}}
    return {**base, **over}


NOTE = f"\n\n{pcd.DONT_ASK_NOTE}"  # CC93: ends every launch and resume text


def launched(out):
    return [a["ref"] for a in out["actions"] if a["do"] == "launch"]


def test_starts_in_next_order_up_to_the_cap():
    out = pcd.decide({}, inp(cfg=pcd.config({"conduct": {"enabled": True, "cap": 2}}),
                             candidates=[cand(1), cand(2), cand(3)]))
    assert launched(out) == ["ops/CC1", "ops/CC2"]
    assert any("cap 2" in r["why"] for r in out["next"] if r["ref"] == "ops/CC3")
    a = out["actions"][0]
    assert a["argv"][1:7] == ["--bg", "-n", "cc-ops-CC1", "--model", "claude-fable-5-2", "--permission-mode"]
    assert a["argv"][7] == "plan" and a["argv"][-1] == "run /r/docs/Prompts/ops/Ops-CC1-X.md" + NOTE
    assert a["env"] == {"CC_CONDUCTOR": "1", "CC_CONDUCTOR_PROMPT": "ops/CC1"}  # `cc ask` works before any claim
    assert set(out["state"]["sessions"]) == {"ops/CC1", "ops/CC2"}


def test_a_working_session_counts_toward_the_cap():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    out = pcd.decide(st, inp(cfg=pcd.config({"conduct": {"enabled": True, "cap": 2}}),
                             agents=[agent("cc-ops-CC9", "s9")], status={"ops/CC9": "running"},
                             candidates=[cand(1), cand(2)]))
    assert launched(out) == ["ops/CC1"]


def test_sessions_waiting_on_the_owner_do_not_count():
    st = {"sessions": {f"ops/CC{n}": entry(f"ops/CC{n}", f"s{n}") for n in (8, 9)}}
    asks = [{"id": f"a{n}", "at": "2026-10-30T15:59:30+00:00", "prompt": f"ops/CC{n}", "session_id": f"s{n}",
             "kind": "plan", "answer_kind": None, "applied_at": None} for n in (8, 9)]
    out = pcd.decide(st, inp(cfg=pcd.config({"conduct": {"enabled": True, "cap": 2}}), asks=asks,
                             agents=[agent("cc-ops-CC8", "s8", "idle"), agent("cc-ops-CC9", "s9", "idle")],
                             status={"ops/CC8": "running", "ops/CC9": "running"}, candidates=[cand(1), cand(2)]))
    assert launched(out) == ["ops/CC1", "ops/CC2"]
    assert {r["ref"]: r["state"] for r in out["rows"]} == {"ops/CC8": "waiting_owner", "ops/CC9": "waiting_owner"}


@pytest.mark.parametrize("pace,why", [(90.0, "usage is 90%"), (91.5, "usage is 92%"),
                                      (None, "No usage data")])
def test_pace_at_90_percent_or_unknown_stops_new_starts(pace, why):  # CC68: was 80
    out = pcd.decide({}, inp(pace=pace, candidates=[cand(1)]))
    assert launched(out) == [] and any(why in s for s in out["stops"])


def test_low_memory_stops_new_starts():
    out = pcd.decide({}, inp(guard="MemAvailable 1.20 GB < 1.5 GB", candidates=[cand(1)]))
    assert launched(out) == [] and out["stops"] == ["Memory is 1.20 GB, below the 1.5 GB floor"]


def test_needs_owner_tracked_and_held_by_a_live_session_are_skipped():
    st = {"sessions": {"ops/CC2": entry("ops/CC2", "s2", state="parked")}}
    out = pcd.decide(st, inp(candidates=[cand(1, needs_owner="yes: pick a tier"), cand(2), cand(3), cand(4)],
                             holder={"ops/CC3": "live-sid"}, live={"live-sid"}))
    assert launched(out) == ["ops/CC4"]
    why = {r["ref"]: r["why"] for r in out["next"]}
    assert "needs owner" in why["ops/CC1"] and "parked" in why["ops/CC2"] and "held by live" in why["ops/CC3"]


def test_only_starts_the_listed_prompts():
    c = pcd.config({"conduct": {"enabled": True, "only": ["ops/CC2"]}})
    out = pcd.decide({}, inp(cfg=c, candidates=[cand(1), cand(2), cand(3)]))
    assert launched(out) == ["ops/CC2"]
    assert [r["why"] for r in out["next"] if r["ref"] != "ops/CC2"] == ["not in `only`"] * 2


def test_off_decides_nothing():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    out = pcd.decide(st, inp(cfg=pcd.config({"conduct": {"enabled": False}}), candidates=[cand(1)],
                             agents=[agent("cc-ops-CC9", "s9", "idle")], status={"ops/CC9": "running"}))
    assert out["actions"] == [] and out["state"] == st
    assert any("Pause all is on" in s for s in out["stops"])


def test_a_plan_at_its_dialog_becomes_a_plan_ask_once():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    common = {"agents": [agent("cc-ops-CC9", "s9", "waiting", waitingFor="plan approval")],
              "status": {"ops/CC9": "running"}, "plan_files": {"s9": "/p/plan-s9.md"}}
    out = pcd.decide(st, inp(**common))
    asks = [a for a in out["actions"] if a["do"] == "ask"]
    assert [(a["kind"], a["file"]) for a in asks] == [("plan", "/p/plan-s9.md")]
    # next tick: the ask is in the store, open → waiting on the owner, nothing new
    row = {"id": "x1", "at": "2026-10-30T16:00:00+00:00", "prompt": "ops/CC9", "session_id": "s9", "kind": "plan",
           "answer_kind": None, "applied_at": None}
    again = pcd.decide(out["state"], inp(**common, asks=[row]))
    assert [a for a in again["actions"] if a["do"] == "ask"] == []
    assert again["rows"][0]["state"] == "waiting_owner"


def test_a_session_waiting_on_anything_else_asks_a_question():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", stage="build")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "waiting", waitingFor="permission prompt")],
                             status={"ops/CC9": "running"}))
    asks = [a for a in out["actions"] if a["do"] == "ask"]
    assert [a["kind"] for a in asks] == ["question"] and "permission prompt" in asks[0]["text"]


def test_busy_past_its_stage_limit_and_quiet_is_resumed_once_with_no_ask():  # CC131: was a "stalled" question
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", at=T - 46 * 60)}}
    common = {"agents": [agent("cc-ops-CC9", "s9", "busy")], "status": {"ops/CC9": "running"}}
    out = pcd.decide(st, inp(**common))
    assert [a for a in out["actions"] if a["do"] == "ask"] == []
    (a,) = [a for a in out["actions"] if a["do"] == "resume"]
    assert a["argv"][-1] == pcd.RECOVER_PLAN + NOTE  # the plan stage's message, in plan mode
    assert "46 min" in out["state"]["sessions"]["ops/CC9"]["recovery"]["cause"]
    # a build stage gets longer
    st2 = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", stage="build", at=T - 46 * 60)}}
    assert pcd.decide(st2, inp(**common))["actions"] == []


def test_ended_with_no_ask_and_no_finish_is_resumed_once():  # CC131: was a "stalled" question
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", stage="build")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={"ops/CC9": "running"}))
    assert [a for a in out["actions"] if a["do"] == "ask"] == []
    (a,) = [a for a in out["actions"] if a["do"] == "resume"]
    assert a["argv"][-1] == pcd.RECOVER + NOTE


def test_a_finished_prompt_stops_its_session_and_is_dropped():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", stage="build")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={"ops/CC9": "deployed"}))
    assert [(a["do"], a.get("sid")) for a in out["actions"]] == [("stop", "s9")]
    assert out["state"]["sessions"] == {}


def test_a_new_launch_not_listed_yet_is_still_starting():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", None, at=T - 30)}}
    out = pcd.decide(st, inp(status={"ops/CC9": "pending"}))
    assert out["actions"] == [] and out["rows"][0]["state"] == "working"


def answered(kind, answer_kind, answer="", aid="a1"):
    return {"id": aid, "at": "2026-10-30T15:59:00+00:00", "prompt": "ops/CC9", "session_id": "s9", "kind": kind,
            "answer": answer, "answer_kind": answer_kind, "answered_at": "2026-10-30T15:59:30+00:00",
            "applied_at": None}


def test_an_approved_plan_resumes_as_build_on_opus_in_dontask():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "waiting")], status={"ops/CC9": "running"},
                             asks=[answered("plan", "approve")]))
    (a,) = [a for a in out["actions"] if a["do"] == "resume"]
    assert a["ask_id"] == "a1" and a["stop"] == "s9"
    assert a["argv"][1:4] == ["--bg", "--resume", "s9"]
    assert ["--model", "claude-opus-5-5"] == a["argv"][6:8] and ["--effort", "medium"] == a["argv"][8:10]
    assert ["--permission-mode", "dontAsk"] == a["argv"][10:12]
    assert a["argv"][-1] == pcd.BUILD_GO + NOTE and pcd.BUILD_GO.startswith("Approved. Go ahead.\n\n")
    assert '"next session"' in pcd.BUILD_GO  # CC131: the build carries on to the land
    e = out["state"]["sessions"]["ops/CC9"]
    assert (e["stage"], e["state"], e["retired"], e["stage_at"]) == ("build", "working", ["s9"], T)


def test_a_plan_change_stays_in_plan_mode_with_the_owners_words():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "waiting")], status={"ops/CC9": "running"},
                             asks=[answered("plan", "change", "split step 3")]))
    (a,) = [a for a in out["actions"] if a["do"] == "resume"]
    assert "claude-fable-5-2" in a["argv"] and a["argv"][a["argv"].index("--permission-mode") + 1] == "plan"
    assert a["argv"][-1] == "split step 3" + NOTE


def test_hold_parks_without_a_resume():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", stage="build")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={"ops/CC9": "running"},
                             asks=[answered("cost", "hold")]))
    assert [a["do"] for a in out["actions"]] == ["park"]
    assert out["state"]["sessions"]["ops/CC9"]["state"] == "parked"


def test_an_applied_answer_is_not_applied_again():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", stage="build")}}
    done = {**answered("question", "approve", "use 321"), "applied_at": "2026-10-30T15:59:40+00:00"}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "busy")], status={"ops/CC9": "running"},
                             asks=[done]))
    assert out["actions"] == []


def test_the_copy_is_found_by_name_and_reclaimed():
    e = entry("ops/CC9", "s9", stage="build", retired=["s9"])
    e["sid"] = None
    st = {"sessions": {"ops/CC9": e}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle", started=T - 600),
                                     agent("cc-ops-CC9", "s10", "busy", started=T - 20)],
                             status={"ops/CC9": "running"}, holder={"ops/CC9": "s9"}, live={"s10"}))
    assert [(a["do"], a.get("sid")) for a in out["actions"]] == [("claim", "s10")]
    assert out["state"]["sessions"]["ops/CC9"]["sid"] == "s10"


# --- the store: mark_applied ---------------------------------------------------------------------------------------

def test_mark_applied_is_check_and_set(tracker_env):
    row = pa.add("ops/CC9", "s9", "plan", text="x", now=T)
    pa.answer(row["id"], "", "approve", now=T + 1)
    assert pa.mark_applied(row["id"], now=T + 2) is True
    assert pa.mark_applied(row["id"], now=T + 3) is False
    assert pa.load()[0]["applied_at"]
    assert pa.mark_applied("nope") is False


# --- the CLI against the CC9 box with a fake claude ------------------------------------------------------------------

FAKE_CLAUDE = """#!/bin/sh
S="$FAKE_STATE"
printf '%s\\n' "$*" >> "$S/claude-argv"
echo "CC_CONDUCTOR=${CC_CONDUCTOR:-}" >> "$S/claude-env"
case "$1" in
  agents) cat "$S/agents.json" 2>/dev/null || echo '[]' ;;
  stop) case "$2" in  # like the real one (probed 11-27): only the short id, the sessionId's first block
          *-*) echo "No session matching '$2'."; exit 1 ;;
          *) echo "stopped $2" ;;
        esac ;;
  *) echo "started in the background" ;;
esac
"""


@pytest.fixture
def cbox(box, fakebin, tmp_path, monkeypatch):
    """The CC9 box plus a pending ops/CC99, a fake claude, a usage cache at 10% and conduct on (cap 4)."""
    (fakebin / "claude").write_text(FAKE_CLAUDE)
    (fakebin / "claude").chmod(0o755)
    write_prompt(box, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "pending"})
    cache = tmp_path / "usage.json"
    cache.write_text(json.dumps({"fetched": NOW, "week_cost": 214.0}))
    plans = tmp_path / "plans"
    plans.mkdir()
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["usage"] = {"cache": str(cache), "dollars_per_percent": 21.4}
    c["prompts"]["conduct"] = {"enabled": True, "cwd": str(tmp_path), "plans_dir": str(plans)}
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    return box


def argv_lines(tmp_path):
    f = tmp_path / "state" / "claude-argv"
    text = f.read_text().replace(NOTE, "").replace(pcd.BUILD_GO, pcd.APPROVED) if f.exists() else ""  # one line each
    return [x for x in text.splitlines() if not x.startswith("agents")]


def set_agents(tmp_path, rows):
    (tmp_path / "state" / "agents.json").write_text(json.dumps(rows))


def conductor_state(tmp_path):
    p = tmp_path / "tracker" / "conductor.json"
    return json.loads(p.read_text()) if p.exists() else None


def test_dry_run_prints_the_next_start_and_runs_nothing(cbox, tmp_path, capsys):
    assert run("conduct", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "dry run" in out and "start  ops/CC99" in out and "run " + str(cbox / "docs/Prompts/ops/Ops-CC99-X.md") in out
    assert argv_lines(tmp_path) == [] and conductor_state(tmp_path) is None


def test_dry_run_when_off_says_a_real_tick_would_do_nothing(cbox, tmp_path, capsys):
    assert run("conduct", "off") == 0
    capsys.readouterr()
    assert run("conduct", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "OFF" in out and "start  ops/CC99" in out and argv_lines(tmp_path) == []


def test_off_and_on_write_only_the_switch(cbox, tmp_path, capsys):
    before = json.loads((tmp_path / "config.json").read_text())
    assert run("conduct", "off") == 0
    after = json.loads((tmp_path / "config.json").read_text())
    assert after["prompts"]["conduct"]["enabled"] is False
    after["prompts"]["conduct"]["enabled"] = True
    assert after == before
    assert run("conduct") == 0  # off: reports, launches nothing
    assert "conduct is off" in capsys.readouterr().out and argv_lines(tmp_path) == []
    assert run("conduct", "on") == 0
    assert json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]["enabled"] is True


def test_a_tick_launches_then_asks_the_plan_then_resumes_once_then_reclaims(cbox, tmp_path, capsys):
    path = cbox / "docs/Prompts/ops/Ops-CC99-X.md"
    assert run("conduct") == 0
    (launch,) = argv_lines(tmp_path)
    assert launch.startswith("--bg -n cc-ops-CC99 --model claude-fable-5-2 --permission-mode plan --settings ")
    assert launch.endswith(f"conductor-settings.json run {path}")
    assert "CC_CONDUCTOR=1" in (tmp_path / "state" / "claude-env").read_text()
    assert conductor_state(tmp_path)["sessions"]["ops/CC99"]["state"] == "working"
    # the session claimed itself and sits at its plan dialog
    sid = "dddd4444-0000-0000-0000-000000000004"
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "running", "session_id": sid})
    write_sessions(tmp_path / "tracker", [session(sid, seen=1)])
    set_agents(tmp_path, [agent("cc-ops-CC99", sid, "waiting", waitingFor="plan approval")])
    plan = tmp_path / "plans" / f"cc99-plan-{sid}.md"
    plan.write_text("# plan\n")
    assert run("conduct") == 0
    (ask,) = pa.open_asks()
    assert (ask["prompt"], ask["kind"], ask["file"], ask["session_id"]) == ("ops/CC99", "plan", str(plan), sid)
    assert run("conduct") == 0 and len(pa.load()) == 1  # asked once
    # the owner approves: stop + resume as build, applied exactly once
    pa.answer(ask["id"], "", "approve")
    n = len(argv_lines(tmp_path))
    assert run("conduct") == 0
    new = argv_lines(tmp_path)[n:]
    assert new[0] == f"stop {sid.split('-')[0]}"  # `claude stop` takes the short id only
    assert re.match(rf"--bg --resume {sid} -n cc-ops-CC99 --model claude-opus-5-5 --effort medium "
                    r"--permission-mode dontAsk --settings \S+ Approved\. Go ahead\.$", new[1])
    assert pa.load()[0]["applied_at"]
    assert run("conduct") == 0 and argv_lines(tmp_path)[n + 2:] == []
    # the copy shows up under the same name with a new id: the prompt is re-claimed for it
    copy = "eeee5555-0000-0000-0000-000000000005"
    write_sessions(tmp_path / "tracker", [session(copy, seen=1)])
    (tmp_path / "tracker" / f"{sid}.json").unlink()
    set_agents(tmp_path, [agent("cc-ops-CC99", copy, "busy", started=T)])
    capsys.readouterr()
    assert run("conduct") == 0
    assert f"session_id: {copy}" in path.read_text()
    assert conductor_state(tmp_path)["sessions"]["ops/CC99"]["sid"] == copy


def test_a_failed_launch_is_not_tracked(cbox, tmp_path, fakebin, capsys):
    (fakebin / "claude").write_text(FAKE_CLAUDE.replace('*) echo "started in the background" ;;',
                                                        '*) echo "Workspace not trusted" >&2; exit 1 ;;'))
    assert run("conduct") == 1
    assert "launch ops/CC99 failed" in capsys.readouterr().err
    assert conductor_state(tmp_path)["sessions"] == {}


def test_a_tick_while_another_runs_does_nothing(cbox, tmp_path, capsys):
    (tmp_path / "tracker").mkdir(exist_ok=True)
    with open(tmp_path / "tracker" / "conductor.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        assert run("conduct") == 0
    assert "another tick is running" in capsys.readouterr().out and argv_lines(tmp_path) == []


# --- the permissions file -------------------------------------------------------------------------------------------

def rule_matches(rule, command):
    """Claude Code's Bash rule forms: ``Bash(prefix:*)`` (a word-boundary prefix) and ``Bash(glob)`` with ``*``."""
    m = re.fullmatch(r"Bash\((.*)\)", rule)
    if not m:
        return False
    pat = m.group(1)
    if pat.endswith(":*"):
        pre = pat[:-2]
        return command == pre or command.startswith(pre + " ")
    return re.fullmatch(".*".join(re.escape(x) for x in pat.split("*")), command) is not None


OWNER_QUOTE = ["hold ops/CC9 --why x", "unhold ops/CC9", "deploy-run", "deploy-run --only web",
               "requests --close abcd", "requests --open --close abcd", "proofs --legacy --close ops/CC9",
               "park --archive /var/lib/neurogen-worktrees/x"]
RESTARTS = ["systemctl restart neurogenserver", "sudo systemctl restart neurogenserver-celery",
            "systemctl stop neurogenserver-voice", "systemctl reload neurogenserver", "systemctl start neurogenserver",
            "flock /run/lock/neurogen-aa-deploy.lock scripts/restart_web.sh", "bash scripts/restart_web.sh",
            "python3 /opt/claude-code-hooks-mastery/scripts/deploy_windows.py run --cron"]


@pytest.mark.parametrize("command", [f"{pre}{c}" for c in OWNER_QUOTE for pre in (
    "python3 /opt/claude-code-hooks-mastery/scripts/command_center.py ", "python3 scripts/command_center.py ",
    "/opt/claude-code-hooks-mastery/scripts/command_center.py ")] + RESTARTS)
def test_the_conductor_settings_deny_owner_quote_commands_and_restarts(command):
    perms = json.loads((REPO / ".claude" / "conductor-settings.json").read_text())["permissions"]
    assert any(rule_matches(r, command) for r in perms["deny"]), command


def test_the_conductor_settings_set_the_flag_and_keep_reads_allowed():
    s = json.loads((REPO / ".claude" / "conductor-settings.json").read_text())
    assert s["env"]["CC_CONDUCTOR"] == "1"
    for ok in ("python3 scripts/command_center.py ask plan --file /x.md", "python3 scripts/command_center.py next",
               "git status", "systemctl status neurogenserver"):
        assert not any(rule_matches(r, ok) for r in s["permissions"]["deny"]), ok
    assert "AskUserQuestion" in s["permissions"]["deny"] and "Skill(deploy)" in s["permissions"]["deny"]
    assert "ExitPlanMode" in s["permissions"]["allow"]
    assert not any(re.search(r"(?i)password|PGPASSWORD|secret", r) for r in s["permissions"]["allow"])


def test_a_review_asked_at_on_main_is_answered_into_the_session_before_it_is_dropped():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", stage="build")}}
    common = {"agents": [agent("cc-ops-CC9", "s9", "idle")], "status": {"ops/CC9": "on-main"}}
    review = {**answered("review", None), "answer": None, "answered_at": None}
    out = pcd.decide(st, inp(**common, asks=[review]))
    assert out["actions"] == [] and out["rows"][0]["state"] == "waiting_owner"
    out = pcd.decide(st, inp(**common, asks=[answered("review", "approve")]))
    assert [a["do"] for a in out["actions"]] == ["resume"] and out["actions"][0]["argv"][-1] == "Approved. Go ahead." + NOTE


def test_an_answered_needs_owner_starts_and_an_open_one_is_skipped(cbox, tmp_path, capsys):
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "pending", "needs_owner": '"yes: pick a tier"'})
    write_prompt(cbox, "ops/Ops-CC98-X.md", {"id": "CC98", "status": "pending",
                                             "needs_owner": '"answered: owner 11-19: tier B"'})
    assert run("conduct", "--dry-run") == 0
    out = capsys.readouterr().out
    assert re.search(r"skip\s+ops/CC99\s+needs owner: yes: pick a tier", out)
    assert re.search(r"start\s+ops/CC98\s+run ", out)


def test_an_answer_before_the_session_is_listed_waits_and_a_vanished_session_is_stalled():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", None, at=T - 120)}}  # launched 15:58, answered 15:59
    out = pcd.decide(st, inp(status={"ops/CC9": "pending"}, asks=[answered("plan", "approve")]))
    assert out["actions"] == [] and out["state"]["sessions"]["ops/CC9"]["stage"] == "plan"
    st = {"sessions": {"ops/CC9": entry("ops/CC9", None, at=T - 600)}}
    out = pcd.decide(st, inp(status={"ops/CC9": "running"}))
    (a,) = out["actions"]
    assert a["do"] == "ask" and "not in `claude agents`" in a["text"]


def test_stop_uses_the_short_id_claude_stop_accepts():
    sid = "40cb2224-2f0a-407c-936a-21ce588adfa8"
    st = {"sessions": {"ops/CC9": entry("ops/CC9", sid, stage="build")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", sid, "idle")], status={"ops/CC9": "deployed"}))
    assert [a["argv"][1:] for a in out["actions"]] == [["stop", "40cb2224"]]
    assert pcd.short_id(sid) == "40cb2224" and pcd.short_id("s9") == "s9"


def test_a_resumed_copy_gets_its_prompt_in_the_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path))
    pa.add("ops/CC9", "s9", "plan", text="p", now=T - 60)
    (row,) = pa.load()
    pa.answer(row["id"], "", "approve", now=T - 30)
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "waiting")], status={"ops/CC9": "running"},
                             asks=pa.load()))
    seen = []
    pcd.apply(out, lambda argv, env: seen.append((argv[1], env)) or (0, ""), T, lambda ref, sid: 0)
    assert ("--bg", {"CC_CONDUCTOR": "1", "CC_CONDUCTOR_PROMPT": "ops/CC9"}) in seen


def test_landing_without_a_review_ask_gets_one_so_sign_off_comes_before_shipping():
    """CC61 live 11-28: FP16 landed on main and asked for no review, so the next window would have shipped it."""
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", stage="build")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={"ops/CC9": "on-main"}))
    assert [(a["do"], a.get("kind")) for a in out["actions"]] == [("stop", None), ("ask", "review")]
    assert out["actions"][1]["final_of"] == "s9" and "landed on main" in out["actions"][1]["text"]
    review = {"id": "r1", "at": "2026-10-30T15:59:00+00:00", "prompt": "ops/CC9", "kind": "review",
              "answer_kind": "approve", "applied_at": "2026-10-30T16:00:00+00:00"}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={"ops/CC9": "on-main"},
                             asks=[review]))
    assert [a["do"] for a in out["actions"]] == ["stop"]  # the session asked itself (and the owner signed off)
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={"ops/CC9": "done"}))
    assert [a["do"] for a in out["actions"]] == ["stop"]  # nothing left to ship


def test_the_conductors_review_ask_carries_the_sessions_last_report(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    proj = tmp_path / "projects" / "-x"
    proj.mkdir(parents=True)
    rows = [{"type": "assistant", "message": {"content": [{"type": "text", "text": "working"}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "input": {}}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Landed: the fix is on main."}]}}]
    (proj / "s9-full.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(pcd, "PROJECTS", tmp_path / "projects")
    out = {"actions": [{"do": "ask", "ref": "ops/CC9", "sid": "s9-full", "kind": "review", "text": "t",
                        "file": None, "final_of": "s9-full"}], "state": {"sessions": {}}}
    pcd.apply(out, lambda argv, env: (0, ""), T, lambda ref, sid: 0)
    (row,) = pa.load()
    assert row["kind"] == "review" and open(row["file"]).read().strip() == "Landed: the fix is on main."


# --- CC64: the queue (`conduct add|remove|--queue`) ---------------------------------------------------------------

def conduct_cfg(tmp_path):
    return json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]


def test_add_checks_the_ref_and_is_idempotent(cbox, tmp_path, capsys):
    assert run("conduct", "add", "CC99") == 0  # any find_prompt form; stored as module/ID
    assert conduct_cfg(tmp_path)["only"] == ["ops/CC99"]
    assert "queued ops/CC99" in capsys.readouterr().out
    assert run("conduct", "add", "ops/CC99") == 0
    assert "already queued" in capsys.readouterr().out and conduct_cfg(tmp_path)["only"] == ["ops/CC99"]
    assert run("conduct", "add", "ops/CC404") == 1
    assert "no prompt matches" in capsys.readouterr().err and conduct_cfg(tmp_path)["only"] == ["ops/CC99"]


def test_add_refuses_a_closed_prompt(cbox, tmp_path, capsys):
    write_prompt(cbox, "ops/Ops-CC98-Y.md", {"id": "CC98", "status": "done"})
    assert run("conduct", "add", "ops/CC98") == 1
    assert "done" in capsys.readouterr().err and "only" not in conduct_cfg(tmp_path)


def test_remove_of_the_last_ref_closes_the_queue_and_open_opens_it(cbox, tmp_path, capsys):
    """CC66: emptying the queue never turns into "anything in cc next": the last remove closes it (``["none"]``)."""
    write_prompt(cbox, "ops/Ops-CC97-Z.md", {"id": "CC97", "status": "pending"})
    assert run("conduct", "add", "ops/CC99") == 0 and run("conduct", "add", "ops/CC97") == 0
    assert run("conduct", "remove", "ops/CC97") == 0 and conduct_cfg(tmp_path)["only"] == ["ops/CC99"]
    assert run("conduct", "remove", "ops/CC97") == 1  # not queued
    capsys.readouterr()
    assert run("conduct", "remove", "ops/CC99") == 0 and conduct_cfg(tmp_path)["only"] == ["none"]
    assert "closed (nothing starts)" in capsys.readouterr().out
    assert run("conduct", "add", "ops/CC99") == 0 and conduct_cfg(tmp_path)["only"] == ["ops/CC99"]  # sentinel dropped
    capsys.readouterr()
    assert run("conduct", "remove", "ops/CC99", "--open") == 0 and conduct_cfg(tmp_path)["only"] == []
    assert "open: anything in cc next" in capsys.readouterr().out


def test_close_starts_nothing(cbox, tmp_path, capsys):
    """CC66 ``conduct close``: ``only = ["none"]``; ``--queue`` and the tick say so, and a tick starts nothing."""
    assert run("conduct", "close") == 0 and conduct_cfg(tmp_path)["only"] == ["none"]
    capsys.readouterr()
    assert run("conduct", "--queue") == 0
    assert "queue: closed (nothing starts)" in capsys.readouterr().out
    assert run("conduct", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "queue: closed (nothing starts)" in out.splitlines()[0] and "not in `only`" in out
    assert run("conduct") == 0 and argv_lines(tmp_path) == []
    assert run("conduct", "add", "none") == 1 and conduct_cfg(tmp_path)["only"] == ["none"]  # never a prompt


def test_add_and_remove_write_only_the_queue(cbox, tmp_path):
    before = json.loads((tmp_path / "config.json").read_text())
    assert run("conduct", "add", "ops/CC99") == 0
    after = json.loads((tmp_path / "config.json").read_text())
    assert after["prompts"]["conduct"].pop("only") == ["ops/CC99"] and after == before
    assert run("conduct", "remove", "ops/CC99", "--open") == 0
    after = json.loads((tmp_path / "config.json").read_text())
    assert after["prompts"]["conduct"].pop("only") == [] and after == before
    assert run("conduct", "close") == 0
    after = json.loads((tmp_path / "config.json").read_text())
    assert after["prompts"]["conduct"].pop("only") == ["none"] and after == before


def test_queue_prints_the_refs_or_open_and_marks_a_finished_one(cbox, tmp_path, capsys):
    assert run("conduct", "--queue") == 0
    assert "open: anything in cc next" in capsys.readouterr().out
    write_prompt(cbox, "ops/Ops-CC98-Y.md", {"id": "CC98", "status": "pending"})
    assert run("conduct", "add", "ops/CC98") == 0 and run("conduct", "add", "ops/CC99") == 0
    write_prompt(cbox, "ops/Ops-CC98-Y.md", {"id": "CC98", "status": "done"})
    capsys.readouterr()
    assert run("conduct", "--queue") == 0
    out = capsys.readouterr().out
    assert "ops/CC98 (done: never starts)" in out and "ops/CC99" in out and argv_lines(tmp_path) == []


def test_the_tick_names_the_queue(cbox, tmp_path, capsys):
    assert run("conduct", "--dry-run") == 0
    assert "queue: open: anything in cc next" in capsys.readouterr().out.splitlines()[0]
    assert run("conduct", "add", "ops/CC99") == 0
    capsys.readouterr()
    assert run("conduct", "--dry-run") == 0
    assert "queue: ops/CC99" in capsys.readouterr().out.splitlines()[0]


def test_add_and_remove_need_a_ref(cbox, capsys):
    assert run("conduct", "add") == 1 and "needs a prompt" in capsys.readouterr().err


# --- CC68: Enhanced Auto Mode (a memory-driven cap, the open queue, paid prompts wait on a Start) -----------------

def auto(**over):
    return pcd.config({"conduct": {"enabled": True, "cap_mode": "auto", **over}})


def auto_tick(state, cands, mem_gb=4.0, **over):
    return pcd.decide(state, inp(cfg=auto(), candidates=cands, mem_gb=mem_gb, **over))


def working_entries(refs):
    return {"sessions": {r: entry(r, "s" + r[-1]) for r in refs}}


def test_auto_mode_starts_one_per_tick_while_memory_is_above_the_floor_up_to_cap_max():
    cands = [cand(n) for n in range(1, 7)]
    st, started = {}, []
    for _ in range(6):
        out = auto_tick(st, cands)
        started += launched(out)
        assert len(launched(out)) <= 1  # MemAvailable lags a launch: one start per tick
        st = out["state"]
        for e in st["sessions"].values():  # each launched session shows as busy next tick
            e["sid"] = e["sid"] or "x" + e["ref"][-1]
    assert started == ["ops/CC1", "ops/CC2", "ops/CC3", "ops/CC4"]  # cap_max 4 by default
    assert pcd.DEFAULTS["cap_max"] == 4 and pcd.DEFAULTS["mem_floor_gb"] == 2.5


def test_auto_mode_starts_none_below_the_memory_floor_and_says_so():
    out = auto_tick({}, [cand(1)], mem_gb=2.1)
    assert launched(out) == []
    assert "Memory is 2.10 GB, below the 2.5 GB floor" in out["stops"]
    assert any(r["why"] == "Memory is 2.10 GB, below the 2.5 GB floor" for r in out["next"])
    out = auto_tick({}, [cand(1)], mem_gb=None)
    assert launched(out) == [] and any("Memory could not be read" in s for s in out["stops"])


def test_auto_mode_never_stops_a_running_session_when_memory_drops():
    st = working_entries(["ops/CC8", "ops/CC9"])
    out = auto_tick(st, [cand(1)], mem_gb=1.9, agents=[agent("cc-ops-CC8", "s8"), agent("cc-ops-CC9", "s9")],
                    status={"ops/CC8": "running", "ops/CC9": "running"})
    assert out["actions"] == [] and set(out["state"]["sessions"]) == {"ops/CC8", "ops/CC9"}


@pytest.mark.parametrize("pace,starts", [(89.0, True), (90.0, False), (95.0, False)])
def test_the_pace_stop_is_90_percent(pace, starts):
    assert pcd.DEFAULTS["pace_stop_pct"] == 90
    out = auto_tick({}, [cand(1)], pace=pace)
    assert bool(launched(out)) is starts
    out = pcd.decide({}, inp(pace=pace, candidates=[cand(1)]))  # fixed mode too
    assert bool(launched(out)) is starts


def test_fixed_mode_is_the_default_and_unchanged():
    assert pcd.DEFAULTS["cap_mode"] == "fixed"
    out = pcd.decide({}, inp(cfg=pcd.config({"conduct": {"enabled": True, "cap": 2}}), mem_gb=0.1,
                             candidates=[cand(1), cand(2), cand(3, cost="~575 credits")]))
    assert launched(out) == ["ops/CC1", "ops/CC2"]  # two in one tick, memory floor and paid skip are auto-only


def test_a_closed_queue_starts_nothing_in_auto_mode():
    out = pcd.decide({}, inp(cfg=auto(only=["none"]), mem_gb=6.0, candidates=[cand(1), cand(2)]))
    assert launched(out) == [] and all(r["why"] == "not in `only`" for r in out["next"])


def test_auto_mode_skips_needs_owner_and_takes_the_open_queue_in_order():
    out = auto_tick({}, [cand(1, needs_owner="yes: pick a tier"), cand(2), cand(3)])
    assert launched(out) == ["ops/CC2"]
    assert out["next"][0]["why"].startswith("needs owner") and "cap 1" in out["next"][2]["why"]


@pytest.mark.parametrize("cost", ["session tokens; then at most 1 owner-approved build (~575 credits)",
                                  "session tokens; proof costs real provider minutes (< $0.05)",
                                  "session tokens; the live proof is one real Premium voice call (~15-30 credits)",
                                  "starts one NeuroGen AI build",
                                  "session tokens; pure and sandbox tests free; proof = 1 owner-approved build"])
def test_a_paid_prompt_waits_on_the_owners_start_in_auto_mode(cost):
    assert pcd.paid_reason(cost)
    out = auto_tick({}, [cand(1, cost=cost), cand(2)])
    assert launched(out) == ["ops/CC2"]
    assert out["next"][0]["why"] == "costs credits: waits on your Start"
    out = pcd.decide({}, inp(cfg=auto(owner_starts=["ops/CC1"]), mem_gb=4.0, candidates=[cand(1, cost=cost)]))
    assert launched(out) == ["ops/CC1"]  # the owner's Start lets it through


@pytest.mark.parametrize("cost", ["session tokens only; 0 credits", "session tokens only to build; 0 credits",
                                  "session tokens only; no build", "session tokens only; 0 AI credits",
                                  "session tokens only; proof rides the next owner-approved funnel build",
                                  "session tokens only; 0 credits for the fixes and probes (a paid live proof goes "
                                  "to the owner first)", "session tokens only; no build, no AI credits",
                                  "session tokens only; proof 0 cr on a probe project (no build)", "", None])
def test_free_cost_lines_are_not_paid(cost):
    assert pcd.paid_reason(cost) == ""


def test_ready_waits_are_owner_reason_skips_with_free_capacity_and_ignore_memory():
    cands = [cand(1, needs_owner="yes: pick a tier"), cand(2, cost="~575 credits"), cand(3)]
    hi, lo = auto_tick({}, cands, mem_gb=6.0), auto_tick({}, cands, mem_gb=1.0)
    assert hi["ready_waits"] == lo["ready_waits"] == [
        {"ref": "ops/CC1", "why": "needs owner: yes: pick a tier"},
        {"ref": "ops/CC2", "why": "costs credits: waits on your Start"}]
    st = working_entries(["ops/CC6", "ops/CC7", "ops/CC8", "ops/CC9"])  # cap_max reached: nothing is free
    full = auto_tick(st, cands, agents=[agent(f"cc-ops-CC{n}", f"s{n}") for n in (6, 7, 8, 9)],
                     status={f"ops/CC{n}": "running" for n in (6, 7, 8, 9)})
    assert full["ready_waits"] == []
    closed = pcd.decide({}, inp(cfg=auto(only=["none"]), mem_gb=4.0, candidates=[cand(3)]))
    assert closed["ready_waits"] == [{"ref": "ops/CC3", "why": "not in `only`"}]


def test_the_slots_guard_still_wins_in_auto_mode():
    out = auto_tick({}, [cand(1)], mem_gb=6.0, guard="MemAvailable 1.20 GB < 1.5 GB")
    assert launched(out) == [] and any("Memory is 1.20 GB" in s for s in out["stops"])


def test_conduct_dry_run_shows_the_auto_line_and_a_floor_override(cbox, tmp_path, capsys, monkeypatch):
    import slots
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"]["cap_mode"] = "auto"
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    real = slots.memory()
    monkeypatch.setattr(slots, "memory", lambda: {**real, "available_kb": int(3.1 * 1048576)})
    assert run("conduct", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "auto · cap 1 of max 4 · memory 3.1 GB (floor 2.5)" in out.splitlines()[0]
    assert re.search(r"start\s+ops/CC99\s+run ", out) and argv_lines(tmp_path) == []
    assert run("conduct", "--dry-run", "--mem-floor", "99") == 0
    out = capsys.readouterr().out
    assert "Memory is 3.10 GB, below the 99.0 GB floor" in out and argv_lines(tmp_path) == []
    assert run("conduct", "--mem-floor", "99") == 1  # never on a live tick
    assert "--dry-run" in capsys.readouterr().err


def test_in_auto_mode_add_on_an_open_queue_keeps_it_open(cbox, tmp_path, capsys):
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"].update(cap_mode="auto", only=[])
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    assert run("conduct", "add", "ops/CC99") == 0
    got = conduct_cfg(tmp_path)
    assert got["only"] == [] and got["owner_starts"] == ["ops/CC99"]
    assert "queued ops/CC99" in capsys.readouterr().out
    assert run("conduct", "remove", "ops/CC99") == 0
    got = conduct_cfg(tmp_path)
    assert got["only"] == [] and got["owner_starts"] == []  # still open: nothing closes it but `close`


# --- CC65: adopt a hand session whose terminal is gone ----------------------------------------------------------------

H = "abcd1234-0000-4000-8000-000000000065"


def hs(**kw):
    """A hand session holding ops/CC99, started where the conductor resumes from (the hooks repo)."""
    return {"sid": H, "ref": "ops/CC99", "path": "/r/docs/Prompts/ops/Ops-CC99-X.md", "status": "running",
            "has_plan": False, "cwd": str(pcd.REPO), "kind": "interactive", **kw}


RUNNING = {"pid": 4242, "count": 1}
ANSWERS, DEAD, GONE = {"state": "answers", "lastack_s": 5.0}, {"state": "dead", "lastack_s": 300.0}, {"state": "gone"}


def adopt(session=None, proc=None, peer=GONE, state=None, force=False):
    return pcd.adopt_plan(session or hs(), proc, peer, state or {"sessions": {}}, force, pcd.config(None), T)


def test_adopt_refuses_a_running_session_whose_peer_answers_unless_forced():
    out = adopt(proc=RUNNING, peer=ANSWERS)
    assert set(out) == {"refuse"} and "SSH link still answers" in out["refuse"] and "--force" in out["refuse"]
    assert "last ACK 5 s ago" in out["refuse"]
    out = adopt(proc=RUNNING, peer=ANSWERS, force=True)
    assert [a["do"] for a in out["actions"]] == ["stop", "resume"] and out["actions"][0]["pid"] == 4242


def test_adopt_stops_the_pid_then_resumes_when_the_peer_is_dead():
    out = adopt(proc=RUNNING, peer=DEAD)
    stop, resume = out["actions"]
    assert stop == {"do": "stop", "pid": 4242, "sid": H}
    assert resume["argv"][1:8] == ["--bg", "--resume", H, "-n", "cc-ops-CC99", "--model", "claude-fable-5-2"]
    assert resume["argv"][-1] == pcd.ADOPTED + NOTE and "the conductor adopted you (CC65)" in pcd.ADOPTED
    assert resume["env"] == {"CC_CONDUCTOR": "1", "CC_CONDUCTOR_PROMPT": "ops/CC99"}


def test_adopt_of_a_gone_process_only_resumes():
    out = adopt(proc=None, peer=GONE)
    assert [a["do"] for a in out["actions"]] == ["resume"]


def test_the_adopted_entry_retires_the_old_id_and_takes_its_stage_from_the_prompt():
    e = adopt()["entry"]
    assert e == {"ref": "ops/CC99", "name": "cc-ops-CC99", "sid": None, "stage": "plan", "state": "working",
                 "launched_at": T, "stage_at": T, "retired": [H], "path": "/r/docs/Prompts/ops/Ops-CC99-X.md",
                 "adopted": True}
    assert adopt(hs(status="pending", has_plan=True))["entry"]["stage"] == "plan"
    out = adopt(hs(has_plan=True))
    assert out["entry"]["stage"] == "build"
    assert out["actions"][0]["argv"][6:12] == ["--model", "claude-opus-5-5", "--effort", "medium", "--permission-mode",
                                          "dontAsk"]


def test_a_session_with_no_open_prompt_becomes_a_question_entry_that_only_resumes():
    for s in (hs(ref=None, path=None, status=None), hs(status="on-main")):
        out = adopt(s)
        assert out["ref"] == "adopt/abcd1234" and out["entry"]["stage"] == "question"
        assert [a["do"] for a in out["actions"]] == ["resume"]
        assert out["actions"][0]["env"]["CC_CONDUCTOR_PROMPT"] == "adopt/abcd1234"


def test_adopt_refuses_what_is_not_a_lost_hand_session():
    mine = {"sessions": {"ops/CC1": entry("ops/CC1", None, retired=[H])}}
    assert "conductor's session already" in adopt(state=mine)["refuse"]
    assert "background session" in adopt(hs(kind="bg"))["refuse"]
    tracked = {"sessions": {"ops/CC99": entry("ops/CC99", "other-sid")}}
    assert "tracks ops/CC99 already" in adopt(state=tracked)["refuse"]
    out = adopt(hs(cwd="/opt/neurogenserver"))
    assert "started in /opt/neurogenserver" in out["refuse"] and f"/resume {H}" in out["refuse"]
    assert "2 processes" in adopt(proc={"pid": 1, "count": 2}, peer=DEAD)["refuse"]
    assert "does not run under SSH" in adopt(proc=RUNNING, peer={"state": "none"})["refuse"]  # tmux: attach to it


def test_a_tick_over_an_adopted_entry_counts_it_and_asks_when_it_stops():
    st = {"sessions": {"adopt/abcd1234": {**adopt(hs(ref=None, status=None))["entry"], "launched_at": T - 600,
                                          "stage_at": T - 600}}}
    cap1 = pcd.config({"conduct": {"enabled": True, "cap": 1}})
    out = pcd.decide(st, inp(cfg=cap1, candidates=[cand(1)], agents=[agent("cc-adopt-abcd1234", "copy-1", "busy")]))
    assert launched(out) == [] and out["state"]["sessions"]["adopt/abcd1234"]["sid"] == "copy-1"  # holds the slot
    out = pcd.decide(st, inp(cfg=cap1, agents=[agent("cc-adopt-abcd1234", "copy-1", "idle")]))
    (a,) = [a for a in out["actions"] if a["do"] == "ask"]
    assert (a["ref"], a["kind"], a["sid"]) == ("adopt/abcd1234", "question", "copy-1")


TREE = {1: (0, "systemd"), 1173: (1, "sshd"), 10: (1173, "sshd-session"), 11: (10, "sshd-session"), 12: (11, "bash"),
        13: (12, "claude"), 20: (1, "tmux: server"), 21: (20, "bash"), 22: (21, "claude"), 30: (1, "claude"),
        31: (30, "2.1.332"), 32: (31, "2.1.332")}


def test_ssh_tmux_walks_the_ancestors():
    assert pcd.ssh_tmux(TREE, 13) == ([11, 10], False)
    assert pcd.ssh_tmux(TREE, 22) == ([], True)
    assert pcd.ssh_tmux(TREE, 32) == ([], False)
    assert pcd.ssh_tmux({5: (5, "claude")}, 5) == ([], False)  # a loop ends


SS = ('0 0 10.0.0.1:22 10.0.0.9:56142 users:(("sshd-session",pid=11,fd=4),("sshd-session",pid=10,fd=4)) '
      'timer:(keepalive,87min,0)\n'
      '\t sack cubic rtt:132.5/22.0 lastsnd:15315 lastrcv:17718 lastack:15177 busy:582794ms\n'
      '0 36 10.0.0.1:22 10.0.0.8:63242 users:(("sshd-session",pid=41,fd=4),("sshd-session",pid=40,fd=4)) '
      'timer:(on,25sec,6)\n'
      '\t sack cubic backoff:6 rtt:200/100 lastsnd:900 lastrcv:793089 lastack:793000\n')


def test_peer_state_reads_ss():
    assert pcd.peer_state(SS, [11, 10]) == {"state": "answers", "lastack_s": 15.177}
    assert pcd.peer_state(SS, [41, 40]) == {"state": "dead", "lastack_s": 793.0}
    assert pcd.peer_state(SS, [77])["state"] == "gone"
    assert pcd.peer_state(SS, [])["state"] == "none"
    assert pcd.peer_state(None, [11])["state"] == "answers"  # unreadable: never a reason to stop a process


@pytest.fixture
def abox(cbox, tmp_path, monkeypatch):
    """The conductor box plus a hand session H that hung up holding ops/CC99, started in the conductor's cwd."""
    files = tmp_path / "claude-sessions"
    files.mkdir()
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(files))
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "running", "session_id": H})
    write_sessions(tmp_path / "tracker", [session(H, "ended", seen=30, end_reason="other", cwd=str(tmp_path))])
    return files


def test_adopt_dry_run_prints_the_plan_and_changes_nothing(abox, tmp_path, capsys):
    assert run("adopt", H[:8], "--dry-run") == 0
    out = capsys.readouterr().out
    assert f"dry run: adopt {H[:8]} as ops/CC99 (plan); peer gone" in out
    assert f"--bg --resume {H} -n cc-ops-CC99" in out and "CC_CONDUCTOR_PROMPT=ops/CC99" in out
    assert "nothing stopped, resumed or written" in out
    assert argv_lines(tmp_path) == [] and conductor_state(tmp_path) is None


def test_adopt_resumes_it_under_the_conductor_and_tracks_it(abox, tmp_path, capsys):
    assert run("adopt", H[:8]) == 0
    (line,) = argv_lines(tmp_path)
    assert re.match(rf"--bg --resume {H} -n cc-ops-CC99 --model claude-fable-5-2 --permission-mode plan "
                    r"--settings \S+ Your terminal is gone; the conductor adopted you \(CC65\)\.", line)
    assert "CC_CONDUCTOR=1" in (tmp_path / "state" / "claude-env").read_text()
    e = conductor_state(tmp_path)["sessions"]["ops/CC99"]
    assert (e["retired"], e["sid"], e["adopted"], e["state"]) == ([H], None, True, "working")
    assert "runs in the background as cc-ops-CC99" in capsys.readouterr().out
    assert run("adopt", H[:8]) == 1  # twice: the conductor has it
    assert "conductor's session already" in capsys.readouterr().err


def test_adopt_keeps_the_id_when_the_copy_kept_it(abox, tmp_path):
    set_agents(tmp_path, [agent("cc-ops-CC99", H, "busy")])
    assert run("adopt", H[:8]) == 0
    e = conductor_state(tmp_path)["sessions"]["ops/CC99"]
    assert (e["sid"], e["retired"]) == (H, [])


def test_a_failed_adopt_resume_writes_nothing(abox, tmp_path, fakebin, capsys):
    (fakebin / "claude").write_text(FAKE_CLAUDE.replace('*) echo "started in the background" ;;',
                                                        '*) echo "No conversation found" >&2; exit 1 ;;'))
    assert run("adopt", H[:8]) == 1
    assert "resume failed (exit 1): No conversation found" in capsys.readouterr().err
    assert conductor_state(tmp_path) is None


def test_adopt_refuses_an_unknown_or_short_prefix(abox, capsys):
    assert run("adopt", "zzzz") == 2 and "matches no session" in capsys.readouterr().err
    assert run("adopt", "abc") == 2


def test_adopt_refuses_a_running_session_it_cannot_judge_dead(abox, tmp_path, capsys):
    import subprocess as sp

    import prompt_center as pc

    child = sp.Popen(["sleep", "30"])
    try:
        (abox / f"{child.pid}.json").write_text(json.dumps({"pid": child.pid, "sessionId": H, "kind": "interactive",
                                                            "cwd": str(tmp_path),
                                                            "procStart": pc.proc_start(child.pid)}))
        assert run("adopt", H[:8]) == 1
        assert "--force" in capsys.readouterr().err and child.poll() is None  # not under a dead SSH link: kept
        assert argv_lines(tmp_path) == [] and conductor_state(tmp_path) is None
    finally:
        child.kill()
        child.wait()


def test_adopt_stop_signals_exactly_the_recorded_process(abox):
    import signal
    import subprocess as sp
    import threading
    import time

    import command_center as cc
    import prompt_center as pc

    child = sp.Popen(["sleep", "30"])
    threading.Thread(target=child.wait, daemon=True).start()  # its parent reaps it, as bash does a hand session
    rec = {"pid": child.pid, "sessionId": H, "procStart": pc.proc_start(child.pid)}
    (abox / f"{child.pid}.json").write_text(json.dumps({**rec, "sessionId": "someone-else"}))
    assert cc._adopt_stop(child.pid, H, signal.SIGTERM) is True and child.poll() is None  # another session's pid
    (abox / f"{child.pid}.json").write_text(json.dumps(rec))
    assert cc._adopt_stop(child.pid, H, signal.SIGTERM) is True
    for _ in range(50):
        if child.poll() is not None:
            break
        time.sleep(0.1)
    assert child.returncode == -signal.SIGTERM


def test_an_adopted_session_with_no_prompt_can_ask(abox, tmp_path, monkeypatch, capsys):
    st = {"sessions": {"adopt/abcd1234": {"ref": "adopt/abcd1234", "adopted": True}}}
    (tmp_path / "tracker" / "conductor.json").write_text(json.dumps(st))
    monkeypatch.setenv("CC_CONDUCTOR", "1")
    monkeypatch.setenv("CC_CONDUCTOR_PROMPT", "adopt/abcd1234")
    assert run("ask", "question", "--text", "which branch?") == 0
    (a,) = pa.open_asks()
    assert (a["prompt"], a["kind"], a["text"]) == ("adopt/abcd1234", "question", "which branch?")
    monkeypatch.setenv("CC_CONDUCTOR_PROMPT", "adopt/ffffffff")
    assert run("ask", "question", "--text", "x") == 2 and "does not track it" in capsys.readouterr().err


# --- CC70: adopt a stuck prompt (on-branch, no live holder) ------------------------------------------------------------

WT = [{"path": "/var/lib/neurogen-worktrees/ops-cc98-land", "branch": "ops-cc98-land"},
      {"path": "/opt/claude-code-hooks-mastery", "branch": "main"}]


def sp(**kw):
    """An on-branch prompt whose hand session is gone; its notes name its worktree."""
    return {"ref": "ops/CC98", "path": "/r/docs/Prompts/ops/Ops-CC98-X.md", "status": "on-branch", "session_id": H,
            "text": "11-28: items 1-4 on branch in /var/lib/neurogen-worktrees/ops-cc98-land; next: land", **kw}


def ses(**kw):
    return {"sid": H, "transcript": True, "cwd": str(pcd.REPO), "has_plan": True, "kind": "interactive", **kw}


def aplan(prompt="default", sessions=None, live=None, worktrees=None, state=None):
    return pcd.adopt_prompt_plan(sp() if prompt == "default" else prompt, [ses()] if sessions is None else sessions,
                                 live or {}, WT if worktrees is None else worktrees, state or {"sessions": {}},
                                 pcd.config(None), T)


def test_adopt_prompt_refuses_a_live_holder_naming_it():
    out = aplan(live={H: {"tty": "pts/3"}})
    assert set(out) == {"refuse"} and "abcd1234" in out["refuse"] and "pts/3" in out["refuse"]


@pytest.mark.parametrize("status", ["pending", "done", "deployed", "on-main", "blocked"])
def test_adopt_prompt_refuses_what_is_not_stuck_on_a_branch(status):
    assert "refuse" in aplan(sp(status=status))


def test_adopt_prompt_refuses_an_unknown_ref_and_one_the_conductor_tracks():
    assert "unknown" in aplan(None)["refuse"]
    tracked = {"sessions": {"ops/CC98": entry("ops/CC98", "s98")}}
    assert "tracks ops/CC98 already" in aplan(state=tracked)["refuse"]


def test_adopt_prompt_resumes_the_last_session_through_cc65_when_its_transcript_is_here():
    out = aplan(sessions=[ses(sid="old-0000", has_plan=False), ses()])
    assert out["how"] == "resume" and [a["do"] for a in out["actions"]] == ["resume"]
    a = out["actions"][0]
    assert a["argv"][1:4] == ["--bg", "--resume", H] and a["adopt"] is True and a["ref"] == "ops/CC98"
    assert a["argv"][-1] == pcd.ADOPTED + NOTE  # adopt_plan's own action, not a copy
    e = out["entry"]
    assert e["adopted"] is True and e["stage"] == "build" and e["retired"] == [H] and e["sid"] is None


def test_adopt_prompt_starts_a_fresh_land_only_session_when_no_transcript_can_be_resumed():
    for sessions in ([], [ses(transcript=False)], [ses(cwd="/opt/neurogenserver")]):
        out = aplan(sessions=sessions)
        assert out["how"] == "fresh", sessions
        a = out["actions"][0]
        assert a["do"] == "launch" and a["adopt"] is True
        assert a["argv"][1:4] == ["--bg", "-n", "cc-ops-CC98"] and a["argv"][7] == "plan"
        text = a["argv"][-1]
        assert text.startswith("run /r/docs/Prompts/ops/Ops-CC98-X.md")
        assert "ops-cc98-land" in text and "/var/lib/neurogen-worktrees/ops-cc98-land" in text
        assert "rebuild nothing" in text and "land" in text
        assert a["env"] == {"CC_CONDUCTOR": "1", "CC_CONDUCTOR_PROMPT": "ops/CC98"}
        e = out["entry"]
        assert e["adopted"] is True and e["stage"] == "plan" and e["retired"] == [] and e["sid"] is None
        assert (out["branch"], out["worktree"]) == ("ops-cc98-land", "/var/lib/neurogen-worktrees/ops-cc98-land")


def test_adopt_prompt_finds_the_worktree_by_its_name_when_the_notes_do_not_say():
    wt = [{"path": "/var/lib/neurogen-worktrees/ops-cc98-something", "branch": "ops-cc98-something"}]
    out = aplan(sp(text=""), sessions=[], worktrees=wt)
    assert out["branch"] == "ops-cc98-something"
    out = aplan(sp(text=""), sessions=[], worktrees=[])
    assert out["branch"] is None and "find its branch and worktree in its notes" in out["actions"][0]["argv"][-1]


def adopt_inp(ref="ops/CC98", prompt=None, **over):
    return inp(adopt={ref: {"prompt": prompt or sp(), "sessions": [], "live": {}, "worktrees": WT}}, **over)


def test_decide_starts_an_adopted_on_branch_ref_and_only_that_one():
    st = {"sessions": {}, "adopt": ["ops/CC98"]}
    out = pcd.decide(st, adopt_inp(status={"ops/CC98": "on-branch", "ops/CC97": "on-branch"}))
    assert launched(out) == ["ops/CC98"]
    assert out["state"]["adopt"] == [] and out["state"]["sessions"]["ops/CC98"]["adopted"] is True
    assert out["adopt"] == [{"ref": "ops/CC98", "verdict": "start", "why": "fresh land-only session"}]
    assert pcd.decide({"sessions": {}}, adopt_inp())["actions"] == []  # not adopted: never started


def test_a_closed_queue_does_not_block_an_adopted_ref_but_still_blocks_the_rest():
    c = pcd.config({"conduct": {"enabled": True, "only": ["none"]}})
    out = pcd.decide({"adopt": ["ops/CC98"]}, adopt_inp(cfg=c, candidates=[cand(1)]))
    assert launched(out) == ["ops/CC98"]


def test_a_full_cap_or_a_stop_keeps_the_adopt_waiting():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9")}, "adopt": ["ops/CC98"]}
    out = pcd.decide(st, adopt_inp(cfg=pcd.config({"conduct": {"enabled": True, "cap": 1}}),
                                   agents=[agent("cc-ops-CC9", "s9")], status={"ops/CC9": "running"}))
    assert launched(out) == [] and out["state"]["adopt"] == ["ops/CC98"]
    assert out["adopt"][0]["verdict"] == "wait" and "cap 1" in out["adopt"][0]["why"]
    out = pcd.decide({"adopt": ["ops/CC98"]}, adopt_inp(pace=95.0))
    assert launched(out) == [] and out["state"]["adopt"] == ["ops/CC98"] and "usage is 95%" in out["adopt"][0]["why"]


def test_an_adopt_refused_at_the_tick_is_dropped_and_said():
    out = pcd.decide({"adopt": ["ops/CC98", "ops/CC77"]}, adopt_inp(prompt=sp(status="done")))
    assert out["actions"] == [] and out["state"]["adopt"] == []
    why = {r["ref"]: r for r in out["adopt"]}
    assert why["ops/CC98"]["verdict"] == "refuse" and why["ops/CC77"]["verdict"] == "refuse"
    assert "unknown" in why["ops/CC77"]["why"]


def test_an_adopted_resume_runs_once_with_no_ask_to_mark(monkeypatch):
    out = pcd.decide({"adopt": ["ops/CC98"]}, inp(adopt={"ops/CC98": {"prompt": sp(), "sessions": [ses()],
                                                                       "live": {}, "worktrees": WT}}))
    assert [a["do"] for a in out["actions"]] == ["resume"]
    calls = []
    monkeypatch.setattr(pa, "mark_applied", lambda *a, **k: pytest.fail("no ask to mark"))
    errs = pcd.apply(out, lambda argv, env: calls.append(argv) or (0, ""), T, lambda r, s: 0)
    assert errs == [] and calls == [out["actions"][0]["argv"]]  # no `claude stop` first: the old session is gone
    assert "adopt ops/CC98" in pcd.command_line(out["actions"][0])
