# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC41: writes that cannot undo another session's work. `set` and `claim` against a live holder need --force "<why>";
every backward move on the status order needs --force; sbx-path reserves its number; --notes appends; the
Pending/Completed move and _moved.json are written under locks; the status shown is the status written, even when the
frontmatter is longer than the 4096-byte head (live 11-14: Security L33 read as pending)."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import command_center as cc
import prompt_center as pc
import prompt_inbox as pin
from conftest import commit_file, git
from test_command_center_cc18 import out_of
from test_prompt_join import NOW, session, write_sessions
from test_prompt_status_folders import ROOT, run, spec_of, tree  # noqa: F401  (tree: fixture)

ME = "me410000-0000-0000-0000-000000000001"
LIVE = "live4100-0000-0000-0000-000000000002"
GONE = "gone4100-0000-0000-0000-000000000003"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "command_center.py"


def put(repo, ident, status, holder=None, folder="Pending", **meta):
    lines = [f"status: {status}", f"id: {ident}", f"order: {ident[1:]}"]
    lines += [f"session_id: {holder}"] if holder else []
    lines += [f"{k}: {v}" for k, v in meta.items()]
    rel = f"{ROOT}/Alpha/{folder}/Alpha-{ident}-Item.md"
    commit_file(repo, rel, "---\n" + "\n".join(lines) + f"\n---\n# {ident}: item\n", ident, when="2020-01-02T00:00:00")
    return rel


def meta(repo, rel):
    path = Path(repo) / rel
    if not path.exists():
        path = Path(repo) / pc.moved_map(spec_of(repo)).get(rel, rel)
    return pc.parse_frontmatter(path.read_text())[0]


def head(repo):
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def box(tree, monkeypatch):
    tracker = Path(os.environ["SESSION_TRACKER_DIR"])
    write_sessions(tracker, [session(LIVE), session(ME)])
    monkeypatch.setenv("CLAUDE_SESSION_ID", ME)
    return tree


# --- Do 1.1 / 3: a live holder's prompt ---------------------------------------------------------------------


def test_set_by_a_non_holder_is_refused_and_changes_nothing(box, capsys):
    rel = put(box, "H1", "on-main", LIVE)
    before, sha = (box / rel).read_bytes(), head(box)
    capsys.readouterr()
    assert run("set", rel, "deployed", "--no-commit") == 2
    err = capsys.readouterr().err
    assert "live4100" in err and "--force" in err
    assert (box / rel).read_bytes() == before and head(box) == sha
    assert not pin.load(LIVE)  # the refused holder gets nothing


def test_a_forced_set_goes_through_writes_the_why_and_tells_the_holder(box, capsys):
    rel = put(box, "H2", "on-main", LIVE)
    out_of(capsys, "set", rel, "deployed", "--force", "the owner said so", "--no-commit")
    m = meta(box, rel)
    assert m["status"] == "deployed"
    assert "forced by me410000 over live4100: the owner said so" in m["notes"]
    rows = pin.load(LIVE)
    assert rows and rows[-1]["kind"] == "forced" and "the owner said so" in rows[-1]["text"]


def test_the_holder_itself_and_a_prompt_with_no_live_holder_are_settable(box, capsys, monkeypatch):
    gone = put(box, "H3", "on-main", GONE)
    out_of(capsys, "set", gone, "deployed", "--no-commit")
    assert meta(box, gone)["status"] == "deployed"
    held = put(box, "H4", "on-main", LIVE)
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE)
    out_of(capsys, "set", held, "deployed", "--no-commit")
    assert meta(box, held)["status"] == "deployed"


# --- Do 1.2 / 2: one status order ---------------------------------------------------------------------------


@pytest.mark.parametrize("old,new", [("on-main", "on-branch"), ("deployed", "on-main"), ("done", "on-branch"),
                                     ("on-branch", "running"), ("superseded", "on-main")])
def test_every_backward_move_needs_force(box, capsys, old, new):
    rel = put(box, "B1", old, GONE)
    capsys.readouterr()
    assert run("set", rel, new, "--no-commit") == 2
    assert "--force" in capsys.readouterr().err and meta(box, rel)["status"] == old
    out_of(capsys, "set", rel, new, "--force", "set by mistake", "--no-commit")
    assert meta(box, rel)["status"] == new and "set by mistake" in meta(box, rel)["notes"]


@pytest.mark.parametrize("old,new", [("running", "pending"), ("on-main", "blocked"), ("done", "blocked"),
                                     ("on-branch", "skipped"), ("deployed", "superseded"), ("on-branch", "on-main")])
def test_forward_and_sideways_moves_pass(box, capsys, old, new):
    rel = put(box, "B2", old, GONE)
    out_of(capsys, "set", rel, new, "--no-commit")
    assert meta(box, rel)["status"] == new


def test_one_order_one_closed():
    assert pc.STATUSES == pc.ORDER + pc.SIDE
    assert set(pc.CLOSED) == {"done", "skipped", "superseded"}
    import prompt_plan as pp
    import prompt_requests as pq
    assert pp._CLOSED is pc.CLOSED and pq.REQUEST_CLOSED == ("done",) and not hasattr(pq, "CLOSED")
    assert pc.is_backward("on-main", "on-branch") and not pc.is_backward("running", "pending")
    assert not pc.is_backward("on-main", "on-main")


# --- Do 1.3 / 4: sbx-path reserves --------------------------------------------------------------------------


def _sbx_env(tmp_path):
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["sbx_root"] = str(tmp_path / "sbx")
    (tmp_path / "config.json").write_text(json.dumps(c))
    (tmp_path / "sbx").mkdir(exist_ok=True)
    return {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}


