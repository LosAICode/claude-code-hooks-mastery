"""CC43: one landing reads each store once (requests, unit map, Claude's session files); tracker files of sessions
ended over 7 days ago stay closed unless a prompt names them; the landing cache drops ``files`` no landing uses;
``tidy`` reports claims whose holder ended over a day ago (report only)."""
import json
import os
from datetime import datetime, timedelta

import pytest

import command_center as cc
import prompt_center as pc
import prompt_deploy as pd
import prompt_requests as pq
from conftest import commit_file, git

NOW_DT = datetime(2026, 11, 14, 11, 0)
NOW = NOW_DT.isoformat(timespec="seconds")
ROOT = "docs/Prompts"
UNIT_MAP = {"groups": {"web": ["ngs"]}, "rules": [{"paths": ["modules/**"], "units": ["web"]}],
            "deploy": {"order": ["web"], "restart": {"*": "systemctl restart {unit}"}, "guards": []}}


def iso(**ago):
    return (NOW_DT - timedelta(**ago)).astimezone().isoformat(timespec="seconds")


def write_prompt(r, folder, ident, status, **meta):
    rel = f"{ROOT}/{folder}/Pending/{folder}-{ident}-Item.md"
    lines = [f"id: {ident}", f"status: {status}", *(f"{k}: {v}" for k, v in meta.items())]
    (r / rel).parent.mkdir(parents=True, exist_ok=True)
    (r / rel).write_text("---\n" + "\n".join(lines) + f"\n---\n# {ident}: item {ident}\n")
    return rel


@pytest.fixture
def box(tmp_path, monkeypatch):
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit_file(r, "README.md", "x", "init", when="2026-11-01T08:00:00")
    commit_file(r, "scripts/deploy_units.json", json.dumps(UNIT_MAP), "map", when="2026-11-01T08:00:01")
    sha = commit_file(r, "modules/a.py", "a", "a", when="2026-11-10T08:00:00")[:9]
    wt = tmp_path / "wt-old"
    git(r, "worktree", "add", "-q", "--detach", str(wt))
    (wt / "edit1.py").write_text("1")
    (wt / "edit2.py").write_text("2")
    rels = {
        "old": write_prompt(r, "Ops", "X1", "running", session_id="old00000-1111"),     # holder ended 25 h ago
        "recent": write_prompt(r, "Ops", "X2", "running", session_id="new00000-2222"),  # ended 2 h ago
        "live": write_prompt(r, "Ops", "X3", "running", session_id="live0000-3333"),
        "ship": write_prompt(r, "Ops", "S1", "on-main", commits=f"[{sha}]"),
    }
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "prompts", env={"GIT_AUTHOR_DATE": "2026-11-12T00:00:00",
                                                  "GIT_COMMITTER_DATE": "2026-11-12T00:00:00"})
    tracker = tmp_path / "tracker"
    tracker.mkdir()
    sessions = [
        {"session_id": "old00000-1111", "state": "ended", "last_seen": iso(hours=25), "prompt_file": rels["old"],
         "worktree": str(wt)},
        {"session_id": "new00000-2222", "state": "ended", "last_seen": iso(hours=2), "prompt_file": rels["recent"]},
        {"session_id": "live0000-3333", "state": "working", "last_seen": iso(minutes=1), "prompt_file": rels["live"]},
        {"session_id": "ancient0-4444", "state": "ended", "last_seen": iso(days=9), "task": "look at things"},
        {"session_id": "named000-5555", "state": "ended", "last_seen": iso(days=9)},
    ]
    for s in sessions:
        (tracker / f"{s['session_id']}.json").write_text(json.dumps(s))
    week_ago = (NOW_DT - timedelta(days=8)).timestamp()
    for sid in ("ancient0-4444", "named000-5555", "old00000-1111"):  # old00000 is named by X1: still read
        os.utime(tracker / f"{sid}.json", (week_ago, week_ago))
    write_prompt(r, "Ops", "X4", "on-branch", session_id="named000-5555")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "x4")
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tracker))
    claude = tmp_path / "claude-sessions"
    claude.mkdir()
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(claude))
    (tmp_path / "config.json").write_text(json.dumps(
        {"prompts": {"repo": str(r), "root": ROOT, "unit_map": "scripts/deploy_units.json"}}))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("CC_MORNING_DIR", str(tmp_path / "morning"))
    monkeypatch.setenv("CC_LANDING_CACHE", "off")
    monkeypatch.setattr(pd, "unit_started", lambda u: int(datetime(2026, 11, 1).timestamp()))
    pq.add("ops/S1", "ship it", "req00000-dddd", NOW_DT.timestamp() - 3600, verify="PASS", proof_cost=0)
    return {"repo": r, "tracker": tracker, "wt": wt, "rels": rels}


def view(**kw):
    return cc.View(cc.load_config(), NOW_DT.timestamp(), **kw)


