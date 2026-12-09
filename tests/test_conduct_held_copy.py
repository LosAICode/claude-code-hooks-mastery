"""CC104: the conductor parks its copy of a prompt that another live session holds (2026-12-03, ux/UX18: the owner's
terminal held it, the conductor's copy was resumed after each of 8 Approve answers and filed 5 "stalled" cards)."""
import command_center as cc
import prompt_asks as pa
import prompt_conduct as pcd
from test_conduct import T, agent, entry, inp

REF = "ops/CC9"


def answered(answer_kind="approve", aid="a1"):
    return {"id": aid, "at": "2026-10-30T15:59:00+00:00", "prompt": REF, "session_id": "s9", "kind": "question",
            "answer": "", "answer_kind": answer_kind, "answered_at": "2026-10-30T15:59:30+00:00", "applied_at": None}


def tick(e, asks=(), holder="owner-1111", live=("owner-1111", "s9"), status="idle"):
    st = {"sessions": {REF: e}}
    return pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", status)], status={REF: "running"},
                              holder={REF: holder}, live=set(live), asks=list(asks)))


def dos(out):
    return [a["do"] for a in out["actions"]]


def test_an_approved_copy_held_by_another_live_session_is_parked_not_resumed():
    out = tick(entry(REF, "s9", stage="build"), [answered()])
    (park,) = [a for a in out["actions"] if a["do"] == "park"]
    assert dos(out) == ["park"]  # no resume, no claim
    assert park["ask_id"] == "a1" and park["argv"][-2:] == ["stop", "s9"]
    assert park["why"] == "held by live session owner"
    assert out["state"]["sessions"][REF]["state"] == "parked"
    (row,) = out["rows"]
    assert row["state"] == "parked" and row["why"] == "held by live session owner"
    assert "held by live session owner" in pcd.command_line(park)


def test_an_unanswered_held_copy_files_no_stalled_card():
    out = tick(entry(REF, "s9", stage="build"))
    assert dos(out) == ["park"] and out["actions"][0]["ask_id"] is None


def test_a_parked_held_copy_stays_parked_with_its_reason():
    first = tick(entry(REF, "s9", stage="build"))
    out = pcd.decide(first["state"], inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={REF: "running"},
                                         holder={REF: "owner-1111"}, live={"owner-1111"}, asks=[answered()]))
    assert dos(out) == [] and out["rows"][0]["why"] == "held by live session owner"


def test_its_own_or_a_retired_holder_changes_nothing():
    out = tick(entry(REF, "s9", stage="build"), [answered()], holder="s9")
    assert "resume" in dos(out) and "park" not in dos(out)
    e = entry(REF, "s9", stage="build", retired=["s8"])
    out = tick(e, [answered()], holder="s8", live=("s8", "s9"))  # the claim case: the resumed copy takes it
    assert dos(out)[0] == "claim" and "resume" in dos(out) and "park" not in dos(out)


def test_a_holder_that_is_not_live_changes_nothing():
    out = tick(entry(REF, "s9", stage="build"), holder="gone-2222", live=("s9",))
    assert dos(out) == ["resume"] and out["actions"][0]["recover"]  # CC131: its idle copy is resumed once, as any


def test_a_finished_held_prompt_still_stops_and_drops_the_copy():
    st = {"sessions": {REF: entry(REF, "s9", stage="build")}}
    out = pcd.decide(st, inp(agents=[agent("cc-ops-CC9", "s9", "idle")], status={REF: "deployed"},
                             holder={REF: "owner-1111"}, live={"owner-1111"}))
    assert dos(out) == ["stop"] and out["state"]["sessions"] == {}


def test_a_hold_answer_parks_with_no_stale_reason():
    e = entry(REF, "s9", stage="build", why="held by live session owner")
    out = tick(e, [answered("hold")], holder="")
    assert dos(out) == ["park"] and "why" not in out["state"]["sessions"][REF]
    assert pcd.command_line(out["actions"][0]) == f"park {REF} (ask a1 held)"


def test_apply_parks_with_no_ask_without_marking_one(monkeypatch):
    marked = []
    monkeypatch.setattr(pa, "mark_applied", lambda aid, now=None: marked.append(aid) or True)
    out = {"actions": [{"do": "park", "ref": REF, "ask_id": None, "sid": None, "argv": None, "why": "held"}],
           "state": {"sessions": {}}}
    assert pcd.apply(out, lambda argv, env: (0, ""), T, lambda ref, sid: 0) == [] and marked == []


def test_the_desk_says_why_it_is_parked():
    group, why = cc.session_group(entry(REF, "s9", state="parked", why="held by live session owner"),
                                  None, {}, None, "", T)
    assert group == "parked" and why == "Parked: held by live session owner. Start brings it back."
    assert cc.session_group(entry(REF, "s9", state="parked"), None, {}, None, "", T)[1] == \
        "Parked: Start brings it back."
