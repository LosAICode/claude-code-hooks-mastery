# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC129 (owner 12-08: prompts "continue systematically"): proof and land sweeps run in resumable batches of 15.

A sweep owns a ``batch:`` (at most 15 refs) and a ``cursor:`` (the refs whose outcome is written); ``set … running
--cursor <ref>`` moves it. The next morning's generator carries an unfinished sweep's unreached refs first (and closes
it ``superseded`` with ``carried_to``), sends a sweep whose session is gone back to ``pending`` with its cursor, leaves
a live-held one alone, and skips a ref a sweep of the last 7 days already wrote an outcome for."""
import re

import command_center as cc
import prompt_morning as pm
import prompt_plan as pp
import pytest
from test_command_center_cc9 import LIVE_SID, NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_command_center_cc29 import (  # noqa: F401
    SWEEP,
    TODAY,
    deployed,
    gh,
    meta_of,
    morning_dirs,
    view,
)

DEAD_SID = "dead0000-0000-0000-0000-00000000dead"
LS = "docs/Prompts/Ops/Ops-LS20261030-Land-Sweep.md"
REF_LINE = re.compile(r"^- \*\*([\w.-]+/[\w.-]+)\*\*", re.MULTILINE)


def free_hand(r, n, start=0):
    """``n`` deployed free-hand prompts agents/F<i>, F<start> deployed first."""
    for i in range(start, start + n):
        deployed(r, f"Agents-F{i:02d}-X.md", f"F{i:02d}", f"2026-10-{i % 28 + 1:02d}T09:{i // 28:02d}:00")


def refs(*ids):
    return [f"agents/F{i:02d}" for i in ids]


def flist(values):
    return "[" + ", ".join(values) + "]"


def sweep_at(r, date, status, batch=None, cursor=None, session=None, body="# x\n", kind="proof-sweep", prefix="PS"):
    sid = prefix + date.replace("-", "")
    meta = {"module": "ops", "id": sid, "kind": kind, "sweep_date": f'"{date}"', "status": status}
    if batch is not None:
        meta["batch"] = flist(batch)
    if cursor is not None:
        meta["cursor"] = flist(cursor)
    if session:
        meta["session_id"] = session
    name = "Proof-Sweep" if kind == "proof-sweep" else "Land-Sweep"
    rel = f"Ops/Ops-{sid}-{name}.md"
    write_prompt(r, rel, meta, body)
    return f"docs/Prompts/{rel}"


def listed(text):
    return REF_LINE.findall(text)


# --- the batch --------------------------------------------------------------------------------------------------


def test_a_sweep_holds_at_most_15_free_hand_refs_oldest_first_and_counts_the_rest(box, gh, capsys):
    free_hand(box, 17)
    deployed(box, "Agents-O1-X.md", "O1", "2026-09-01T09:00:00", needs_owner='"one real SMS (~2 cr)?"')
    deployed(box, "Agents-P1-X.md", "P1", "2026-09-01T09:00:00", proof_class="paid")
    deployed(box, "Agents-E1-X.md", "E1", "2026-09-01T09:00:00", proof_class="event")
    deployed(box, "Agents-C1-X.md", "C1", "2026-09-01T09:00:00", proof_class="free-cmd")
    v = view()
    classes = {r["ref"]: r["class"] for r in pm.sweep_rows(v)}
    assert classes["agents/F00"] == "free-hand" and classes["agents/O1"] == "owner"
    assert pm.BATCH_MAX == 15 and pm.RESWEEP_DAYS == 7
    assert run("proof-sweep", "--no-commit") == 0
    text = (box / SWEEP).read_text()
    meta = meta_of(box, SWEEP)
    assert meta["batch"] == refs(*range(15)) and meta["cursor"] == []
    assert listed(text) == refs(*range(15))
    for other in ("agents/O1", "agents/P1", "agents/E1", "agents/C1", "agents/F15", "agents/F16"):
        assert other not in text
    line = next(ln for ln in text.splitlines() if ln.startswith("Not in this batch:"))
    for part in ("1 owner", "1 paid", "1 event", "1 free-cmd", "command_center.py proofs"):
        assert part in line


def test_the_sweep_text_names_four_outcomes_and_the_cursor_not_progress(box, gh, capsys):
    free_hand(box, 2)
    assert run("proof-sweep", "--no-commit") == 0
    text = (box / SWEEP).read_text()
    do = text.split("\n## Do\n", 1)[1].split("\n## Done when", 1)[0]
    assert "--progress" not in text
    assert "set ops/PS20261030 running --cursor <ref>" in do
    assert "--close" in do and "fix prompt" in do and "--needs-owner" in do and "--proof-class paid" in do
    assert "set ops/PS20261030 pending" in do and "never `blocked`" in do
    assert "set ops/PS20261030 done" in text.split("## Done when", 1)[1]
    assert "we don't rush through proofs" in text  # the owner's words stay


# --- the cursor ---------------------------------------------------------------------------------------------------


def test_cursor_appends_a_batch_ref_sets_progress_and_refuses_one_outside(box, gh, capsys):
    free_hand(box, 3)
    assert run("proof-sweep", "--no-commit") == 0
    assert run("set", "ops/PS20261030", "running", "--cursor", "agents/F00", "--no-commit") == 0
    m = meta_of(box, SWEEP)
    assert m["cursor"] == ["agents/F00"] and m["progress"] == "1/3"
    assert run("set", "ops/PS20261030", "running", "--cursor", "agents/F02", "--no-commit") == 0
    m = meta_of(box, SWEEP)
    assert m["cursor"] == ["agents/F00", "agents/F02"] and m["progress"] == "2/3"
    before = (box / SWEEP).read_text()
    capsys.readouterr()
    assert run("set", "ops/PS20261030", "running", "--cursor", "agents/A1", "--no-commit") != 0
    assert "not in" in capsys.readouterr().err
    assert (box / SWEEP).read_text() == before


def test_proof_class_is_written_and_checked(box, gh, capsys):
    free_hand(box, 1)
    rel = "docs/Prompts/agents/Agents-F00-X.md"
    assert run("set", "agents/F00", "deployed", "--proof-class", "paid", "--no-commit") == 0
    assert meta_of(box, rel)["proof_class"] == "paid"
    before = (box / rel).read_text()
    assert run("set", "agents/F00", "deployed", "--proof-class", "bogus", "--no-commit") != 0
    assert (box / rel).read_text() == before
    assert "bogus" not in pp.PROOF_CLASSES


# --- carry forward ------------------------------------------------------------------------------------------------


def test_an_unfinished_pending_sweep_carries_its_unreached_refs_first_and_is_superseded(box, gh, capsys):
    free_hand(box, 20)
    old = sweep_at(box, "2026-10-29", "pending", batch=refs(10, 11, 12), cursor=refs(10))
    assert run("proof-sweep", "--no-commit") == 0
    batch = meta_of(box, SWEEP)["batch"]
    assert batch[:2] == refs(11, 12) and len(batch) == 15
    assert "agents/F10" not in batch  # its outcome is written (7-day skip)
    assert batch[2:] == refs(*range(10), 13, 14, 15)
    o = meta_of(box, old)
    assert o["status"] == "superseded" and o["carried_to"] == "PS20261030"
    assert "2 unreached refs carried to PS20261030" in o["notes"]
    assert "2 carried" in (box / SWEEP).read_text()


def test_a_legacy_sweep_with_no_batch_carries_from_its_body(box, gh, capsys):
    free_hand(box, 20)
    body = ("# old\n\n## The prompts\n- **agents/F16**: `x`; deployed `y`.\n- **agents/F17**: `x`; deployed `y`.\n"
            "\n## Owner's conditions\n- **No check is skipped and no proof is rushed.** x\n")
    old = sweep_at(box, "2026-10-29", "pending", body=body)
    assert run("proof-sweep", "--no-commit") == 0
    batch = meta_of(box, SWEEP)["batch"]
    assert batch[:2] == refs(16, 17) and len(batch) == 15
    o = meta_of(box, old)
    assert o["status"] == "superseded" and o["carried_to"] == "PS20261030"


def test_a_sweep_whose_session_is_gone_goes_back_to_pending_with_its_cursor(box, gh, capsys):
    free_hand(box, 20)
    running = sweep_at(box, "2026-10-28", "running", batch=refs(15, 16, 17), cursor=refs(15), session=DEAD_SID)
    blocked = sweep_at(box, "2026-10-27", "blocked", batch=refs(18), cursor=[])
    assert run("proof-sweep", "--no-commit") == 0
    out = capsys.readouterr().out
    assert "session dead0000 gone: back to pending with its cursor" in out
    r, b = meta_of(box, running), meta_of(box, blocked)
    assert "session dead0000 gone: back to pending with its cursor" in r["notes"]
    assert r["cursor"] == refs(15) and r["batch"] == refs(15, 16, 17) and not r.get("session_id")
    assert r["status"] == "superseded" and b["status"] == "superseded"  # pending, then carried
    batch = meta_of(box, SWEEP)["batch"]
    assert batch[:3] == refs(18, 16, 17)  # oldest sweep first
    assert "agents/F15" not in batch


def test_a_live_held_sweep_is_untouched_and_its_refs_stay_out(box, gh, capsys):
    free_hand(box, 20)
    held = sweep_at(box, "2026-10-29", "running", batch=refs(0, 1), cursor=[], session=LIVE_SID)
    before = (box / held).read_text()
    assert run("proof-sweep", "--no-commit") == 0
    assert (box / held).read_text() == before
    batch = meta_of(box, SWEEP)["batch"]
    assert "agents/F00" not in batch and "agents/F01" not in batch and batch[0] == "agents/F02"


def test_a_ref_with_an_outcome_from_the_last_7_days_is_skipped(box, gh, capsys):
    free_hand(box, 5)
    sweep_at(box, "2026-10-25", "done", batch=refs(0, 1), cursor=refs(0, 1))
    sweep_at(box, "2026-10-20", "done", batch=refs(2), cursor=refs(2))  # 10 days ago: listed again
    assert run("proof-sweep", "--no-commit") == 0
    assert meta_of(box, SWEEP)["batch"] == refs(2, 3, 4)


def test_todays_sweep_with_a_cursor_is_not_rewritten(box, gh, capsys):
    free_hand(box, 5)
    sweep_at(box, TODAY, "pending", batch=refs(0, 1), cursor=refs(0))
    before = (box / SWEEP).read_text()
    assert run("proof-sweep") == 0
    assert "cursor" in capsys.readouterr().out
    assert (box / SWEEP).read_text() == before and gh == []


def test_todays_sweep_with_an_empty_cursor_is_rewritten(box, gh, capsys):
    free_hand(box, 3)
    sweep_at(box, TODAY, "pending", batch=refs(0), cursor=[])
    assert run("proof-sweep", "--no-commit") == 0
    assert meta_of(box, SWEEP)["batch"] == refs(0, 1, 2)


# --- the land sweep -----------------------------------------------------------------------------------------------


def land_row(i):
    return {"ref": f"zeta/R{i:02d}", "kind": "on-branch", "outcome": "salvage", "age_days": 40 - i,
            "status": "on-branch", "bucket": "stale", "prompt": f"docs/Prompts/zeta/Zeta-R{i:02d}-X.md",
            "next": f"run docs/Prompts/zeta/Zeta-R{i:02d}-X.md (merge main, land)"}


@pytest.fixture
def stalled(monkeypatch):
    rows = [land_row(i) for i in range(17)]
    monkeypatch.setattr(cc, "salvage_rows", lambda view, module=None: rows)
    return rows


def test_land_sweep_caps_at_15_with_a_cursor_and_concrete_next_commands(box, gh, stalled, capsys):
    assert run("land-sweep", "--date", "2026-10-30", "--no-commit") == 0
    text = (box / LS).read_text()
    m = meta_of(box, LS)
    want = [f"zeta/R{i:02d}" for i in range(15)]
    assert m["batch"] == want and m["cursor"] == []
    assert listed(text.split("## The landings", 1)[1].split("\n## Do\n", 1)[0]) == want
    assert "zeta/R15" not in text and "zeta/R16" not in text
    assert "set ops/LS20261030 running --cursor <ref>" in text and "--progress" not in text
    for cmd in ("cc conduct add", "adopt", "owner applies migration"):
        assert cmd in text
    assert "merges nothing and restarts nothing" in text


def test_land_sweep_carries_an_unfinished_one_and_the_cursor_moves(box, gh, stalled, capsys):
    old = sweep_at(box, "2026-10-29", "pending", batch=["zeta/R16", "zeta/R03"], cursor=["zeta/R03"],
                   kind="land-sweep", prefix="LS")
    assert run("land-sweep", "--date", "2026-10-30", "--no-commit") == 0
    batch = meta_of(box, LS)["batch"]
    assert batch[0] == "zeta/R16" and "zeta/R03" not in batch and len(batch) == 15
    o = meta_of(box, old)
    assert o["status"] == "superseded" and o["carried_to"] == "LS20261030"
    assert run("set", "ops/LS20261030", "running", "--cursor", "zeta/R16", "--no-commit") == 0
    m = meta_of(box, LS)
    assert m["cursor"] == ["zeta/R16"] and m["progress"] == "1/15"


# --- the morning ----------------------------------------------------------------------------------------------------


def test_the_summary_names_a_batch_of_at_most_15_and_the_full_owed_count(box, gh, morning_dirs, capsys):
    free_hand(box, 20)
    sweep_at(box, "2026-10-29", "pending", batch=refs(18, 19), cursor=[])
    assert run("proof-sweep", "--no-commit") == 0
    capsys.readouterr()
    assert run("morning", "--summary") == 0
    head = capsys.readouterr().out.splitlines()[0]
    assert head.startswith(f"Morning {TODAY}: 20 proofs owed")
    assert "sweep PS20261030: 15 refs, 2 carried" in head


# --- review fixes: nothing is superseded with refs unreached, reruns and races keep the carry ------------------------


def test_an_old_sweep_over_the_cap_stays_pending_with_carried_out_and_carries_the_rest_next_day(box, gh, capsys):
    free_hand(box, 25)
    old = sweep_at(box, "2026-10-29", "pending", batch=refs(*range(5, 25)), cursor=[])
    assert run("proof-sweep", "--no-commit") == 0
    assert meta_of(box, SWEEP)["batch"] == refs(*range(5, 20))
    o = meta_of(box, old)
    assert o["status"] == "pending" and o["carried_out"] == refs(*range(5, 20))
    assert "15 of 20 unreached carried to PS20261030; 5 still to carry" in o["notes"]
    assert pm.unreached(cc.find_prompt(view(), "ops/PS20261029")) == refs(*range(20, 25))
    assert run("proof-sweep", "--date", "2026-10-31", "--no-commit") == 0
    nxt = meta_of(box, "docs/Prompts/Ops/Ops-PS20261031-Proof-Sweep.md")["batch"]
    assert nxt[:5] == refs(*range(20, 25))  # the old sweep's remaining refs first, none listed twice
    o = meta_of(box, old)
    assert o["status"] == "superseded" and o["carried_to"] == "PS20261031"


def test_a_second_old_sweep_that_got_no_room_stays_pending(box, gh, capsys):
    free_hand(box, 40)
    a = sweep_at(box, "2026-10-28", "pending", batch=refs(*range(20, 35)), cursor=[])
    b = sweep_at(box, "2026-10-29", "pending", batch=refs(35, 36), cursor=[])
    assert run("proof-sweep", "--no-commit") == 0
    assert meta_of(box, SWEEP)["batch"] == refs(*range(20, 35))
    assert meta_of(box, a)["status"] == "superseded"
    mb = meta_of(box, b)
    assert mb["status"] == "pending" and "0 of 2 unreached carried to PS20261030; 2 still to carry" in mb["notes"]


def test_unreached_refs_no_longer_eligible_count_as_resolved(box, gh, capsys):
    free_hand(box, 3)
    old = sweep_at(box, "2026-10-29", "pending", batch=["agents/F01", "agents/A1"], cursor=[])  # A1 is on-main
    assert run("proof-sweep", "--no-commit") == 0
    assert meta_of(box, old)["status"] == "superseded"


def test_a_same_day_rerun_keeps_the_carried_refs_first(box, gh, capsys):
    free_hand(box, 25)
    sweep_at(box, "2026-10-29", "pending", batch=refs(20, 21, 22), cursor=[])
    assert run("proof-sweep", "--no-commit") == 0
    assert meta_of(box, SWEEP)["batch"][:3] == refs(20, 21, 22)
    assert run("proof-sweep", "--no-commit") == 0
    m = meta_of(box, SWEEP)
    assert m["batch"][:3] == refs(20, 21, 22) and str(m["carried"]) == "3"


def failing_writes(monkeypatch, rel):
    real = cc.pc.set_status

    def fake(spec, r, status, *a, **k):
        if r == rel:
            raise OSError(f"{r} changed while writing; not written")
        return real(spec, r, status, *a, **k)

    monkeypatch.setattr(cc.pc, "set_status", fake)


def test_a_source_whose_supersede_write_fails_keeps_its_refs_out_of_the_batch(box, gh, capsys, monkeypatch):
    free_hand(box, 25)
    old = sweep_at(box, "2026-10-29", "pending", batch=refs(20, 21), cursor=[])
    before = (box / old).read_text()
    failing_writes(monkeypatch, old)
    assert run("proof-sweep", "--no-commit") == 0
    batch = meta_of(box, SWEEP)["batch"]
    assert "agents/F20" not in batch and "agents/F21" not in batch and len(batch) == 15
    assert (box / old).read_text() == before


def test_a_gone_sweep_whose_pending_write_fails_keeps_its_refs_out(box, gh, capsys, monkeypatch):
    free_hand(box, 5)
    old = sweep_at(box, "2026-10-28", "running", batch=refs(0, 1), cursor=[], session=DEAD_SID)
    failing_writes(monkeypatch, old)
    assert run("proof-sweep", "--no-commit") == 0
    assert meta_of(box, SWEEP)["batch"] == refs(2, 3, 4)
    assert meta_of(box, old)["status"] == "running"


def test_an_old_sweep_in_another_status_is_held(box, gh, capsys):
    free_hand(box, 3)
    odd = sweep_at(box, "2026-10-29", "on-branch", batch=refs(0), cursor=[])
    before = (box / odd).read_text()
    assert run("proof-sweep", "--no-commit") == 0
    assert meta_of(box, SWEEP)["batch"] == refs(1, 2)
    assert (box / odd).read_text() == before


def test_a_dry_run_writes_nothing(box, gh, capsys):
    free_hand(box, 5)
    sweep_at(box, "2026-10-28", "running", batch=refs(1, 2), cursor=[], session=DEAD_SID)
    sweep_at(box, "2026-10-29", "pending", batch=refs(3), cursor=[])
    before = {p: p.read_bytes() for p in box.rglob("*.md")}
    assert run("proof-sweep", "--dry-run") == 0
    assert {p: p.read_bytes() for p in box.rglob("*.md")} == before and gh == []


def test_a_cursor_write_is_refused_when_the_cursor_moved_meanwhile(box, gh, capsys, monkeypatch):
    free_hand(box, 3)
    assert run("proof-sweep", "--no-commit") == 0
    real = cc.sweep_cursor_fields

    def racing(p, args):
        got = real(p, args)
        cc.pc.write_meta(box / SWEEP, {"cursor": ["agents/F02"]})  # another session's --cursor landed first
        return got

    monkeypatch.setattr(cc, "sweep_cursor_fields", racing)
    assert run("set", "ops/PS20261030", "running", "--cursor", "agents/F00", "--no-commit") != 0
    assert meta_of(box, SWEEP)["cursor"] == ["agents/F02"]


def test_the_land_sweep_says_its_next_commands_are_written_not_run(box, gh, stalled, capsys):
    assert run("land-sweep", "--date", "2026-10-30", "--no-commit") == 0
    text = (box / LS).read_text()
    assert "written into that prompt's notes" in text and "This sweep runs none of them" in text
