"""CC131: a stalled build is picked up again by the conductor before any owner card.

12-08: 19 of 36 open asks were the conductor's own "stalled" cards; 11 were sessions still working past the clock,
the rest ended their turn on a handoff, at the context ceiling, or while their own builder ran. Now: working is not
stalled; a real stall is resumed once with a fixed message (claimed for the new id); a context over 250k writes a
handoff and starts fresh; only a second stall files one ``stalled`` card (Adopt / Stop)."""
import json
import os

import prompt_asks as pa
import prompt_conduct as pcd
from test_conduct import NOTE, T, agent, entry, inp

REF, SID = "ops/CC9", "s9"
QUIET = {"cause": "the session ended its turn with no ask", "context": 90_000, "quiet_min": 45.0,
         "in_flight": False, "commit": "abc1234 feat: x", "usage_limit": False}


def facts(**kw):
    return {SID: {**QUIET, **kw}}


def build(**kw):
    return {"sessions": {REF: entry(REF, SID, stage="build", **kw)}}


def tick(st, status="running", agent_status="idle", **over):
    agents = over.pop("agents", [agent("cc-ops-CC9", SID, agent_status)])
    return pcd.decide(st, inp(agents=agents, status={REF: status}, **over))


def dos(out, kind=None):
    return [a for a in out["actions"] if kind is None or a["do"] == kind]


# --- working is not stalled ----------------------------------------------------------------------------------------

def test_busy_past_the_limit_while_the_transcript_moves_files_nothing():
    out = tick(build(at=T - 200 * 60), agent_status="busy", stall_facts=facts(quiet_min=3.0))
    assert out["actions"] == []
    assert out["rows"][0]["state"] == "working" and "still working" in out["rows"][0]["why"]


def test_an_idle_session_with_its_builder_still_in_flight_files_nothing():
    out = tick(build(), stall_facts=facts(in_flight=True))
    assert out["actions"] == [] and "still working" in out["rows"][0]["why"]


def test_a_turn_that_just_ended_waits_for_the_quiet_minutes():
    out = tick(build(), stall_facts=facts(quiet_min=5.0))
    assert out["actions"] == []


def test_a_weekly_usage_limit_waits_while_the_pace_stops_starts():
    out = tick(build(), stall_facts=facts(usage_limit=True), pace=97.0)
    assert out["actions"] == [] and "usage limit" in out["rows"][0]["why"]


# --- first stall: one resume, no ask -------------------------------------------------------------------------------

def test_a_first_stall_resumes_once_with_the_fixed_message_and_files_no_ask():
    out = tick(build(), stall_facts=facts())
    assert dos(out, "ask") == []
    (a,) = dos(out, "resume")
    assert a["stop"] == SID and a.get("ask_id") is None and a.get("recover")
    assert a["argv"][1:4] == ["--bg", "--resume", SID]
    assert a["argv"][a["argv"].index("--model") + 1] == "claude-opus-5-5"
    assert a["argv"][-1] == pcd.RECOVER + NOTE
    e = out["state"]["sessions"][REF]
    assert (e["state"], e["recovered"], e["retired"], e["sid"]) == ("working", 1, [SID], None)
    assert e["recovery"]["cause"] == QUIET["cause"] and e["recovery"]["from"] == SID


def test_busy_and_quiet_past_the_limit_is_a_stall_with_its_cause():
    out = tick(build(at=T - 200 * 60), agent_status="busy", stall_facts=facts(quiet_min=40.0))
    (a,) = dos(out, "resume")
    assert "busy 200 min" in out["state"]["sessions"][REF]["recovery"]["cause"]


def test_the_claim_follows_the_new_id_and_the_log_names_ref_cause_and_ids():
    out = tick(build(), stall_facts=facts())
    again = tick(out["state"], agent_status="busy", agents=[agent("cc-ops-CC9", "s10", "busy", started=T + 10)],
                 holder={REF: SID}, live={"s10"}, now=T + 120)
    assert [(a["do"], a.get("sid")) for a in again["actions"]] == [("claim", "s10")]
    (line,) = again["recovered"]
    assert line.startswith(f"Recovered {REF}: ") and QUIET["cause"] in line
    assert "resumed once as s10 (was s9)" in line
    third = tick(again["state"], agent_status="busy", agents=[agent("cc-ops-CC9", "s10", "busy", started=T + 10)],
                 holder={REF: "s10"}, live={"s10"}, now=T + 240)
    assert third.get("recovered", []) == []  # said once