def counting(monkeypatch, mod, name):
    calls = []
    real = getattr(mod, name)

    def fake(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(mod, name, fake)
    return calls


# --- Do 2/3: one landing reads each store once ------------------------------------------------------------------


def test_one_landing_loads_requests_unit_map_and_sessions_once(box, monkeypatch, capsys):
    reqs = counting(monkeypatch, pq, "load")
    umap = counting(monkeypatch, pd, "load_map")
    scans = counting(monkeypatch, pc, "claude_sessions")
    assert cc.main(["--now", NOW]) == 0
    assert (len(reqs), len(umap), len(scans)) == (1, 1, 1)


def test_the_full_view_also_loads_each_once(box, monkeypatch, capsys):
    reqs = counting(monkeypatch, pq, "load")
    umap = counting(monkeypatch, pd, "load_map")
    scans = counting(monkeypatch, pc, "claude_sessions")
    assert cc.main(["--now", NOW, "--full"]) == 0
    assert (len(reqs), len(umap), len(scans)) == (1, 1, 1)


# --- Do 4: fewer tracker files ----------------------------------------------------------------------------------


def opened_tracker_files(monkeypatch, tracker):
    seen = []
    real = open

    def spy(path, *a, **k):
        if str(path).startswith(str(tracker)):
            seen.append(os.path.basename(str(path)))
        return real(path, *a, **k)

    monkeypatch.setattr("builtins.open", spy)
    return seen


def test_tracker_files_older_than_7_days_are_not_opened_unless_a_prompt_names_them(box, monkeypatch):
    seen = opened_tracker_files(monkeypatch, box["tracker"])
    v = view()
    assert "ancient0-4444.json" not in seen
    assert {"named000-5555.json", "old00000-1111.json", "new00000-2222.json", "live0000-3333.json"} <= set(seen)
    assert "ancient0-4444" not in {s["session_id"] for s in v.sessions}


def test_all_reads_every_tracker_file(box, monkeypatch):
    seen = opened_tracker_files(monkeypatch, box["tracker"])
    v = view(all_sessions=True)
    assert "ancient0-4444.json" in seen
    assert "ancient0-4444" in {s["session_id"] for s in v.sessions}


def test_load_sessions_default_still_reads_everything(box):
    assert len(pc.load_sessions(box["tracker"])) == 5


# --- Do 5: cache hygiene ----------------------------------------------------------------------------------------


def test_cache_save_drops_files_no_landing_entry_references(tmp_path):
    path = tmp_path / "landing.json"
    old = pd.AnswerCache(path)  # an earlier run cached two commits' files
    old.put_files("/r", "a" * 40, ["x.py"])
    old.put_files("/r", "b" * 40, ["y.py"])
    old.save()
    c = pd.AnswerCache(path)  # this run: a landed; c is a running prompt's commit it looked up; b is gone
    sec = c.section("/r", {"tip1": 0})
    c.put(sec, "landing", "abc", {"sha": "a" * 40, "landed": 1, "files": ["x.py"]})
    c.put_files("/r", "c" * 40, ["z.py"])
    c.save()
    files = json.loads(path.read_text())["files"]["/r"]
    assert sorted(files) == ["a" * 40, "c" * 40]


def test_cache_save_by_a_run_that_never_used_files_prunes_nothing(tmp_path):
    path = tmp_path / "landing.json"
    old = pd.AnswerCache(path)
    old.put_files("/r", "b" * 40, ["y.py"])
    old.save()
    c = pd.AnswerCache(path)
    c.put(c.section("/r", {"tip1": 0}), "landing", "abc", {"sha": "a" * 40, "landed": 1, "files": []})
    c.save()
    assert list(json.loads(path.read_text())["files"]["/r"]) == ["b" * 40]


def test_cache_save_keeps_files_a_landing_entry_names_by_short_ref(tmp_path):
    path = tmp_path / "landing.json"
    c = pd.AnswerCache(path)
    sec = c.section("/r", {"tip1": 0})
    c.put(sec, "landing", "abc1234", {"sha": "abc1234" + "0" * 33, "landed": 1, "files": []})
    c.put_files("/r", "abc1234", ["x.py"])  # touched() keys by the ref a prompt lists
    c.save()
    assert "abc1234" in json.loads(path.read_text())["files"]["/r"]


# --- Do 6: stale claims -----------------------------------------------------------------------------------------


def test_tidy_dry_lists_a_claim_whose_holder_ended_25h_ago_not_2h(box, capsys):
    capsys.readouterr()
    assert cc.main(["--now", NOW, "tidy", "--dry-run"]) == 0
    out = capsys.readouterr().out
    lines = [x for x in out.splitlines() if "ops/X" in x and "ended" in x]
    assert any("ops/X1" in x for x in lines), out
    assert not any("ops/X2" in x or "ops/X3" in x for x in lines), out
    x1 = next(x for x in lines if "ops/X1" in x)
    assert "2 uncommitted" in x1 and "old00000" in x1, x1
    assert "claim ops/X1 --session <yours>" in out
    assert (box["wt"] / "edit1.py").exists()  # report only: nothing touched
    text = (box["repo"] / box["rels"]["old"]).read_text()
    assert "status: running" in text and "session_id: old00000-1111" in text


def test_stale_claims_rows(box):
    rows = cc.stale_claims(view())
    assert [r["ref"] for r in rows] == ["ops/X1"]
    assert rows[0]["edits"] == 2


def test_landing_stalled_count_says_how_many_holders_ended(box, capsys):
    capsys.readouterr()
    assert cc.main(["--now", NOW]) == 0
    out = capsys.readouterr().out
    assert "2 stalled (1 ended)" in out, out
    capsys.readouterr()
    assert cc.main(["--now", NOW, "work"]) == 0
    assert "1 holder ended > 1 d: tidy names it" in capsys.readouterr().out


def test_done_and_deployed_prompts_do_not_keep_old_tracker_files_open(box, monkeypatch):
    write_prompt(box["repo"], "Ops", "X5", "done", session_id="ancient0-4444")
    git(box["repo"], "add", "-A")
    git(box["repo"], "commit", "-q", "-m", "x5")
    seen = opened_tracker_files(monkeypatch, box["tracker"])
    view()
    assert "ancient0-4444.json" not in seen


def test_lock_holders_share_one_session_scan(box, monkeypatch):
    import prompt_ready as pr

    scans = counting(monkeypatch, pc, "claude_sessions")
    monkeypatch.setattr(pr, "_SESSIONS_MEMO", [0.0, None, None])
    for pid in (1, 2, 3, 4):
        pr._session_of(pid)
    assert len(scans) == 1
