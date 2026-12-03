"""CC84: the Auto start key ``prompts.conduct.auto_start``: off = the conductor starts only what the owner queued.

Pause all (``enabled``) is the other control and the other key. ``decide`` tests are pure; the CLI test reuses CC60's box."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json

import pytest

import prompt_conduct as pcd
from test_command_center_cc9 import box, fakebin, run  # noqa: F401
from test_conduct import T, agent, auto, cand, cbox, entry, inp, launched  # noqa: F401

OFF = "auto start is off"


def answered_plan():
    """A session whose plan the owner approved: the tick resumes it into build."""
    state = {"sessions": {"ops/CC9": entry("ops/CC9", "s9", state="waiting_owner")}}
    asks = [{"id": "a9", "at": "2026-10-30T15:59:30-04:00", "prompt": "ops/CC9", "session_id": "s9", "kind": "plan",
             "answer_kind": "approve", "answer": "", "applied_at": None}]
    state["sessions"]["ops/CC9"]["launched_at"] = 0
    return state, {"asks": asks, "agents": [agent("cc-ops-CC9", "s9", "idle")], "status": {"ops/CC9": "running"}}


def test_off_starts_only_what_the_owner_queued():
    state, over = answered_plan()
    out = pcd.decide(state, inp(cfg=auto(auto_start=False, owner_starts=["ops/CC2"]), mem_gb=4.0,
                                candidates=[cand(1), cand(2)], **over))
    assert [a["stage"] for a in out["actions"] if a["do"] == "resume"] == ["build"]  # an answered plan still resumes
    assert launched(out) == []  # the resume is this tick's one start (2026-12-02); CC2 starts next tick
    assert {r["ref"]: r["why"] for r in out["next"]}["ops/CC1"] == f"{OFF}: waits for your Start"
    out = pcd.decide({}, inp(cfg=auto(auto_start=False, owner_starts=["ops/CC2"]), mem_gb=4.0,
                             candidates=[cand(1), cand(2)]))
    assert launched(out) == ["ops/CC2"] and any(OFF in s for s in out["stops"])
    fixed = pcd.config({"conduct": {"enabled": True, "auto_start": False, "only": ["ops/CC3"]}})
    assert launched(pcd.decide({}, inp(cfg=fixed, candidates=[cand(1), cand(3)]))) == ["ops/CC3"]


def test_off_never_closes_the_queue_or_writes_only(cbox, tmp_path, capsys):
    path = tmp_path / "config.json"
    c = json.loads(path.read_text())
    c["prompts"]["conduct"].update(auto_start=False, cap_mode="auto", only=[], owner_starts=["ops/CC98"])
    path.write_text(json.dumps(c, indent=2))
    assert run("conduct") == 0
    out = capsys.readouterr().out
    assert f"{OFF}: waits for your Start" in out and "auto start OFF" in out.splitlines()[0]
    assert "queue: open" in out.splitlines()[0]
    assert json.loads(path.read_text()) == c


@pytest.mark.parametrize("mode", ["auto", "fixed"])
def test_absent_key_behaves_as_today(mode):
    got = pcd.config({"conduct": {"enabled": True, "cap_mode": mode}})
    absent = pcd.decide({}, inp(cfg=got, mem_gb=4.0, candidates=[cand(1), cand(2)]))
    on = pcd.decide({}, inp(cfg={**got, "auto_start": True}, mem_gb=4.0, candidates=[cand(1), cand(2)]))
    assert absent == on and absent["stops"] == []
    assert launched(absent) == (["ops/CC1"] if mode == "auto" else ["ops/CC1", "ops/CC2"])


def test_on_leaves_a_paid_prompt_waiting():
    out = pcd.decide({}, inp(cfg=auto(auto_start=True), mem_gb=4.0, candidates=[cand(1, cost="about 40 credits")]))
    assert launched(out) == [] and out["next"][0]["why"] == "costs credits: waits on your Start"


def test_switch_writes_only_auto_start(cbox, tmp_path, capsys):
    path = tmp_path / "config.json"
    before = json.loads(path.read_text())
    for word, value in (("off", False), ("on", True)):
        assert run("conduct", "auto-start", word) == 0
        assert f"auto start {word.upper()}" in capsys.readouterr().out
        after = json.loads(path.read_text())
        assert after["prompts"]["conduct"].pop("auto_start") is value
        assert after == before
    assert run("conduct", "auto-start") == 1 and "needs on or off" in capsys.readouterr().err