def test_at_most_recover_max_recoveries_start_in_one_tick():
    refs = [f"ops/CC{n}" for n in (1, 2, 3)]
    st = {"sessions": {r: entry(r, f"s{r[-1]}", stage="build") for r in refs}}
    agents = [agent(pcd.session_name(r), f"s{r[-1]}", "idle") for r in refs]
    out = pcd.decide(st, inp(agents=agents, status={r: "running" for r in refs},
                             stall_facts={f"s{r[-1]}": dict(QUIET) for r in refs}))
    assert len(dos(out, "resume")) == 2
    waits = [r for r in out["rows"] if r["state"] == "queued"]
    assert len(waits) == 1 and "recover" in waits[0]["why"]


def test_a_session_with_an_open_ask_of_its_own_is_left_alone():
    own = {"id": "q1", "at": "2026-10-30T15:59:30+00:00", "prompt": REF, "session_id": SID, "kind": "question",
           "text": "which probe?", "answer_kind": None, "applied_at": None}
    out = tick(build(at=T - 600), asks=[own], stall_facts=facts())
    assert out["actions"] == [] and out["rows"][0]["state"] == "waiting_owner"


def test_a_build_that_gave_its_prompt_back_is_parked_with_no_card():
    out = tick(build(), status="pending", stall_facts=facts())
    assert [a["do"] for a in out["actions"]] == ["park"]
    e = out["state"]["sessions"][REF]
    assert e["state"] == "parked" and "pending" in e["why"]


# --- second stall: one card ----------------------------------------------------------------------------------------

def test_a_second_stall_files_one_stalled_card_with_cause_and_commit():
    st = build(recovered=1, recovery={"cause": "x", "at": T - 3600, "from": "s8"})
    out = tick(st, stall_facts=facts())
    assert dos(out, "resume") == []
    (a,) = dos(out, "ask")
    assert a["kind"] == "stalled" and a["cause"] == QUIET["cause"] and a["commit"] == QUIET["commit"]
    assert a["text"].startswith("stalled: " + QUIET["cause"]) and "abc1234" in a["text"]
    assert "Adopt or Stop?" in a["text"]
    assert out["state"]["sessions"][REF]["state"] == "waiting_owner"
    row = {"id": "k1", "at": "2026-10-30T16:00:30+00:00", "prompt": REF, "session_id": SID, "kind": "stalled",
           "text": a["text"], "answer_kind": None, "applied_at": None}
    assert dos(tick(out["state"], asks=[row], stall_facts=facts(), now=T + 120), "ask") == []  # once


def test_adopt_on_the_stalled_card_resumes_and_the_owner_resets_the_count():
    st = build(state="waiting_owner", recovered=1)
    row = {"id": "k1", "at": "2026-10-30T15:59:00+00:00", "prompt": REF, "session_id": SID, "kind": "stalled",
           "text": "stalled: x", "answer": "", "answer_kind": "approve",
           "answered_at": "2026-10-30T15:59:30+00:00", "applied_at": None}
    out = tick(st, asks=[row], stall_facts=facts())
    (a,) = dos(out, "resume")
    assert a["ask_id"] == "k1" and out["state"]["sessions"][REF]["recovered"] == 0


def test_stop_on_the_stalled_card_parks():
    st = build(state="waiting_owner", recovered=1)
    row = {"id": "k1", "at": "2026-10-30T15:59:00+00:00", "prompt": REF, "session_id": SID, "kind": "stalled",
           "text": "stalled: x", "answer": "", "answer_kind": "hold",
           "answered_at": "2026-10-30T15:59:30+00:00", "applied_at": None}
    out = tick(st, asks=[row], stall_facts=facts())
    assert [a["do"] for a in out["actions"]] == ["park"]


def test_a_stalled_card_closes_itself_on_a_finished_prompt():
    assert pcd.closable({"kind": "stalled", "text": "stalled: x"}, "done")


# --- context over 250k: handoff, then a fresh session ---------------------------------------------------------------

