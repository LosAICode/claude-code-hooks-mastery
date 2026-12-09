# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC128 part A (owner 12-08): every proof has a class (free-cmd, free-hand, paid, owner, event), from its
``proof_class:`` key or a guess; a proof line that opens with ``free:`` ranks free; ``cc proofs`` shows the class and
counts each; ``cc audit`` flags a bad key, free-cmd without a proof_cmd, on-main with no proof, and free-hand proofs
deployed over 7 days ago in one line. Temp prompt tree, fake claude, temp tracker: nothing touches the live tree."""
import json
from datetime import datetime

import pytest

import command_center as cc
import prompt_plan as pp
from test_command_center_cc9 import NOW, box, fake_of, fakebin, run, write_prompt  # noqa: F401

CC125 = "free: the next conductor build resume's argv carries --effort medium (cc-conduct.log)"


@pytest.fixture
def tree(box, tmp_path, monkeypatch):
    monkeypatch.setenv("CC_CLAUDE_BIN", str(fake_of(tmp_path) / "claude"))
    return box


def deployed(r, n, **meta):
    write_prompt(r, f"ops/Ops-P{n}-X.md", {"id": f"P{n}", "status": "deployed", "commit": "\"abc1234\"", **meta})


# --- prompt_plan ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("cls", ("free-cmd", "free-hand", "paid", "owner", "event"))
def test_class_from_the_key(cls):
    assert pp.PROOF_CLASSES == ("free-cmd", "free-hand", "paid", "owner", "event")
    assert pp.proof_class({"proof_class": cls}, "unknown", "anything") == (cls, True)


@pytest.mark.parametrize("meta,rank,text,cls", [
    ({}, "owner", "the owner clicks Test", "owner"),
    ({}, "paid", "one 40-credit build", "paid"),
    ({"proof_cmd": "tests/browser/ok_probe.py"}, "free", "probe 321 sees 200", "free-cmd"),
    ({}, "free", "after the next nightly run, the line reads ok", "event"),
    ({}, "unknown", "next real charge lands on the org payer", "event"),
    ({}, "free", "GET /pricing as 321 shows the card", "free-hand"),
    ({"proof_class": "bogus"}, "free", "GET /x as 321", "free-hand"),
])
def test_class_guessed(meta, rank, text, cls):
    assert pp.proof_class(meta, rank, text) == (cls, False)


def test_cc125_free_line_ranks_free():
    assert pp.proof_rank("", CC125, {})[0] == "free"
    assert pp.proof_rank("", "free; GET /x as 321", {})[0] == "free"


def test_owner_item_still_wins_over_free_line():
    assert pp.proof_rank("", CC125, {"needs_owner": "the owner puts the key in the vault"})[0] == "owner"
    assert pp.proof_rank("", "free: the owner OKs it", {})[0] == "owner"


def test_explicit_class_sets_the_rank_event_does_not():
    assert pp.proof_rank("", "GET /x as 321 (0 credits)", {"proof_class": "paid"})[0] == "paid"
    assert pp.proof_rank("40 credits", "one build", {"proof_class": "free-hand"})[0] == "free"
    assert pp.proof_rank("", "GET /x", {"proof_class": "owner"})[0] == "owner"
    assert pp.proof_rank("40 credits", "the next build", {"proof_class": "event"})[0] == "paid"


def test_proof_row_carries_the_class(tree):
    deployed(tree, 1, proof="\"GET /x as 321\"", proof_class="free-cmd", proof_cmd="tests/browser/ok_probe.py")
    deployed(tree, 2, proof=f"\"{CC125}\"")
    rows = {r["id"]: r for r in pp.proofs(cc.View(cc.load_config(), datetime.fromisoformat(NOW).timestamp()).prompts)}
    assert (rows["P1"]["class"], rows["P1"]["class_explicit"]) == ("free-cmd", True)
    assert (rows["P2"]["class"], rows["P2"]["class_explicit"], rows["P2"]["rank"]) == ("event", False, "free")


# --- command_center ------------------------------------------------------------------------------------------

def audit_lines(capsys):
    run("audit")
    return capsys.readouterr().out.splitlines()


def test_audit_bad_class_key(tree, capsys):
    deployed(tree, 1, proof="\"GET /x\"", proof_class="maybe")
    lines = [x for x in audit_lines(capsys) if "P1" in x]
    assert len(lines) == 1 and "proof_class" in lines[0] and "maybe" in lines[0]


def test_audit_free_cmd_without_proof_cmd(tree, capsys):
    deployed(tree, 1, proof="\"GET /x\"", proof_class="free-cmd")
    deployed(tree, 2, proof="\"GET /x\"", proof_class="free-cmd", proof_cmd="tests/browser/ok_probe.py")
    lines = audit_lines(capsys)
    assert any("ops P1" in x and "free-cmd" in x and "proof_cmd" in x for x in lines)
    assert not any("ops P2" in x and "free-cmd" in x for x in lines)


def test_audit_on_main_with_no_proof(tree, capsys):
    lines = audit_lines(capsys)  # the box: A1 on-main with a proof, A2 on-main without
    assert any(x.startswith("agents A2: on-main with no proof") for x in lines)
    assert not any(x.startswith("agents A1: on-main with no proof") for x in lines)


def test_audit_old_free_hand_proofs_one_line(tree, capsys):
    deployed(tree, 1, proof="\"GET /x as 321\"", deployed="2026-10-20T10:00:00")
    deployed(tree, 2, proof="\"GET /y as 321\"", deployed="2026-10-21T10:00:00")
    deployed(tree, 3, proof="\"GET /z as 321\"", deployed="2026-10-28T10:00:00")  # 2 days: not yet
    deployed(tree, 4, proof="\"GET /w\"", proof_cmd="tests/browser/ok_probe.py", deployed="2026-10-01T10:00:00")
    deployed(tree, 5, proof="\"LIVE 10-21 GET /v as 321: 3/3 PASS\"", deployed="2026-10-15T10:00:00")  # proved
    lines = [x for x in audit_lines(capsys) if "free-hand" in x and "7 days" in x]
    assert len(lines) == 1
    assert "2 " in lines[0] and "ops/P1" in lines[0] and "ops/P2" in lines[0]
    assert "ops/P3" not in lines[0] and "ops/P4" not in lines[0] and "ops/P5" not in lines[0]


def test_proofs_header_counts_each_class_and_json_carries_it(tree, capsys):
    deployed(tree, 1, proof="\"GET /x as 321\"")
    deployed(tree, 2, proof="\"GET /y as 321\"")
    deployed(tree, 3, proof="\"after the next nightly run\"")
    deployed(tree, 4, proof="\"GET /w\"", proof_cmd="tests/browser/ok_probe.py")
    assert run("proofs") == 0
    out = capsys.readouterr().out.splitlines()
    assert "2 free-hand" in out[0] and "1 event" in out[0] and "1 free-cmd" in out[0]
    assert any("ops P3" in x and "event" in x for x in out[1:])
    assert run("proofs", "--json") == 0
    rows = {r["id"]: r for r in json.loads(capsys.readouterr().out)["proofs"]}
    assert rows["P3"]["class"] == "event" and rows["P4"]["class"] == "free-cmd"
