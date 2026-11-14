"""CC38: `next --parallel` holds only on real overlaps.

A tool every prompt runs (``parallel.ignore_mentions``) is no conflict between two mentions, but a real edit of it
still is; a slash path written from below the root resolves to its one tracked match; a name with two or more
matches is reported as unresolved, never guessed or dropped silently. Temp git repos and scratch prompts only."""
import json

import pytest

from conftest import commit_file, git
from test_command_center_plan import UNIT_MAP, out_json, prompt, run
from test_prompt_join import session, write_sessions


def _repo(tmp_path, monkeypatch, prompts, busy_edit=None):
    """A prompts repo with the given pending prompts; ``busy_edit``: a running prompt B1 whose live worktree
    commits a change to that path."""
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    umap = {**UNIT_MAP, "parallel": {"shared_units": [], "ignore": ["Documentation/**"],
                                     "ignore_mentions": ["scripts/run_tests.py"]}}
    commit_file(r, "scripts/deploy_units.json", json.dumps(umap), "map", when="2026-10-30T08:00:00")
    # Documentation/** is ignored: its copy of core/routes.py never makes that name ambiguous
    for i, path in enumerate(("scripts/run_tests.py", "modules/blueprints/core/routes.py", "Documentation/old/core/routes.py",
                              "modules/templates/base.html", "modules/blueprints/templates/base.html")):
        commit_file(r, path, path, path, when=f"2026-10-30T08:00:0{i + 1}")
    for rel, meta, body in prompts:
        prompt(r, rel, meta, body)
    sessions = []
    if busy_edit:
        prompt(r, "busy/Busy-B1-X.md", {"id": "B1", "status": "running", "session_id": "b1b1b1b1-live"}, "# B1\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "prompts", env={"GIT_AUTHOR_DATE": "2026-10-30T09:00:00",
                                                 "GIT_COMMITTER_DATE": "2026-10-30T09:00:00"})
    if busy_edit:
        wt = tmp_path / "wt-b1"
        git(r, "worktree", "add", "-q", "-b", "b1", str(wt))
        commit_file(wt, busy_edit, "edited", "b1 work", when="2026-10-30T10:00:00")
        sessions.append(session("b1b1b1b1-live", worktree=str(wt), branch="b1",
                                prompt_file="docs/Prompts/busy/Busy-B1-X.md"))
    tracker = tmp_path / "tracker"
    write_sessions(tracker, sessions)
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tracker))
    cfg = {"prompts": {"repo": str(r), "root": "docs/Prompts", "unit_map": "scripts/deploy_units.json"}}
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "config.json"))
    return r


def _held(data):
    return {p["id"]: p["why"] for p in data["held"]}


def test_two_prompts_naming_a_tool_they_run_both_start(tmp_path, monkeypatch, capsys):
    body = "# T\nVerdicts from `scripts/run_tests.py`.\n"
    _repo(tmp_path, monkeypatch, [("tools/Tools-T1-X.md", {"id": "T1", "status": "pending"}, body),
                                  ("other/Other-T2-X.md", {"id": "T2", "status": "pending"}, body)])
    data = out_json(capsys, "next", "--parallel")
    assert {"T1", "T2"} <= {p["id"] for p in data["start"]}, _held(data)


def test_a_real_edit_of_the_tool_still_holds(tmp_path, monkeypatch, capsys):
    _repo(tmp_path, monkeypatch, [("tools/Tools-T1-X.md", {"id": "T1", "status": "pending"},
                                   "# T1\nVerdicts from `scripts/run_tests.py`.\n")],
          busy_edit="scripts/run_tests.py")
    held = _held(out_json(capsys, "next", "--parallel"))
    assert "T1" in held and "B1" in held["T1"] and "scripts/run_tests.py" in held["T1"]


def test_a_path_written_from_below_the_root_resolves_and_holds(tmp_path, monkeypatch, capsys):
    _repo(tmp_path, monkeypatch, [("sec/Sec-L32-X.md", {"id": "L32", "status": "pending"},
                                   "# L32\nThe guard goes in `core/routes.py:888,898-908`.\n")],
          busy_edit="modules/blueprints/core/routes.py")
    held = _held(out_json(capsys, "next", "--parallel"))
    assert "L32" in held and "B1" in held["L32"] and "modules/blueprints/core/routes.py" in held["L32"]
    assert "Documentation/old/core/routes.py" not in held["L32"]


def test_an_ambiguous_name_is_reported_not_dropped(tmp_path, monkeypatch, capsys):
    _repo(tmp_path, monkeypatch, [("ux/Ux-U4-X.md", {"id": "U4", "status": "pending"},
                                   "# U4\nThe layout in `templates/base.html`.\n")])
    data = out_json(capsys, "next", "--parallel")
    rows = {p["id"]: p for p in data["start"] + data["held"]}
    assert rows["U4"].get("unresolved") == ["templates/base.html"]
    assert run("next", "--parallel") == 0
    text = capsys.readouterr().out
    lines = [ln for ln in text.splitlines() if "templates/base.html" in ln]
    assert len(lines) == 1 and "U4" in lines[0] and "2+" in lines[0], text
