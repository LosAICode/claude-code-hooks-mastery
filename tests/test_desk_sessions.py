"""CC87: ``board.json`` lists every session (``sessions``, top level) with its group, its reason and its last activity.

Pure tests over ``command_center.desk_session_rows`` and ``prompt_desk.doc``; two CLI ticks reuse CC60's box. Fixed clock."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json
from datetime import datetime

import pytest

import command_center as cc
import prompt_asks as pa
import prompt_conduct as pcd
import prompt_desk as pdesk
import prompt_sync as ps
from test_command_center_cc9 import box, fakebin, run  # noqa: F401
from test_conduct import T, agent, cbox, entry, set_agents  # noqa: F401
from test_prompt_desk import desk_config

INPUT = "Claude is waiting for your input"
PERMISSION = "Claude needs your permission to use Bash"
FIELDS = {"sid", "sid_full", "origin", "ref", "title", "group", "why", "stage", "tty", "process", "mem_mb", "started",
          "last_seen", "last_tool", "last_text", "cwd", "branch", "last_commit", "watch",
          "model", "effort", "effort_off"}  # CC133
GROUPS = ("working", "waits_for_you", "stalled", "idle", "parked")


def iso(t):
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def sid(n):
    return f"{n:08x}-1111-2222-3333-444444444444"


def row(n, kind="background", name=None, **kw):
    """One row of ``claude agents --json``."""
    return {"sessionId": sid(n), "kind": kind, "name": name or f"s{n}", "cwd": "/opt/x",
            "startedAt": (T - 3600) * 1000, **kw}


def con(n, ref, state="waiting_owner", stage="build", **kw):
    return {ref: {"sid": sid(n), "name": "cc-" + ref.replace("/", "-"), "retired": [], "stage": stage, "state": state,
                  "stage_at": T - 600, **kw}}


def tracker(n, state="working", reason=None, **kw):
    return {"session_id": sid(n), "state": state, "waiting_reason": reason, "started": iso(T - 3600),
            "last_seen": iso(T - 60), "task": "do the thing", **kw}


def ask(n, ref, kind="question", text="", **kw):
    return {"id": f"a{n}", "session_id": sid(n), "prompt": ref, "kind": kind, "text": text, "answer_kind": None, **kw}


def build(agents=(), conductor=None, trackers=(), asks=(), background=None, activity=None, mem=None, live=None,
          **kw):
    return cc.desk_session_rows(conductor or {}, list(trackers), live or {}, {}, T, {}, {}, background or {},
                           agents=list(agents), asks=list(asks), titles={}, activity=activity or {}, mem=mem or {},
                           **kw)


def only(**kw):
    got = build(**kw)["rows"]
    assert len(got) == 1
    return got[0]


def test_every_agent_is_in_exactly_one_row():
    agents = [row(1, state="blocked", status="waiting", pid=11), row(2, state="blocked"),
              row(3, kind="interactive", status="busy", pid=13), row(4, name="cc-sync-7", state="working", pid=14),
              row(5, state="done"), row(6, state="stopped"), row(7, state="done", name="cc-ops-CC7")]
    conductor = {**con(1, "ops/CC1", stage="plan"), **con(7, "ops/CC7"), **con(8, "ops/CC8")}
    got = build(agents, conductor, live={sid(3): {"tty": "pts/3", "name": "x"}}, mem={sid(3): 290})
    by = {r["sid_full"]: r for r in got["rows"]}
    assert sorted(r["sid_full"] for r in got["rows"]) == [sid(n) for n in (1, 2, 3, 4, 7, 8)]  # 5, 6: ended, not ours
    assert all(set(r) == FIELDS and r["group"] in GROUPS and r["why"] for r in got["rows"])
    assert {n: by[sid(n)]["origin"] for n in (1, 2, 3, 4, 7, 8)} == {
        1: "conductor", 2: "hand", 3: "hand", 4: "sync", 7: "conductor", 8: "conductor"}
    assert {n: by[sid(n)]["process"] for n in (1, 2, 3, 8)} == {1: True, 2: False, 3: True, 8: False}
    assert (by[sid(3)]["tty"], by[sid(3)]["mem_mb"], by[sid(3)]["sid"]) == ("pts/3", 290, sid(3)[:8])
    assert by[sid(8)]["ref"] == "ops/CC8"
    assert set(got["counts"]) == {*GROUPS, "total"}
    assert got["counts"]["total"] == len(got["rows"]) == sum(got["counts"][g] for g in GROUPS)


def test_watch_says_whether_the_session_has_a_feed_file(monkeypatch, tmp_path):
    """CC138: ``watch`` is true when ``<watch dir>/<sid8>.json`` exists (``cc watch`` and the desk can show it)."""
    monkeypatch.setenv("CC_WATCH_DIR", str(tmp_path))
    (tmp_path / f"{sid(1)[:8]}.json").write_text("{}")
    by = {r["sid_full"]: r for r in build([row(1, pid=1), row(2, pid=2)])["rows"]}
    assert (by[sid(1)]["watch"], by[sid(2)]["watch"]) == (True, False)


def test_a_resumed_copy_found_by_name_is_the_conductors_one_row():
    e = con(1, "ops/CC1", state="working")
    e["ops/CC1"].update(sid=None, retired=[sid(1)])
    got = build([row(2, name="cc-ops-CC1", status="busy", state="working", pid=5)], e)["rows"]
    assert [(r["sid_full"], r["origin"], r["ref"]) for r in got] == [(sid(2), "conductor", "ops/CC1")]


@pytest.mark.parametrize("kw,group,word", [
    (dict(agents=[row(1, state="blocked", status="waiting", waitingFor="permission prompt", pid=1)]),
     "waits_for_you", "permission prompt"),
    (dict(agents=[row(1, state="blocked", status="waiting", pid=1)], conductor=con(1, "ops/CC1", stage="plan"),
          asks=[ask(1, "ops/CC1", "plan")]), "waits_for_you", "plan"),
    (dict(conductor=con(1, "ops/CC1"), asks=[ask(9, "ops/CC1", "cost", "5 credits")]), "waits_for_you", "cost"),
    (dict(agents=[row(1, state="blocked")], conductor=con(1, "ops/CC1"),
          asks=[ask(1, "ops/CC1", text="stalled: the session ended its turn with no ask")]), "stalled", "ended its turn"),
    (dict(agents=[row(1, state="blocked")]), "stalled", "process"),
    (dict(agents=[row(1, kind="interactive", status="idle", pid=1)], trackers=[tracker(1, "waiting_on_owner", INPUT)]),
     "idle", "nothing"),
    (dict(conductor=con(1, "ops/CC1", state="parked")), "parked", "Parked"),
    (dict(agents=[row(1, kind="interactive", status="idle", pid=1)], trackers=[tracker(1, "waiting_on_owner", INPUT)],
          background={sid(1): "sandbox tests"}), "working", "sandbox tests"),
    (dict(agents=[row(1, kind="interactive", status="busy", pid=1)]), "working", "turn"),
    # no status in the agents list: the tracker decides
    (dict(agents=[row(1, kind="interactive", pid=1)], trackers=[tracker(1, "waiting_on_owner", PERMISSION)]),
     "waits_for_you", "permission"),
    (dict(agents=[row(1, kind="interactive", pid=1)], trackers=[tracker(1)]), "working", "turn"),
    # launched a moment ago, not yet in the agents list
    (dict(conductor=con(1, "ops/CC1", state="working", stage_at=T - 20)), "working", "starting"),
    (dict(conductor=con(1, "ops/CC1", state="working", stage_at=T - 4000)), "stalled", "process"),
    # an answered ask asks nothing
    (dict(agents=[row(1, status="busy", pid=1)], conductor=con(1, "ops/CC1", state="working"),
          asks=[ask(1, "ops/CC1", "plan", answer_kind="approve")]), "working", "turn"),
])
def test_group_per_state(kw, group, word):
    r = only(**kw)
    assert r["group"] == group and word in r["why"]


def test_more_than_twenty_rows_are_all_listed():
    got = build([row(n, state="blocked") for n in range(1, 151)])
    assert len(got["rows"]) == 150 == got["counts"]["total"]
    doc = pdesk.doc(T, {}, {}, [], None, got)
    assert len(doc["sessions"]["rows"]) == 150


def test_texts_are_redacted_and_cut():
    key = "sk-ant-" + "a1" * 20
    act = {sid(1): {"last_text": f"{key} " + "x" * 900 + " the question?", "last_tool": f"Read: {key}",
                    "last_seen": iso(T - 5), "branch": "b", "cwd": "/w"}}
    r = only(agents=[row(1, kind="interactive", status="idle", pid=1)], activity=act,
             trackers=[tracker(1, task=f"use {key}")])
    assert key not in json.dumps(r) and len(r["last_text"]) <= 600 and r["last_text"].endswith("the question?")
    # the key straddles the cut: redacted first, so no half of it survives
    act[sid(1)]["last_text"] = key + "y" * 580
    assert "a1a1" not in only(agents=[row(1, status="idle", pid=1)], activity=act)["last_text"]


def test_the_tracker_record_wins_and_the_transcript_fills_the_rest():
    act = {sid(1): {"last_text": "hi", "last_tool": "Edit: a.py", "last_seen": iso(T - 900), "branch": "main",
                    "cwd": "/w"}}
    r = only(agents=[row(1, pid=1, status="idle")], activity=act,
             trackers=[tracker(1, last_tool="Bash: Run tests", branch="ops-x", last_commit="abc123 fix")])
    assert (r["last_tool"], r["branch"], r["last_commit"], r["last_seen"]) == (
        "Bash: Run tests", "ops-x", "abc123 fix", iso(T - 60))
    r = only(agents=[row(1, pid=1, status="idle")], activity=act)
    assert (r["last_tool"], r["branch"], r["last_seen"], r["last_text"]) == ("Edit: a.py", "main", iso(T - 900), "hi")


def test_tail_activity_gives_the_tools_description_never_its_command(tmp_path):
    def line(content, **kw):
        return json.dumps({"type": "assistant", "timestamp": "2026-10-30T19:00:00.000Z", "gitBranch": "ops-x",
                           "cwd": "/w", "message": {"content": content}, **kw})
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join([
        line([{"type": "text", "text": "Running the tests."}]),
        line([{"type": "tool_use", "name": "Bash",
               "input": {"command": "PASSWORD=hunter2 ./go", "description": "Run the tests"}}]),
        line([{"type": "text", "text": "subagent"}, {"type": "tool_use", "name": "Read", "input": {}}],
             isSidechain=True),
        "{not json"]))
    got = ps.tail_activity(str(path))
    assert got == {"last_text": "Running the tests.", "last_tool": "Bash: Run the tests",
                   "last_seen": iso(datetime.fromisoformat("2026-10-30T19:00:00+00:00").timestamp()),
                   "branch": "ops-x", "cwd": "/w", "model": "", "effort": ""}
    assert ps.last_text(str(path)) == "Running the tests."
    assert ps.tail_activity(str(tmp_path / "none")) == {}


def test_tail_activity_gives_the_last_main_lines_model_and_effort(tmp_path):  # CC133
    def line(model, effort=None, **kw):
        row = {"type": "assistant", "timestamp": "2026-10-30T19:00:00.000Z",
               "message": {"model": model, "content": [{"type": "text", "text": "x"}]}, **kw}
        return json.dumps({**row, "effort": effort} if effort else row)
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join([line("claude-fable-5-1", "low"), line("claude-opus-5-5", "high"),
                               line("claude-sonnet-4-6", "low", isSidechain=True)]))
    got = ps.tail_activity(str(path))
    assert (got["model"], got["effort"]) == ("claude-opus-5-5", "high")
    path.write_text(line("claude-opus-5-5"))  # a line without effort: the model alone
    assert (ps.tail_activity(str(path))["model"], ps.tail_activity(str(path))["effort"]) == ("claude-opus-5-5", "")


OPUS_AT = {"high": {"model": "claude-opus-5-5", "effort": "high"}, "medium": {"model": "claude-opus-5-5",
                                                                             "effort": "medium"}}


def test_a_conductor_build_at_another_effort_is_marked():  # CC133
    r = only(agents=[row(1, status="busy", pid=1)], conductor=con(1, "ops/CC1", state="working"),
             activity={sid(1): OPUS_AT["high"]})
    assert (r["model"], r["effort"], r["effort_off"]) == ("claude-opus-5-5", "high", True)
    assert r["why"].endswith(" ⚠ build at high (rule: medium)")
    r = only(agents=[row(1, status="busy", pid=1)], conductor=con(1, "ops/CC1", state="working"),
             activity={sid(1): OPUS_AT["high"]}, build_effort="high")  # the configured rule wins
    assert r["effort_off"] is False and "⚠" not in r["why"]


@pytest.mark.parametrize("kw", [
    dict(conductor=con(1, "ops/CC1", state="working"), activity={sid(1): OPUS_AT["medium"]}),  # at the rule
    dict(conductor=con(1, "ops/CC1", state="working", stage="plan"), activity={sid(1): OPUS_AT["high"]}),  # a plan
    dict(activity={sid(1): OPUS_AT["high"]}),  # a hand session
    dict(conductor=con(1, "ops/CC1", state="working"), activity={}),  # effort unknown
])
def test_no_mark_at_the_rule_in_a_plan_on_a_hand_session_or_unknown(kw):  # CC133
    r = only(agents=[row(1, status="busy", pid=1)], **kw)
    assert r["effort_off"] is False and "⚠ build" not in r["why"]
    assert r["effort"] == (kw["activity"].get(sid(1)) or {}).get("effort", "")


def test_board_hash_ignores_sessions(cbox, tmp_path, monkeypatch):
    """The tick's ``board`` is the same, hash included, whether the block is built or not: it is beside the board."""
    _, desk = desk_config(tmp_path, cap=0)
    set_agents(tmp_path, [agent("by-hand", sid(1), "busy")])
    assert run("conduct") == 0
    one = json.loads((desk / "board.json").read_text())
    assert [r["sid_full"] for r in one["sessions"]["rows"]] == [sid(1)]
    monkeypatch.setattr(cc, "sessions_block", lambda *a, **k: None)
    assert run("conduct") == 0
    two = json.loads((desk / "board.json").read_text())
    assert two["sessions"] is None and "sessions" not in one["board"]
    assert ps.board_hash(one["board"]) == ps.board_hash(two["board"])


