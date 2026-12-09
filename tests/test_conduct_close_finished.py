"""CC123: cards the conductor filed (and plan cards) on a finished prompt close themselves; review, cost and session
questions never do. ``decide`` closes an entry's cards, ``close_stale`` the cards with no entry (the tick and
``cc asks --close-finished``), and a Retry on a finished prompt resumes nothing."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import pytest

import prompt_asks as pa
import prompt_conduct as pcd
import prompt_desk as pdesk
from test_command_center_cc9 import box, fakebin, run, write_prompt  # noqa: F401
from test_conduct import T, agent, entry, inp

STALLED = "stalled: the session ended its turn with no ask; the prompt is running. Retry or park?"


def card(kind, text=None, aid="a1", prompt="ops/CC9", answer_kind=None, answer=None):
    return {"id": aid, "at": "2026-10-30T15:59:30+00:00", "prompt": prompt, "session_id": "s9", "kind": kind,
            "text": text, "file": None, "answer": answer, "answer_kind": answer_kind,
            "answered_at": "2026-10-30T15:59:40+00:00" if answer_kind else None, "applied_at": None}


def did(out):
    return [(a["do"], a.get("ask_id") or a.get("sid")) for a in out["actions"]]


def tick(status, asks, sid="s9", agents=None):
    st = {"sessions": {"ops/CC9": entry("ops/CC9", sid, stage="build")}}
    return pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")] if agents is None else agents,
                              status={"ops/CC9": status}, asks=asks))


def test_a_done_prompt_with_a_stalled_card_is_closed_and_dropped_in_one_tick():
    out = tick("done", [card("question", STALLED)])
    assert did(out) == [("close", "a1"), ("stop", "s9")]
    assert out["actions"][0]["why"] == "closed: the prompt is already done"
    assert out["state"]["sessions"] == {}


@pytest.mark.parametrize("status", ["deployed", "superseded", "skipped"])
def test_waiting_on_and_plan_cards_close_on_every_finished_status(status):
    asks = [card("question", "the session is waiting on a dialog: answer it here", aid="a1"),
            card("plan", aid="a2")]
    out = tick(status, asks)
    assert [x for x in did(out) if x[0] == "close"] == [("close", "a1"), ("close", "a2")]
    assert out["state"]["sessions"] == {}


def test_review_and_cost_cards_on_a_deployed_prompt_stay_open():
    asks = [card("review", "done: sign off", aid="a1"), card("cost", "12 credits", aid="a2"),
            card("question", STALLED, aid="a3")]
    out = tick("deployed", asks)
    assert did(out) == [("close", "a3")]
    assert out["state"]["sessions"]["ops/CC9"]["state"] == "waiting_owner"


def test_a_question_a_session_wrote_stays_open():
    out = tick("done", [card("question", "which probe user should I use?")])
    assert [x for x in did(out) if x[0] == "close"] == []
    assert out["state"]["sessions"]["ops/CC9"]["state"] == "waiting_owner"


def test_a_blocked_prompts_stalled_card_stays_open():
    out = tick("blocked", [card("question", STALLED)])
    assert [x for x in did(out) if x[0] == "close"] == []
    assert out["state"]["sessions"]["ops/CC9"]["state"] == "waiting_owner"


def test_an_on_main_prompts_old_stalled_card_is_replaced_by_a_review_ask():  # CC131
    out = tick("on-main", [card("question", STALLED)])
    assert [a["do"] for a in out["actions"]] == ["close", "stop", "ask"]
    assert "CC131" in out["actions"][0]["why"] and out["actions"][2]["kind"] == "review"
    assert out["state"]["sessions"] == {}
    reviewed = tick("on-main", [card("question", STALLED), card("review", "landed", aid="r1")])
    assert [a["do"] for a in reviewed["actions"]] == ["close"]  # its own review ask stands, and the entry waits on it
    assert reviewed["state"]["sessions"]["ops/CC9"]["state"] == "waiting_owner"


def test_retry_on_a_done_prompt_does_not_resume_the_session():
    out = tick("done", [card("question", STALLED, answer_kind="change", answer="")])
    assert [a for a in out["actions"] if a["do"] == "resume"] == []
    (close,) = [a for a in out["actions"] if a["do"] == "close"]
    assert close["applied_only"] and close["why"] == "ops/CC9 is already done; nothing to retry"
    assert ("stop", "s9") in did(out) and out["state"]["sessions"] == {}


def test_apply_answers_the_card_hold_with_its_reason_and_marks_it_applied(tracker_env):
    row = pa.add("ops/CC9", "s9", "question", text=STALLED, now=T - 30)
    out = tick("done", pa.load(), sid=None, agents=[])
    assert did(out) == [("close", row["id"])]  # no sid: nothing to stop
    assert pcd.apply(out, lambda argv, env: (0, ""), T, lambda r, s: 0) == []
    (got,) = pa.load()
    assert (got["answer_kind"], got["answer"]) == ("hold", "closed: the prompt is already done")
    assert got["applied_at"]
    assert out["closed"] == [f"closed ops/CC9 {row['id']}: closed: the prompt is already done"]


def test_close_stale_dry_run_writes_nothing_and_a_real_run_closes_only_the_closable(tracker_env):
    keep = [pa.add("ops/CC1", "s1", "review", text="sign off", now=T - 50),
            pa.add("ops/CC2", "s2", "question", text=STALLED, now=T - 40),  # on-main
            pa.add("ops/CC1", "s1", "question", text="which probe?", now=T - 35)]
    shut = [pa.add("ops/CC1", "s1", "question", text=STALLED, now=T - 30),
            pa.add("ops/CC3", "s3", "plan", file="/p/plan.md", now=T - 20)]
    status = {"ops/CC1": "deployed", "ops/CC2": "on-main", "ops/CC3": "superseded"}
    before = pa.store_path().read_bytes()
    lines = pcd.close_stale(pa.load(), status, dry=True, now=T)
    assert pa.store_path().read_bytes() == before
    assert [x.split(":")[0].split()[-1] for x in lines] == [r["id"] for r in shut] and lines[0].startswith("would close ")
    lines = pcd.close_stale(pa.load(), status, dry=False, now=T)
    assert [x.split(":")[0].split()[-1] for x in lines] == [r["id"] for r in shut]
    got = {r["id"]: r for r in pa.load()}
    assert all(got[r["id"]]["answer_kind"] == "hold" and got[r["id"]]["applied_at"] for r in shut)
    assert all(got[r["id"]]["answer_kind"] is None for r in keep)


def test_owner_answer_turns_a_retry_on_a_finished_prompt_into_a_close(tracker_env):
    row = pa.add("ops/CC9", "s9", "question", text=STALLED, now=T - 30)
    got = pcd.owner_answer(row["id"], "", "change", {"ops/CC9": "done"}.get, now=T)
    assert (got["answer_kind"], got["answer"]) == ("hold", "ops/CC9 is already done; nothing to retry")
    assert pa.load()[0]["applied_at"]
    rev = pa.add("ops/CC9", "s9", "review", text="sign off", now=T - 20)  # a review answer always stands
    assert pcd.owner_answer(rev["id"], "", "approve", {"ops/CC9": "done"}.get, now=T)["answer_kind"] == "approve"
    run_ = pa.add("ops/CC8", "s8", "question", text=STALLED, now=T - 10)  # a running prompt: the Retry stands
    assert pcd.owner_answer(run_["id"], "", "change", {"ops/CC8": "running"}.get, now=T)["answer_kind"] == "change"


def test_the_desk_result_says_why_a_retry_was_closed():
    def answer(i, t, k):
        return {"id": i, "answer_kind": "hold", "answer": "ops/CC9 is already done; nothing to retry"}

    ok, text = pdesk.apply({"kind": "answer", "ask_id": "x1", "answer_kind": "change", "text": ""}, {"x1"}, answer,
                           lambda: None, lambda op, ref: "")
    assert ok and text == "answer x1: closed: ops/CC9 is already done; nothing to retry"
    ok, text = pdesk.apply({"kind": "answer", "ask_id": "x1", "answer_kind": "change", "text": ""}, {"x1"},
                           lambda i, t, k: {"id": i, "answer_kind": k}, lambda: None, lambda op, ref: "")
    assert ok and text == "answer x1: change"


def test_cli_close_finished_dry_run_changes_nothing_then_closes(box, capsys):
    write_prompt(box, "ops/Ops-CC98-X.md", {"id": "CC98", "status": "done"})
    write_prompt(box, "ops/Ops-CC97-X.md", {"id": "CC97", "status": "done"})
    shut = pa.add("ops/CC98", "s98", "question", text=STALLED, now=T - 30)
    keep = pa.add("ops/CC97", "s97", "cost", text="12 credits", now=T - 20)
    before = pa.store_path().read_bytes()
    assert run("asks", "--close-finished", "--dry-run") == 0
    out = capsys.readouterr().out
    assert f"would close ops/CC98 {shut['id']}" in out and keep["id"] not in out
    assert pa.store_path().read_bytes() == before
    assert run("asks", "--close-finished") == 0
    assert f"closed ops/CC98 {shut['id']}" in capsys.readouterr().out
    got = {r["id"]: r for r in pa.load()}
    assert got[shut["id"]]["answer_kind"] == "hold" and got[keep["id"]]["answer_kind"] is None
