"""An answered card resumes its session only when memory and the cap allow (2026-12-02: 30 answers taken in two ticks
resumed 25 sessions at once on an 8 GB box; swap 96 % full). Until then its ask stays unapplied and it is ``queued``."""
import command_center as cc
import prompt_conduct as pcd
import pytest
from test_conduct import T, agent, auto, cand, entry, inp, launched


def answer(n, at="15:59:30", kind="approve"):
    return {"id": f"a{n}", "at": "2026-10-30T15:59:00+00:00", "prompt": f"ops/CC{n}", "session_id": f"s{n}",
            "kind": "plan", "answer": "", "answer_kind": kind, "answered_at": f"2026-10-30T{at}+00:00",
            "applied_at": None}


def tick(st, asks, mem_gb=4.0, cfg=None, **over):
    return pcd.decide(st, inp(cfg=cfg or auto(), asks=asks, mem_gb=mem_gb, **over))


def waiting(*ns):
    return {"sessions": {f"ops/CC{n}": entry(f"ops/CC{n}", f"s{n}", state="waiting_owner") for n in ns}}


def resumed(out):
    return [a["ref"] for a in out["actions"] if a["do"] == "resume"]


def states(out):
    return {r: e["state"] for r, e in out["state"]["sessions"].items()}


def test_many_answers_resume_one_per_tick_oldest_answer_first():
    asks = [answer(1, "15:59:50"), answer(2, "15:59:10"), answer(3, "15:59:30")]
    out = tick(waiting(1, 2, 3), asks, candidates=[cand(7)])
    assert resumed(out) == ["ops/CC2"] and launched(out) == []  # the resume is this tick's one start
    assert states(out) == {"ops/CC1": "queued", "ops/CC2": "working", "ops/CC3": "queued"}
    asks[1]["applied_at"] = "2026-10-30T16:00:00+00:00"
    assert resumed(tick(out["state"], asks)) == ["ops/CC3"]


@pytest.mark.parametrize("over,why", [({"mem_gb": 1.2}, "Memory is 1.20 GB, below the 2.5 GB floor"),
                                      ({"mem_gb": None}, "Memory could not be read"),
                                      ({"guard": "MemAvailable 1.20 GB < 1.5 GB"}, "below the 1.5 GB floor")])
def test_low_memory_queues_the_answer_and_keeps_it_unapplied(over, why):
    out = tick(waiting(1), [answer(1)], **over)
    assert out["actions"] == [] and states(out) == {"ops/CC1": "queued"}
    (row,) = out["rows"]
    assert row["state"] == "queued" and why in row["why"]
    e = out["state"]["sessions"]["ops/CC1"]
    assert (e["sid"], e["stage"], e["retired"]) == ("s1", "plan", [])  # untouched: the next tick can resume it
    assert resumed(tick(out["state"], [answer(1)])) == ["ops/CC1"]  # memory is back


def test_the_cap_holds_resumes_in_both_modes():
    for cfg in (auto(cap_max=1), pcd.config({"conduct": {"enabled": True, "cap": 1}})):
        st = waiting(1)
        st["sessions"]["ops/CC8"] = entry("ops/CC8", "s8")
        out = tick(st, [answer(1)], cfg=cfg, agents=[agent("cc-ops-CC8", "s8")], status={"ops/CC8": "running"})
        assert resumed(out) == [] and "cap" in next(r for r in out["rows"] if r["ref"] == "ops/CC1")["why"]


def test_cap_0_starts_nothing_but_answered_sessions_still_finish_one_at_a_time():
    cfg = pcd.config({"conduct": {"enabled": True, "cap": 0}})
    out = tick(waiting(1, 2), [answer(1, "15:59:10"), answer(2, "15:59:20")], cfg=cfg, candidates=[cand(7)])
    assert resumed(out) == ["ops/CC1"] and launched(out) == [] and states(out)["ops/CC2"] == "queued"


def test_hold_frees_memory_so_it_never_queues():
    out = tick(waiting(1), [answer(1, kind="hold")], mem_gb=0.5)
    assert [a["do"] for a in out["actions"]] == ["park"]


def test_the_pace_stop_does_not_hold_a_resume():  # "running sessions finish, none start"
    assert resumed(tick(waiting(1), [answer(1)], pace=95.0)) == ["ops/CC1"]


def test_a_queued_session_reads_as_queued_not_stalled():
    e = entry("ops/CC1", "s1", state="queued")
    group, why = cc.session_group(e, None, {}, None, "", T)
    assert group == "idle" and "memory" in why