def test_a_large_context_writes_a_handoff_then_a_fresh_session_starts():
    plan = {"id": "p1", "at": "2026-10-30T15:00:00+00:00", "prompt": REF, "session_id": "s8", "kind": "plan",
            "file": "/p/plan-s8.md", "answer": "", "answer_kind": "approve", "answered_at": "2026-10-30T15:01:00+00:00",
            "applied_at": "2026-10-30T15:01:30+00:00"}
    st = build(path="/r/docs/Prompts/ops/Ops-CC9-X.md", at=T - 4000)
    out = tick(st, asks=[plan], stall_facts=facts(context=262_600))
    (a,) = dos(out, "resume")
    assert a["argv"][-1].startswith(pcd.HANDOFF_TEXT.split("{")[0])
    assert "/var/tmp/cc-handoff-ops-CC9.md" in a["argv"][-1]
    e = out["state"]["sessions"][REF]
    assert e["recovered"] == 1 and e["handoff"]["at"] == T
    # the handoff turn ends: the conductor stops it and launches a fresh build session
    again = tick(out["state"], agents=[agent("cc-ops-CC9", "s10", "idle", started=T + 10)],
                 holder={REF: "s10"}, live={"s10"}, asks=[plan], now=T + 600,
                 stall_facts={"s10": {**QUIET, "context": 30_000}})
    kinds = [x["do"] for x in again["actions"]]
    assert kinds == ["stop", "launch"] and dos(again, "ask") == []
    launch = dos(again, "launch")[0]
    argv = launch["argv"]
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5" and "--resume" not in argv
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk" and ["--effort", "medium"] == argv[6:8]
    assert argv[-1].startswith("run /r/docs/Prompts/ops/Ops-CC9-X.md")
    assert "/var/tmp/cc-handoff-ops-CC9.md" in argv[-1] and "/p/plan-s8.md" in argv[-1]
    e2 = again["state"]["sessions"][REF]
    assert e2["sid"] is None and "s10" in e2["retired"] and e2.get("handoff") is None and e2["recovered"] == 1


def test_a_handoff_turn_that_runs_past_its_minutes_is_replaced_too():
    st = build(recovered=1, handoff={"at": T - 25 * 60}, path="/r/x.md")
    st["sessions"][REF]["sid"] = "s10"
    out = tick(st, agents=[agent("cc-ops-CC9", "s10", "busy")], stall_facts={"s10": {**QUIET, "quiet_min": 1.0}})
    assert [x["do"] for x in out["actions"]] == ["stop", "launch"]


# --- the old "stalled: …" cards go through the same path -----------------------------------------------------------

def test_an_old_conductor_stalled_card_is_closed_and_the_entry_rechecked():
    old = {"id": "o1", "at": "2026-10-30T15:59:30+00:00", "prompt": REF, "session_id": SID, "kind": "question",
           "text": "stalled: cause not known; build turn busy 180 min (limit 180 min). Retry or park?",
           "answer_kind": None, "applied_at": None}
    st = build(state="waiting_owner", stalled=True, at=T - 600)
    out = tick(st, asks=[old], agent_status="busy", stall_facts=facts(quiet_min=2.0))
    (c,) = dos(out, "close")
    assert c["ask_id"] == "o1" and "CC131" in c["why"]
    assert dos(out, "resume") == [] and out["state"]["sessions"][REF]["state"] == "working"
    quiet = tick(st, asks=[old], stall_facts=facts())
    assert [a["do"] for a in quiet["actions"]] == ["close", "resume"]


def test_a_waiting_on_dialog_card_is_not_closed():
    wait = {"id": "w1", "at": "2026-10-30T15:59:30+00:00", "prompt": REF, "session_id": SID, "kind": "question",
            "text": "the session is waiting on permission prompt: answer it here", "answer_kind": None,
            "applied_at": None}
    out = tick(build(state="waiting_owner"), asks=[wait], stall_facts=facts())
    assert out["actions"] == []


# --- the store and the facts -------------------------------------------------------------------------------------

def test_the_store_takes_a_stalled_card_with_its_cause_and_commit(tracker_env):
    row = pa.add(REF, SID, "stalled", text="stalled: c; Adopt or Stop?", now=T, cause="c", commit="abc x")
    assert (row["kind"], row["cause"], row["commit"]) == ("stalled", "c", "abc x")
    assert pa.load()[0]["cause"] == "c"