def test_a_failing_block_never_stops_the_write(cbox, tmp_path, monkeypatch, capsys):
    _, desk = desk_config(tmp_path, cap=0)

    def boom(*a, **k):
        raise KeyError("x")

    monkeypatch.setattr(cc, "desk_session_rows", boom)
    assert run("conduct") == 0
    assert "sessions unreadable (KeyError)" in capsys.readouterr().out
    doc = json.loads((desk / "board.json").read_text())
    assert doc["sessions"] is None and doc["board"]


def test_an_ask_made_by_this_tick_is_already_counted(cbox, tmp_path):
    _, desk = desk_config(tmp_path, cap=0)
    # CC131: a second stall (the first was resumed once) is what files a card now
    pcd.save_state({"sessions": {"ops/CC99": {**entry("ops/CC99", sid(1), state="working", at=T - 4000),
                                              "recovered": 1}}})
    set_agents(tmp_path, [agent("cc-ops-CC99", sid(1), "idle")])
    assert run("conduct") == 0
    assert [a["prompt"] for a in pa.load()] == ["ops/CC99"]
    (r,) = json.loads((desk / "board.json").read_text())["sessions"]["rows"]
    assert (r["group"], r["origin"], r["ref"]) == ("stalled", "conductor", "ops/CC99")


@pytest.mark.parametrize("char", ["x", "é", "\n"])
def test_file_stays_under_700_kb_with_200_sessions(tmp_path, char):
    agents = [row(n, state="blocked") for n in range(1, 201)]
    act = {sid(n): {"last_text": char * 900 + "?"} for n in range(1, 201)}
    board = {"cards": [{"text": "b" * 200_000}]}
    doc = pdesk.doc(T, board, {}, [], None, build(agents, activity=act))
    path = pdesk.write_board(tmp_path, doc)
    assert path.stat().st_size < 700_000
    assert len(doc["sessions"]["rows"]) == 200 and doc["board"] == board
    assert all(r["last_text"].endswith("?") for r in doc["sessions"]["rows"])
