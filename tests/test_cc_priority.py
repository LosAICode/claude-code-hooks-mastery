"""Owner 11-29: ``prompts.conduct.priority`` ranks what ``cc next`` (and so the desk) starts first."""
import json

import prompt_plan as pp
from conftest import commit_file
from test_command_center_cc48 import build, fm, out_of, view

FILES = {
    "CRM/Pending/CRM-CRM30-Later.md": fm("pending", 30) + "# CRM30\n",
    "Engine/Pending/Engine-F60-Pages.md": fm("pending", 60) + "# F60\n",
    "Ops/Pending/Ops-CC90-Desk.md": fm("pending", 90) + "# CC90\n",
    "Ops/Pending/Ops-HF90-Fix.md": fm("pending", 91) + "# HF90\n",
}


def set_priority(tmp_path, pats):
    path = tmp_path / "config.json"
    cfg = json.loads(path.read_text())
    cfg["prompts"].setdefault("conduct", {})["priority"] = pats
    path.write_text(json.dumps(cfg))


def ids(rows):
    return [r["id"] for r in rows]


def test_no_priority_keeps_module_order(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, FILES)
    assert ids(pp.next_prompts(view(), None, True)["start"]) == ["CRM30", "F60", "CC90", "HF90"]


def test_priority_patterns_go_first_in_their_order(tmp_path, monkeypatch):
    build(tmp_path, monkeypatch, FILES)
    set_priority(tmp_path, ["ops/CC*", "CRM"])
    assert ids(pp.next_prompts(view(), None, True)["start"]) == ["CC90", "CRM30", "F60", "HF90"]


def test_a_higher_priority_prompt_wins_a_file_overlap(tmp_path, monkeypatch):
    files = dict(FILES)
    files["CRM/Pending/CRM-CRM30-Later.md"] += "Edit `scripts/shared.py`.\n"
    files["Ops/Pending/Ops-CC90-Desk.md"] += "Edit `scripts/shared.py`.\n"
    repo = build(tmp_path, monkeypatch, files)
    commit_file(repo, "scripts/shared.py", "x = 1\n", "add shared")
    set_priority(tmp_path, ["ops/cc*"])
    got = pp.next_prompts(view(), None, True)
    assert "CC90" in ids(got["start"]) and "CRM30" not in ids(got["start"])
    assert "overlaps ops CC90 (listed to start)" in {r["id"]: r for r in got["held"]}["CRM30"]["why"]


def test_priority_command_sets_shows_and_clears(tmp_path, monkeypatch, capsys):
    build(tmp_path, monkeypatch, FILES)
    out = out_of(capsys, "priority", "set", "ops/CC*", "crm", "nosuch")
    assert "ops/CC*, crm, nosuch" in out and "nosuch matches no open prompt" in out
    cfg = json.loads((tmp_path / "config.json").read_text())
    assert cfg["prompts"]["conduct"] == {"priority": ["ops/CC*", "crm", "nosuch"]}
    assert "ops/CC*, crm, nosuch" in out_of(capsys, "priority")
    out_of(capsys, "priority", "clear")
    assert json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]["priority"] == []
    assert "none" in out_of(capsys, "priority")