def test_apply_writes_the_stalled_card_with_its_fields(tracker_env):
    out = {"state": {"sessions": {}}, "actions": [{"do": "ask", "ref": REF, "sid": SID, "kind": "stalled",
                                                   "text": "stalled: c; Adopt or Stop?", "cause": "c",
                                                   "commit": "abc x"}]}
    assert pcd.apply(out, lambda argv, env: (0, ""), T, lambda r, s: 0) == []
    (row,) = pa.load()
    assert (row["kind"], row["cause"], row["commit"]) == ("stalled", "c", "abc x")


def test_a_failed_handoff_resume_files_no_card(tracker_env):
    out = {"state": {"sessions": {REF: {"state": "working"}}},
           "actions": [{"do": "resume", "ref": REF, "ask_id": None, "stop": None, "recover": True, "handoff": True,
                        "argv": ["claude", "--bg"]}]}
    errors = pcd.apply(out, lambda argv, env: (1, "boom"), T, lambda r, s: 0)
    assert errors and pa.load() == []


def write_transcript(tmp_path, sid, rows, age_min):
    d = tmp_path / "proj"
    d.mkdir(exist_ok=True)
    p = d / f"{sid}.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    t = T - age_min * 60
    os.utime(p, (t, t))
    return p


def usage(n):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}],
                                             "usage": {"input_tokens": 2, "cache_read_input_tokens": n - 2,
                                                       "cache_creation_input_tokens": 0}}}


def test_stall_facts_reads_context_quiet_minutes_and_a_usage_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(pcd, "PROJECTS", tmp_path)
    monkeypatch.setattr(pcd, "JOBS_DIR", tmp_path / "jobs")
    write_transcript(tmp_path, "sid-a", [usage(100_000), usage(262_600)], age_min=30)
    f = pcd.stall_facts("sid-a", now=T)
    assert f["context"] == 262_600 and 29 < f["quiet_min"] < 31 and f["usage_limit"] is False
    assert f["cause"] == pcd.NOT_KNOWN
    limit = {"type": "assistant", "message": {"model": "<synthetic>", "content": [
        {"type": "text", "text": "You've hit your weekly limit · resets 3am"}]}}
    write_transcript(tmp_path, "sid-b", [usage(50_000), limit], age_min=60)
    g = pcd.stall_facts("sid-b", now=T)
    assert g["usage_limit"] is True and g["context"] == 50_000


def test_stall_facts_skips_a_fresh_transcript_and_reads_only_the_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(pcd, "PROJECTS", tmp_path)
    monkeypatch.setattr(pcd, "JOBS_DIR", tmp_path / "jobs")
    write_transcript(tmp_path, "sid-c", [usage(200_000)], age_min=2)
    f = pcd.stall_facts("sid-c", now=T)
    assert f["quiet_min"] < 3 and f["context"] == 0  # working: not read
    rows = [{"type": "assistant", "message": {"content": "x" * 500}}] * 50 + [usage(70_000)]
    write_transcript(tmp_path, "sid-d", rows, age_min=30)
    assert pcd.stall_facts("sid-d", now=T, tail=4000)["context"] == 70_000  # the cut first line is dropped


def test_a_failed_fresh_launch_keeps_the_entry_and_asks(tracker_env):
    out = {"state": {"sessions": {REF: {"state": "working"}}},
           "actions": [{"do": "launch", "ref": REF, "fresh": True, "argv": ["claude", "--bg"], "env": {}}]}
    errors = pcd.apply(out, lambda argv, env: (1, "boom"), T, lambda r, s: 0)
    assert errors and out["state"]["sessions"][REF]["state"] == "waiting_owner"
    (row,) = pa.load()
    assert row["kind"] == "question" and row["text"].startswith("fresh session failed (exit 1)")
    assert pcd._conductor_card(row)  # CC123 closes it once the prompt is finished


def test_stall_facts_with_no_transcript_reads_as_quiet():
    f = pcd.stall_facts(None, now=T)
    assert f["context"] == 0 and f["quiet_min"] >= 10_000 and f["in_flight"] is False
