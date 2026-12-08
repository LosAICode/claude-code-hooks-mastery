"""CC124: a listed background session whose prompt is finished (done, deployed, superseded, skipped) is stopped by the
tick and by ``cc asks --close-finished``. It maps to a prompt by exact session id, else by its ``cc-<module>-<ID>``
name, else by an intent that is exactly ``run <prompt path>``. Nothing real runs: ``job`` is injected, ``run`` is a
recorder, and the CLI's ``claude`` is the CC60 fake (its argv log proves it is the one that ran)."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json

import pytest

import command_center as cc
import prompt_asks as pa
import prompt_conduct as pcd
from test_command_center_cc9 import box, fakebin, run, write_prompt  # noqa: F401
from test_conduct import FAKE_CLAUDE, agent, entry, inp

SID = "c1240000-0000-4000-8000-000000000001"  # cannot exist: end_leftovers finds no process
SID2 = "c1240000-0000-4000-8000-000000000002"


def prompt(ref="ops/CC9", status="done", sids=(), file="Ops-CC9-X.md"):
    return {"ref": ref, "status": status, "sids": list(sids), "file": file}


def row(sid=SID, name="free-name", status="idle", **kw):
    return agent(name, sid, status, **kw)


def ask(kind, prompt_="ops/CC9", answer_kind=None):
    return {"id": "a1", "prompt": prompt_, "kind": kind, "answer_kind": answer_kind}


def found(agents, prompts, asks=(), own=None, jobs=None):
    return pcd.finished_jobs(agents, prompts, list(asks), own, lambda sid: (jobs or {}).get(sid, {}))


# --- finished_jobs: the mapping ---------------------------------------------------------------------------------------

def test_maps_by_full_sid_in_session_id_and_in_previous_sessions():
    assert found([row()], [prompt(sids=[SID])]) == [(SID, "ops/CC9", "done", "session_id")]
    assert found([row()], [prompt(sids=[SID2, SID], status="deployed")]) == [(SID, "ops/CC9", "deployed", "session_id")]


def test_maps_by_name_exactly_and_with_a_suffix_on_the_longest_name():
    assert found([row(name="cc-ops-CC9")], [prompt()]) == [(SID, "ops/CC9", "done", "name")]
    got = found([row(name="cc-ux-ux10c-registry-header")],
                [prompt("ux/UX10", "done", file="Ux-UX10-X.md"), prompt("ux/UX10c", "skipped", file="Ux-UX10c-X.md")])
    assert got == [(SID, "ux/UX10c", "skipped", "name")]


def test_cc91_never_maps_to_cc9():
    assert found([row(name="cc-ops-CC91")], [prompt()]) == []
    assert found([row(name="cc-ops-CC91")], [prompt(), prompt("ops/CC91", "running", file="Ops-CC91-X.md")]) == []


def test_maps_by_intent_only_when_it_is_exactly_run_the_prompt_file():
    jobs = {SID: {"intent": "run /elsewhere/Pending/Ops-CC9-X.md"}}
    assert found([row()], [prompt()], jobs=jobs) == [(SID, "ops/CC9", "done", "intent")]
    jobs = {SID: {"intent": "run /r/docs/Prompts/ops/Ops-CC9-X.md and then land it"}}
    assert found([row()], [prompt()], jobs=jobs) == []
    assert found([row()], [prompt()], jobs={SID: {"intent": "run /r/Ops-CC99-X.md"}}) == []


# --- finished_jobs: what is never stopped -----------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["on-main", "blocked", "running", "pending"])
def test_an_unfinished_prompt_keeps_its_session(status):
    assert found([row()], [prompt(status=status, sids=[SID])]) == []


@pytest.mark.parametrize("rw, own", [
    (row(status="busy"), None),
    (row(), SID),
    (row(kind="interactive"), None),
    (row(pid=None, state="stopped"), None),
    (row(pid=None, state="done"), None),
])
def test_busy_own_interactive_and_unlisted_rows_are_skipped(rw, own):
    assert found([rw], [prompt(sids=[SID])], own=own) == []


def test_a_listed_row_with_no_pid_but_working_or_blocked_counts():
    assert found([row(pid=None, state="blocked")], [prompt(sids=[SID])]) == [(SID, "ops/CC9", "done", "session_id")]


def test_an_open_review_or_cost_card_keeps_the_session_and_an_answered_one_does_not():
    assert found([row()], [prompt(sids=[SID])], [ask("review")]) == []
    assert found([row()], [prompt(sids=[SID])], [ask("cost")]) == []
    assert found([row()], [prompt(sids=[SID])], [ask("cost", answer_kind="approve")]) == [
        (SID, "ops/CC9", "done", "session_id")]
    assert found([row()], [prompt(sids=[SID])], [ask("review", prompt_="ops/CC8")]) == [
        (SID, "ops/CC9", "done", "session_id")]


def test_no_prompt_mapped_is_skipped():
    assert found([row()], [prompt(sids=[SID2])]) == []


def test_a_sid_that_a_running_prompt_holds_now_is_kept():
    prompts = [prompt(sids=[SID, SID2]), prompt("ops/CC10", "running", sids=[SID], file="Ops-CC10-X.md")]
    assert found([row()], prompts) == []


def test_work_in_flight_keeps_the_session():
    assert found([row()], [prompt(sids=[SID])], jobs={SID: {"inFlight": {"tasks": 1}}}) == []
    assert found([row()], [prompt(sids=[SID])], jobs={SID: {"inFlight": {"queued": [1]}}}) == []
    assert found([row()], [prompt(sids=[SID])], jobs={SID: {"inFlight": {"tasks": 0}, "tempo": "blocked"}}) == [
        (SID, "ops/CC9", "done", "session_id")]


def test_job_state_reads_the_job_file_and_is_empty_when_unreadable(tmp_path):
    (tmp_path / "c1240000").mkdir()
    (tmp_path / "c1240000" / "state.json").write_text(json.dumps({"intent": "run x"}))
    assert pcd.job_state(SID, tmp_path) == {"intent": "run x"}
    assert pcd.job_state("d1240000-x", tmp_path) == {}
    (tmp_path / "c1240000" / "state.json").write_text("[1]")
    assert pcd.job_state(SID, tmp_path) == {}


# --- decide: parked entries on finished prompts are dropped -----------------------------------------------------------

def test_a_parked_entry_on_a_done_prompt_is_dropped_without_a_stop():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", state="parked")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={"ops/CC9": "done"}))
    assert out["state"]["sessions"] == {}
    assert [a for a in out["actions"] if a["do"] == "stop"] == []
    assert [r["state"] for r in out["rows"]] == ["finished (done)"]


def test_a_parked_entry_on_an_on_main_prompt_stays():
    st = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", state="parked")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={"ops/CC9": "on-main"}))
    assert out["state"]["sessions"]["ops/CC9"]["state"] == "parked"
    assert [r["state"] for r in out["rows"]] == ["parked"]


# --- stop_finished ----------------------------------------------------------------------------------------------------

JOBS = [(SID, "ops/CC9", "done", "name"), (SID2, "ops/CC8", "deployed", "session_id")]


def recorder(rc=0, text="stopped"):
    calls = []

    def run_(argv, env):
        calls.append(argv)
        return rc, text
    return calls, run_


def test_stop_finished_dry_runs_nothing(monkeypatch):
    monkeypatch.setattr(pcd, "end_leftovers", lambda sid, *a, **k: {"ended": [], "left": [], "kept": []})
    calls, run_ = recorder()
    lines = pcd.stop_finished(JOBS, run_, "claude", True)
    assert calls == []
    assert lines == ["would stop ops/CC9 c1240000: the prompt is already done (matched by name)",
                     "would stop ops/CC8 c1240000: the prompt is already deployed (matched by session_id)"]


def test_stop_finished_stops_each_sid_once_by_its_short_id(monkeypatch):
    monkeypatch.setattr(pcd, "end_leftovers", lambda sid, *a, **k: {"ended": [], "left": [], "kept": []})
    calls, run_ = recorder()
    lines = pcd.stop_finished(JOBS + JOBS[:1], run_, "claude", False)
    assert calls == [["claude", "stop", "c1240000"], ["claude", "stop", "c1240000"]]
    assert lines == ["stopped ops/CC9 c1240000: the prompt is already done (matched by name)",
                     "stopped ops/CC8 c1240000: the prompt is already deployed (matched by session_id)"]


def test_stop_finished_refusal_and_failure(monkeypatch):
    monkeypatch.setattr(pcd, "end_leftovers", lambda sid, *a, **k: {"ended": [], "left": [], "kept": []})
    calls, run_ = recorder()
    seen = []
    lines = pcd.stop_finished(JOBS[:1], run_, "claude", False, lambda sid, pid: seen.append((sid, pid)) or "a deploy",
                              {SID: 4242})
    assert calls == [] and seen == [(SID, 4242)]
    assert lines == ["not stopped ops/CC9 c1240000: a deploy"]
    calls, run_ = recorder(1, "No session\n   matching")
    assert pcd.stop_finished(JOBS[:1], run_, "claude", False) == [
        "stop failed ops/CC9 c1240000 (exit 1): No session matching"]


# --- the CLI ----------------------------------------------------------------------------------------------------------

def test_cli_close_finished_dry_run_then_stops_the_session(box, fakebin, tmp_path, capsys, monkeypatch):
    asked = []  # the live check reads the whole box (pid 1's tree, deploy locks): recorded here, never refusing
    monkeypatch.setattr(cc, "stop_refusal_for", lambda view, sid, pid: asked.append((sid, pid)))
    (fakebin / "claude").write_text(FAKE_CLAUDE)
    (fakebin / "claude").chmod(0o755)
    write_prompt(box, "ops/Ops-CC98-X.md", {"id": "CC98", "status": "done", "session_id": SID})
    write_prompt(box, "ops/Ops-CC97-X.md", {"id": "CC97", "status": "running", "session_id": SID2})
    (tmp_path / "state" / "agents.json").write_text(json.dumps([row(SID, "x"), row(SID2, "y")]))
    argv = tmp_path / "state" / "claude-argv"
    assert run("asks", "--close-finished", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Sessions to stop (1) (dry run: nothing changed)" in out
    assert "would stop ops/CC98 c1240000: the prompt is already done (matched by session_id)" in out
    assert argv.read_text().splitlines() == ["agents --json --all"]  # the fake ran, and stopped nothing
    assert run("asks", "--close-finished") == 0
    out = capsys.readouterr().out
    assert "Stopped 1 session(s) on finished prompts" in out and "stopped ops/CC98 c1240000" in out
    assert [x for x in argv.read_text().splitlines() if x.startswith("stop")] == ["stop c1240000"]
    assert asked == [(SID, 1)]
    assert not pa.open_asks()


def test_cli_close_finished_with_agents_unreadable_still_succeeds(box, fakebin, capsys):
    (fakebin / "claude").write_text("#!/bin/sh\necho broken >&2\nexit 3\n")
    (fakebin / "claude").chmod(0o755)
    assert run("asks", "--close-finished", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "card(s) on finished prompts" in out and "Sessions to stop: " in out and "exit 3" in out
