"""CC78: a prompt a session filed (``filed_by``) waits for the owner's Accept, but for a free bug fix with a repro test."""
import pytest

import prompt_conduct as pcd
from test_conduct import auto, cand, inp, launched

WAITS = "filed by a session: waits for your Accept"
BODY = ("# Fix X\n\n## Evidence\n`pytest` said: assert 1 == 2\n\n## Tests\n"
        "Fails first on main: `tests/test_x.py::test_adds_up`\n\n## Proof\nThe test passes.\n")


def filed(n=1, **over):
    return {**cand(n, cost="session tokens only; 0 credits"), "filed_by": "s-abc", "accepted": "no",
            "filed_over_cap": False, "text": "# Fix X\n\n## Evidence\nassert 1 == 2\n", **over}


def test_filed_unaccepted_prompt_is_skipped_with_reason():
    for accepted in ("no", "", None):  # absent counts as no
        out = pcd.decide({}, inp(candidates=[filed(accepted=accepted), cand(2)]))
        assert launched(out) == ["ops/CC2"]
        assert [r["why"] for r in out["next"] if r["ref"] == "ops/CC1"] == [WAITS]
        assert {"ref": "ops/CC1", "why": WAITS} in out["ready_waits"]


def test_the_owners_start_alone_does_not_open_a_filed_prompt():
    c = pcd.config({"conduct": {"enabled": True, "only": ["ops/CC1"]}})
    assert launched(pcd.decide({}, inp(cfg=c, candidates=[filed()]))) == []
    assert launched(pcd.decide({}, inp(cfg=auto(owner_starts=["ops/CC1"]), mem_gb=4.0, candidates=[filed()]))) == []


def test_accepted_prompt_starts_like_any_other():
    out = pcd.decide({}, inp(candidates=[filed(accepted="yes")]))
    assert launched(out) == ["ops/CC1"]
    assert out["next"][0]["why"] == pcd.decide({}, inp(candidates=[cand(1)]))["next"][0]["why"]


def test_no_filed_by_is_never_gated():
    assert pcd.filed_gate(cand(1)) == (True, "")
    assert pcd.filed_gate({**cand(1), "filed_by": "", "accepted": "no", "text": "restart"}) == (True, "")


def test_exception_free_bug_fix_with_repro_test_starts():
    out = pcd.decide({}, inp(candidates=[filed(text=BODY)]))
    assert launched(out) == ["ops/CC1"]
    assert "auto: bug fix with a repro test" in out["next"][0]["why"]


@pytest.mark.parametrize("over", [
    {"cost": "about 40 credits"},
    {"needs_owner": "yes: pick a tier"},
    {"text": BODY.replace("`tests/test_x.py::test_adds_up`", "a test")},
    {"text": BODY.replace("Fails first on main", "Run")},
    {"filed_over_cap": True},
], ids=["paid", "needs owner", "no repro test", "test not said to fail", "session over its cap"])
def test_exception_refused_for_paid_needs_owner_or_no_repro_test(over):
    assert pcd.filed_gate(filed(text=BODY)) == (True, "auto: bug fix with a repro test")
    assert pcd.filed_gate(filed(**{"text": BODY, **over})) == (False, WAITS)


@pytest.mark.parametrize("words", ["Write the migration.", "Restart web after.", "Deploy it.", "rm -rf the folder",
                                   "Start a build."])
def test_exception_refused_when_cc77_matcher_hits(words, monkeypatch):
    assert pcd.filed_gate(filed(text=BODY + words)) == (False, WAITS)
    monkeypatch.setattr(pcd, "risky_group", lambda text: "")  # the gate asks CC77's matcher, not a list of its own
    assert pcd.filed_gate(filed(text=BODY + words))[0] is True