def test_three_concurrent_sbx_paths_are_three_paths(box, tmp_path):
    put(box, "S1", "running", ME)
    env = _sbx_env(tmp_path)
    cmd = [sys.executable, str(SCRIPT), "--now", NOW.isoformat(timespec="seconds"), "sbx-path", "alpha/S1"]
    procs = [subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(3)]
    outs = [p.communicate(timeout=60) for p in procs]
    assert [p.returncode for p in procs] == [0, 0, 0], outs
    paths = sorted(o.strip() for o, _ in outs)
    assert paths == [str(tmp_path / "sbx" / f"sbx-alpha-S1-{n}") for n in (1, 2, 3)]


def test_a_stale_reservation_with_no_copy_is_reused_a_fresh_one_is_not(box, tmp_path, capsys):
    put(box, "S2", "running", ME)
    _sbx_env(tmp_path)
    res = Path(os.environ["SESSION_TRACKER_DIR"]) / "sbx-reservations"
    (res / "sbx-alpha-S2-1").mkdir(parents=True)
    old = time.time() - 25 * 3600
    os.utime(res / "sbx-alpha-S2-1", (old, old))
    assert out_of(capsys, "sbx-path", "alpha/S2").strip() == str(tmp_path / "sbx" / "sbx-alpha-S2-1")
    assert out_of(capsys, "sbx-path", "alpha/S2").strip() == str(tmp_path / "sbx" / "sbx-alpha-S2-2")


def test_done_removes_the_prompts_reservations(box, tmp_path, capsys):
    rel = put(box, "S3", "deployed", ME, proof="x")
    _sbx_env(tmp_path)
    out_of(capsys, "sbx-path", "alpha/S3")
    res = Path(os.environ["SESSION_TRACKER_DIR"]) / "sbx-reservations"
    assert (res / "sbx-alpha-S3-1").is_dir()
    out_of(capsys, "set", rel, "done", "--no-commit")
    assert not (res / "sbx-alpha-S3-1").exists()


# --- Do 1.4 / 5: notes --------------------------------------------------------------------------------------


def test_notes_append_and_replace_notes_replaces(box, capsys):
    rel = put(box, "N1", "running", ME, notes="old line")
    out_of(capsys, "set", rel, "on-branch", "--notes", "x", "--no-commit")
    assert meta(box, rel)["notes"] == "old line; 2026-10-30: x"
    out = out_of(capsys, "set", rel, "on-branch", "--replace-notes", "y", "--no-commit")
    assert meta(box, rel)["notes"] == "y" and "old line; 2026-10-30: x" in out


# --- Do 1.5 / 3: claim against a live holder ----------------------------------------------------------------


def test_claim_against_a_live_holder_needs_force(box, capsys):
    rel = put(box, "C1", "blocked", LIVE)
    capsys.readouterr()
    assert run("claim", rel, "--session", ME, "--no-commit") == 2
    assert "live4100" in capsys.readouterr().err and meta(box, rel)["session_id"] == LIVE
    out_of(capsys, "claim", rel, "--session", ME, "--force", "handed over in chat", "--no-commit")
    m = meta(box, rel)
    assert m["status"] == "running" and m["session_id"] == ME and "handed over in chat" in m["notes"]
    assert any(r["kind"] == "forced" for r in pin.load(LIVE))


# --- Do 1.6 / 6: _moved.json under a lock -------------------------------------------------------------------


def test_two_concurrent_moves_keep_both_moved_entries(box, monkeypatch):
    a, b = put(box, "M1", "on-main"), put(box, "M2", "on-main")
    real = pc.moved_map

    def slow(spec):
        got = real(spec)
        time.sleep(0.4)  # both read before either writes, as two `set … done` at once
        return got
    monkeypatch.setattr(pc, "moved_map", slow)
    spec = spec_of(box, status_folders=True)
    errs = []

    def move(rel):
        try:
            pc.place(spec, rel, "done")
        except Exception as e:  # noqa: BLE001 - reported below
            errs.append(e)
    ts = [threading.Thread(target=move, args=(r,)) for r in (a, b)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs
    moved = json.loads((box / ROOT / "_moved.json").read_text())
    assert moved[a].endswith("Completed/Alpha-M1-Item.md") and moved[b].endswith("Completed/Alpha-M2-Item.md")


# --- Do 7: the status shown is the status written -----------------------------------------------------------

LONG = "x" * 4500


def test_a_long_frontmatter_deployed_prompt_with_a_live_holder_reads_deployed(box, capsys, monkeypatch):
    rel = put(box, "L1", "deployed", LIVE, notes=LONG, commits="[abc1234]",
              stages='{"on-main": "2026-10-29T10:00:00", "deployed": "2026-10-30T09:00:00"}',
              tests="PASS · x · abc1234")
    view = cc.View(cc.load_config(), NOW.timestamp())
    p = next(q for q in view.prompts if q.rel == rel)
    assert p.status == "deployed" and view.status_of(p) == "deployed"
    assert pc.status_label(p, view.runs_of(p), view.live) == "deployed · session live"
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE)
    out_of(capsys, "set", rel, "done", "--expect-status", "deployed", "--no-deploy", "tooling", "--proof", "p",
           "--no-commit")
    m = meta(box, rel)
    assert m["status"] == "done" and m["commits"] == ["abc1234"] and m["tests"] == "PASS · x · abc1234"
    assert set(m["stages"]) == {"on-main", "deployed", "done"} and m["notes"] == LONG


def test_a_pending_prompt_with_a_live_holder_shows_pending_with_a_marker(box):
    rel = put(box, "L2", "pending", LIVE)
    view = cc.View(cc.load_config(), NOW.timestamp())
    p = next(q for q in view.prompts if q.rel == rel)
    assert view.status_of(p) == "pending" and pc.status_label(p, view.runs_of(p), view.live) == "pending · session live"
