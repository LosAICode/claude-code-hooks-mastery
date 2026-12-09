"""CC72: the desk's files (``prompt_desk``): board.json every tick, sync on or off, and the inbox taken in once.

The pure tests drive ``take_in`` with recording callables; the CLI test reuses CC60's box (a fake ``claude`` under
/dev/shm). Fixed clock."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json
import os

import pytest

try:
    import prompt_desk as pdesk
except ImportError:  # before CC72: the tests fail one by one, not at collection
    pdesk = None
import prompt_asks as pa
import prompt_conduct as pcd
import prompt_sync as ps
from test_command_center_cc9 import NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_conduct import T, agent, argv_lines, auto, cand, cbox, entry, inp, set_agents  # noqa: F401

LATER = "2026-10-30T16:05:00-04:00"
EARLIER = "2026-10-30T15:00:00-04:00"


def press(d, fid, kind, at=LATER, **kw):
    (d / "inbox").mkdir(parents=True, exist_ok=True)
    path = d / "inbox" / f"{fid}.json"
    path.write_text(json.dumps({"v": 1, "id": fid, "kind": kind, "at": at, "by": "owner", **kw}))
    return path


class Rec:
    """The callables ``take_in`` is given, recording each call."""

    def __init__(self, refs=("ops/CC1", "ops/CC2"), raise_on=None):
        self.answers, self.pauses, self.ops, self.refs, self.raise_on = [], [], [], set(refs), raise_on

    def answer(self, i, t, k):
        self.answers.append((i, t, k))

    def pause_off(self):
        self.pauses.append(1)

    def queue_op(self, op, ref):
        if self.raise_on and ref == self.raise_on:
            raise OSError("config locked")
        self.ops.append((op, ref))
        return f"{op} {ref} ok"

    def known(self, ref):
        return ref in self.refs

    def take(self, d, open_ids=(), now=T):
        return pdesk.take_in(d, now, set(open_ids), self.answer, self.pause_off, self.queue_op, self.known)


def results(d):
    return json.loads((d / "results.json").read_text())


# --- board.json -----------------------------------------------------------------------------------------------------

def test_board_written_atomically_when_sync_off(cbox, tmp_path, capsys):
    """With the Artifact sync off (no ``prompts.conduct.sync``) a tick still writes board.json, 0600, through a temp
    file in the same folder; a dry run writes nothing; the tick prints one ``desk:`` line."""
    desk = tmp_path / "desk"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"]["desk"] = {"enabled": True, "dir": str(desk)}
    c["prompts"]["conduct"]["cap"] = 0  # nothing launches: only the board is under test
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    assert run("conduct", "--dry-run") == 0
    assert not (desk / "board.json").exists() and "desk: dry run" in capsys.readouterr().out
    assert run("conduct") == 0
    out = capsys.readouterr().out
    assert "Sync · off" in out and "desk: board.json written" in out
    path = desk / "board.json"
    doc = json.loads(path.read_text())
    assert doc["v"] == 1 and doc["written_at"] and isinstance(doc["board"], dict)
    assert {"modules", "proofs_owed", "last_deploy", "deploy_ready", "results"} <= set(doc)
    assert any(r["ref"] == "ops/CC99" for r in doc["board"]["start"])
    k = doc["board"]["conduct"]  # CC84: the conductor block, from the same values
    assert {x: doc["conductor"].pop(x) for x in ("settings", "readonly", "holds_24h")}["holds_24h"] == \
        {"migration": 0, "restart_deploy": 0, "paid": 0}  # CC142: the Settings tab's part
    assert doc["conductor"] == {
        "enabled": True, "auto_start": True, "auto_approve_plans": False, "cap_mode": k["mode"], "cap": k["cap"],
        "working": k["working"], "cap_max": k["cap_max"], "mem_gb": k["mem_gb"], "stops": []}
    assert "auto_start" not in k
    assert (path.stat().st_mode & 0o777) == 0o600
    assert (desk / "inbox").is_dir() and not [p for p in desk.iterdir() if p.name.endswith(".tmp")]


def test_write_board_replaces_the_file_whole(tmp_path):
    d = tmp_path / "desk"
    pdesk.write_board(d, {"v": 1, "board": {"n": 1}})
    ino = (d / "board.json").stat().st_ino
    pdesk.write_board(d, {"v": 1, "board": {"n": 2}})
    assert json.loads((d / "board.json").read_text())["board"] == {"n": 2}
    assert (d / "board.json").stat().st_ino != ino  # a new file renamed over, never rewritten in place


def test_board_text_is_redacted(tmp_path):
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2"
    pdesk.write_board(tmp_path, pdesk.doc(T, {"cards": [{"text": f"use {token} now", "who": "jane@customer.com"}]},
                                          {"modules": [{"hold": f"key sk-{'x' * 20}"}]}, []))
    raw = (tmp_path / "board.json").read_text()
    assert token not in raw and "sk-xxxx" not in raw and "jane@customer.com" not in raw
    assert "[secret]" in raw and "[email]" in raw


def test_config_is_off_unless_enabled():
    assert pdesk.config(None)["enabled"] is False
    assert pdesk.config({"desk": {"dir": "/x"}})["enabled"] is False
    assert pdesk.config({"desk": {"enabled": True}}) == {"enabled": True, "dir": pdesk.DEFAULT_DIR}


# --- the inbox ------------------------------------------------------------------------------------------------------

def test_inbox_file_applied_once_then_done(tmp_path):
    r = Rec()
    press(tmp_path, "p2", "cancel", at=LATER, ref="ops/CC1")
    press(tmp_path, "p1", "start", at=EARLIER, ref="ops/CC1")
    press(tmp_path, "q1", "queue", at=LATER.replace("16:05", "16:06"), text="close")
    (tmp_path / "inbox" / "p9.json.tmp").write_text("{")  # a write in progress
    counts = r.take(tmp_path)
    assert r.ops == [("start", "ops/CC1"), ("cancel", "ops/CC1"), ("close", ps.QUEUE_DOC)]  # oldest at first
    assert counts == {"taken": 3, "bad": 0, "failed": 0, "left": 0}
    assert sorted(p.name for p in (tmp_path / "inbox").iterdir()) == ["p1.done", "p2.done", "p9.json.tmp", "q1.done"]
    assert [x["id"] for x in results(tmp_path)] == ["p1", "p2", "q1"] and all(x["ok"] for x in results(tmp_path))
    assert r.take(tmp_path) == {"taken": 0, "bad": 0, "failed": 0, "left": 0} and len(r.ops) == 3  # nothing twice
    press(tmp_path, "p1", "start", ref="ops/CC2")  # the same id again is never applied again
    assert r.take(tmp_path)["bad"] == 1 and len(r.ops) == 3


def test_malformed_file_becomes_bad_and_is_not_applied(tmp_path):
    r = Rec()
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "torn.json").write_text("{")
    (inbox / "list.json").write_text("[1]")
    press(tmp_path, "kind", "restart", ref="ops/CC1")
    press(tmp_path, "big", "answer", ask_id="a1", answer_kind="approve", text="x" * (17 * 1024))
    press(tmp_path, "ghost", "start", ref="ops/CC404")
    press(tmp_path, "noref", "remove")
    press(tmp_path, "akind", "answer", ask_id="a1", answer_kind="rm -rf")
    press(tmp_path, "qtext", "queue", text="explode")
    press(tmp_path, "noat", "pause", at="soon")
    (inbox / "named.json").write_text(json.dumps({"v": 1, "id": "other", "kind": "pause", "at": LATER}))
    counts = r.take(tmp_path, open_ids={"a1"})
    assert counts["bad"] == 10 and counts["taken"] == 0 and counts["left"] == 0
    assert r.ops == [] and r.answers == [] and r.pauses == []
    assert len(list(inbox.glob("*.bad"))) == 10
    rows = {x["id"]: x for x in results(tmp_path)}
    assert rows["torn"]["text"] == "malformed: not JSON" and rows["ghost"]["text"] == "malformed: ref names no prompt"
    assert rows["big"]["text"].startswith("malformed: over 16 KB") and not any(x["ok"] for x in rows.values())


def test_failed_apply_leaves_file_and_names_reason(tmp_path):
    r = Rec(raise_on="ops/CC2")
    press(tmp_path, "s1", "start", ref="ops/CC1")
    stuck = press(tmp_path, "s2", "start", ref="ops/CC2")
    assert r.take(tmp_path) == {"taken": 1, "bad": 0, "failed": 1, "left": 1}
    assert stuck.exists() and r.ops == [("start", "ops/CC1")]
    (row,) = [x for x in results(tmp_path) if x["id"] == "s2"]
    assert row["ok"] is False and "kept" in row["text"] and "config locked" in row["text"]
    r.take(tmp_path)  # tried again: still one row for it, not one per tick
    assert [x["id"] for x in results(tmp_path)].count("s2") == 1
    r.raise_on = None
    assert r.take(tmp_path)["taken"] == 1 and not stuck.exists() and r.ops[-1] == ("start", "ops/CC2")
    assert [x for x in results(tmp_path) if x["id"] == "s2"][0]["ok"] is True


def test_inbox_press_ignores_start_applied_at(cbox, tmp_path, capsys):
    """An inbox Start older than the Artifact's ``start_applied_at`` mark still applies, and the mark is untouched."""
    write_prompt(cbox, "ops/Ops-CC98-Y.md", {"id": "CC98", "status": "pending", "cost": "0 credits"})
    desk = tmp_path / "desk"
    sync = tmp_path / "sync"
    sync.mkdir()
    (sync / "sync.json").write_text(json.dumps({"start_applied_at": LATER}))
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"].update(cap=0, desk={"enabled": True, "dir": str(desk)},
                                   sync={"enabled": True, "page_url": "https://claude.ai/artifact/PAGE", "dir": str(sync)})
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    press(desk, "d1", "start", at=EARLIER, ref="ops/CC98")
    assert run("conduct") == 0
    assert "1 taken in" in capsys.readouterr().out
    assert "ops/CC98" in json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]["only"]
    assert json.loads((sync / "sync.json").read_text())["start_applied_at"] == LATER
    assert (desk / "inbox" / "d1.done").exists()
    doc = json.loads((desk / "board.json").read_text())
    assert doc["results"][-1]["id"] == "d1" and doc["results"][-1]["ok"] is True


def test_answer_to_closed_ask_recorded_not_applied(tmp_path):
    r = Rec()
    press(tmp_path, "a", "answer", ask_id="gone", answer_kind="approve", text="")
    press(tmp_path, "b", "answer", at=EARLIER, ask_id="open1", answer_kind="change", text="smaller")
    press(tmp_path, "c", "answer", ask_id="open1", answer_kind="approve", text="")  # a second press, same ask
    assert r.take(tmp_path, open_ids={"open1"})["taken"] == 3
    assert r.answers == [("open1", "smaller", "change")]
    rows = {x["id"]: x for x in results(tmp_path)}
    assert rows["a"]["ok"] is False and "no longer open" in rows["a"]["text"]
    assert rows["c"]["ok"] is False and rows["b"]["ok"] is True
    assert (tmp_path / "inbox" / "a.done").exists()


def test_auto_approve_inbox_kind_calls_the_same_setter(cbox, tmp_path, capsys, monkeypatch):
    """CC77: an ``auto_approve`` press on|off goes through ``set_auto_approve_plans``, the setter ``cc conduct
    auto-approve`` calls; any other text is malformed."""
    import command_center as cc

    got, calls, r = [], [], Rec()
    pure = tmp_path / "pure"
    press(pure, "b1", "auto_approve", text="on")
    pdesk.take_in(pure, T, set(), r.answer, r.pause_off, r.queue_op, r.known, auto_approve=got.append)
    assert got == [True] and results(pure)[-1]["text"] == "auto-approve plans: ON"
    press(pure, "b2", "auto_approve", text="yes")
    pdesk.take_in(pure, T, set(), r.answer, r.pause_off, r.queue_op, r.known, auto_approve=got.append)
    assert got == [True] and "auto_approve text must be on or off" in results(pure)[-1]["text"]
    real = cc.set_auto_approve_plans
    monkeypatch.setattr(cc, "set_auto_approve_plans", lambda on: calls.append(on) or real(on))
    desk = tmp_path / "desk"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"].update(cap=0, desk={"enabled": True, "dir": str(desk)})
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    press(desk, "d1", "auto_approve", text="on")
    assert run("conduct") == 0
    assert calls == [True] and "auto-approve plans ON" in capsys.readouterr().out
    assert json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]["auto_approve_plans"] is True
    press(desk, "d2", "auto_approve", text="off")
    assert run("conduct") == 0
    assert calls == [True, False]
    assert json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]["auto_approve_plans"] is False


def desk_config(tmp_path, **conduct):
    """The box's config with the desk on; (config path, desk folder)."""
    path, desk = tmp_path / "config.json", tmp_path / "desk"
    c = json.loads(path.read_text())
    c["prompts"]["conduct"].update(desk={"enabled": True, "dir": str(desk)}, **conduct)
    path.write_text(json.dumps(c, indent=2))
    return path, desk


def test_auto_start_kind_calls_the_same_setter(cbox, tmp_path, capsys, monkeypatch):
    """CC84: an ``auto_start`` press goes through ``set_auto_start`` (``cc conduct auto-start``), in the same tick."""
    import command_center as cc

    calls, real = [], cc.set_auto_start
    monkeypatch.setattr(cc, "set_auto_start", lambda on: calls.append(on) or real(on))
    path, desk = desk_config(tmp_path, cap=0)
    before = json.loads(path.read_text())
    for fid, word, value in (("d1", "off", False), ("d2", "on", True)):
        press(desk, fid, "auto_start", text=word)
        assert run("conduct") == 0
        assert f"auto start {word.upper()}" in capsys.readouterr().out.splitlines()[0]
        after = json.loads(path.read_text())
        assert after["prompts"]["conduct"].pop("auto_start") is value and after == before
        assert json.loads((desk / "board.json").read_text())["conductor"]["auto_start"] is value
        assert results(desk)[-1]["text"] == f"auto start: {word.upper()}"
    press(desk, "d3", "auto_start", text="maybe")
    assert run("conduct") == 0
    assert calls == [False, True] and (desk / "inbox" / "d3.bad").exists()
    assert results(desk)[-1]["text"] == "malformed: auto_start text must be on or off"


def test_pause_then_resume_write_only_enabled(cbox, tmp_path, capsys):
    """CC84: ``resume`` is ``pause``'s way back, and its tick already resumes an answered session."""
    path, desk = desk_config(tmp_path, cap=0, auto_start=False)
    before = json.loads(path.read_text())
    sid = "dddd4444-0000-0000-0000-000000000004"
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "running", "session_id": sid})
    set_agents(tmp_path, [agent("cc-ops-CC99", sid, "idle")])
    pcd.save_state({"sessions": {"ops/CC99": entry("ops/CC99", sid, state="waiting_owner", at=T - 600)}})
    ask = pa.add("ops/CC99", sid, "plan", text="the plan", now=T - 60)
    press(desk, "p1", "pause")
    assert run("conduct") == 0
    paused = json.loads(path.read_text())
    assert paused["prompts"]["conduct"]["enabled"] is False
    paused["prompts"]["conduct"]["enabled"] = True
    assert paused == before
    doc = json.loads((desk / "board.json").read_text())
    assert doc["conductor"]["enabled"] is False and doc["conductor"]["auto_start"] is False
    pa.answer(ask["id"], "", "approve", now=T - 30)
    assert run("conduct") == 0 and argv_lines(tmp_path) == []  # paused: the answered session waits
    press(desk, "r1", "resume")
    assert run("conduct") == 0
    assert json.loads(path.read_text()) == before
    assert any("--resume" in x for x in argv_lines(tmp_path))
    assert json.loads((desk / "board.json").read_text())["conductor"]["enabled"] is True
    assert results(desk)[-1]["text"] == "resume: conduct ON"


@pytest.mark.parametrize("over,cfg,why", [
    ({}, {"enabled": False}, "Pause all is on: nothing starts and answered sessions wait until you resume"),
    ({}, {"auto_start": False}, "auto start is off: only prompts you Start will run"),
    ({"mem_gb": 2.1}, {}, "Memory is 2.10 GB, below the 2.5 GB floor"),
    ({"guard": "MemAvailable 1.20 GB < 1.5 GB"}, {}, "Memory is 1.20 GB, below the 1.5 GB floor"),
    ({"guard": "memory pressure avg10 25.0 > 20"}, {}, "Memory is under pressure (25.0, limit 20)"),
    ({"mem_gb": None}, {}, "Memory could not be read: nothing new starts"),
    ({"pace": 91.0}, {},
     "This week's usage is 91%, at or over the 90% limit: running sessions finish, none start"),
    ({"pace": None}, {}, "No usage data, so this week's pace is unknown: nothing new starts"),
])
def test_conductor_block_names_why_nothing_starts(over, cfg, why):
    c = auto(**cfg)
    out = pcd.decide({}, inp(**{"cfg": c, "mem_gb": 4.0, "candidates": [cand(1)], **over}))
    board = {"conduct": {"on": c["enabled"], "mode": "auto", "cap": 0, "working": 0, "waiting": 0, "cap_max": 4,
                         "mem_gb": 2.1, "auto_approve_plans": True}, "stops": ["calmed"]}
    got = pdesk.conductor(board, c["auto_start"], out["stops"])
    assert got == {"enabled": c["enabled"], "auto_start": c["auto_start"], "auto_approve_plans": True,
                   "cap_mode": "auto", "cap": 0, "working": 0, "cap_max": 4, "mem_gb": 2.1, "stops": [why]}
    assert pdesk.doc(T, board, {}, [], got)["conductor"] == got


def test_accept_drop_merge_kinds_call_the_same_functions(tmp_path, cbox, monkeypatch, capsys):
    """CC78: the three presses reach ``filed_accept`` / ``filed_drop`` / ``filed_merge``, the ones ``cc`` calls."""
    import command_center as cc

    calls = []
    monkeypatch.setattr(cc, "filed_accept", lambda v, ref: calls.append(("accept", ref)) or "ok")
    monkeypatch.setattr(cc, "filed_drop", lambda v, ref: calls.append(("drop", ref)) or "ok")

    def merge(v, ref, into):
        calls.append(("merge", ref, into))
        raise ValueError("into is closed")
    monkeypatch.setattr(cc, "filed_merge", merge)
    desk = tmp_path / "desk"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"].update(desk={"enabled": True, "dir": str(desk)}, cap=0)
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    press(desk, "a", "accept", at="2026-10-30T15:01:00-04:00", ref="ops/CC99")
    press(desk, "b", "drop", at="2026-10-30T15:02:00-04:00", ref="ops/CC99")
    press(desk, "c", "merge", at="2026-10-30T15:03:00-04:00", ref="ops/CC99", into="agents/A1")
    press(desk, "d", "merge", at="2026-10-30T15:04:00-04:00", ref="ops/CC99")
    press(desk, "e", "accept", at="2026-10-30T15:05:00-04:00", ref="ops/NOPE")
    assert run("conduct") == 0
    assert calls == [("accept", "ops/CC99"), ("drop", "ops/CC99"), ("merge", "ops/CC99", "agents/A1")]
    got = {r["id"]: (r["ok"], r["text"]) for r in results(desk)}
    assert got["a"][0] and got["b"][0] and got["c"] == (False, "merge: into is closed")
    assert "into" in got["d"][1] and got["e"] == (False, "malformed: ref names no prompt")
    assert run("accept", "ops/CC99") == 0 and calls[-1] == ("accept", "ops/CC99")


def test_decision_calls_cc71_apply_once(tmp_path, cbox, monkeypatch):
    """CC75: a ``decision`` press reaches CC71's ``write_needs_answer``: one text as ``answered: <text>``, answers per
    part as ``{n: words}``; once each; a refusal is a finished result (``.done``, ok false), not a retry."""
    import command_center as cc

    calls = []

    def wna(view, ref, words):
        calls.append((ref, words))
        if words == "answered: refuse me":
            raise ValueError(f"{ref} asks the owner nothing now")
        return f"{ref}: needs_owner ok"
    monkeypatch.setattr(cc, "write_needs_answer", wna)
    _, desk = desk_config(tmp_path, cap=0)
    press(desk, "a", "decision", at="2026-10-30T15:01:00-04:00", ref="ops/CC99", text="no longer needed (owner, desk)")
    press(desk, "b", "decision", at="2026-10-30T15:02:00-04:00", ref="ops/CC99", answers={"2": "yes", "3": "B"})
    press(desk, "c", "decision", at="2026-10-30T15:03:00-04:00", ref="ops/CC99", text="refuse me")
    assert run("conduct") == 0
    assert calls == [("ops/CC99", "answered: no longer needed (owner, desk)"),
                     ("ops/CC99", {"2": "yes", "3": "B"}), ("ops/CC99", "answered: refuse me")]
    got = {r["id"]: (r["ok"], r["text"]) for r in results(desk)}
    assert got["a"] == (True, "decision: ops/CC99: needs_owner ok") and got["b"][0] is True
    assert got["c"] == (False, "decision: ops/CC99 asks the owner nothing now")
    assert sorted(p.name for p in (desk / "inbox").iterdir()) == ["a.done", "b.done", "c.done"]
    assert run("conduct") == 0 and len(calls) == 3  # once only


def test_adopt_calls_cc70_adopt_and_refuses_a_live_holder(tmp_path, cbox, monkeypatch):
    """CC75: an ``adopt`` press goes through CC70's ``adopt_queue``; the real one refuses a prompt whose session is
    live, and the refusal is the press's result."""
    import command_center as cc

    sid = "abcd1234-0000-0000-0000-000000000098"
    write_prompt(cbox, "ops/Ops-CC98-X.md", {"id": "CC98", "status": "on-branch", "session_id": sid})
    _, desk = desk_config(tmp_path, cap=0)
    real, calls = cc.adopt_queue, []
    monkeypatch.setattr(cc, "adopt_queue", lambda v, ref, c: calls.append(ref) or real(v, ref, c))
    monkeypatch.setattr(cc, "hand_live", lambda view: {sid: {"tty": "pts/3", "name": None}})
    press(desk, "a", "adopt", ref="ops/CC98")
    assert run("conduct") == 0
    assert calls == ["ops/CC98"]
    (row,) = results(desk)
    assert row["ok"] is False and row["text"].startswith("adopt: ") and "abcd1234" in row["text"]
    assert (pcd.load_state().get("adopt") or []) == [] and (desk / "inbox" / "a.done").exists()
    monkeypatch.setattr(cc, "adopt_queue", lambda v, ref, c: calls.append(ref) or f"adopt {ref}: the next tick will x\n  y")
    press(desk, "b", "adopt", ref="ops/CC98")
    assert run("conduct") == 0
    assert calls == ["ops/CC98", "ops/CC98"] and results(desk)[-1]["text"] == "adopt ops/CC98: the next tick will x"
    assert run("conduct") == 0 and len(calls) == 2


def test_deploy_request_writes_a_note_and_runs_nothing(tmp_path, cbox, monkeypatch, capsys):
    """CC75: Request deploy writes one owner note (``deploys/desk_asks.jsonl``): no request row, no restart; ``requests``
    lists it and board.json carries it until the next deploy record."""
    import subprocess

    import prompt_requests as pq

    _, desk = desk_config(tmp_path, cap=0)
    real, argvs = subprocess.run, []
    monkeypatch.setattr(subprocess, "run", lambda argv, *a, **k: argvs.append(list(argv)) or real(argv, *a, **k))
    press(desk, "d", "deploy_request", text="ship CC75 please")
    assert run("conduct") == 0
    assert pq.load() == []  # no request row
    (ask,) = pq.desk_asks()
    assert ask["text"] == "ship CC75 please" and ask["by"] == "desk"
    assert not [a for a in argvs if any(w in " ".join(map(str, a)) for w in ("systemctl", "restart", "deploy-run"))]
    (row,) = results(desk)
    assert row["ok"] and row["text"].startswith("the owner asked for a deploy from the desk at ")
    doc = json.loads((desk / "board.json").read_text())
    assert doc["deploy_asked"]["line"] == pq.desk_ask_line(ask) and doc["deploy_asked"]["n"] == 1
    capsys.readouterr()
    assert run("requests") == 0
    assert pq.desk_ask_line(ask) in capsys.readouterr().out
    rec = pq.deploys_dir() / "20991231T000000-ok.json"
    rec.write_text(json.dumps({"id": "x", "started": ask["at"] + 1, "end": ask["at"] + 2, "result": "ok"}))
    assert run("conduct") == 0
    assert json.loads((desk / "board.json").read_text())["deploy_asked"] is None  # a deploy ran since


@pytest.mark.parametrize("kind,kw,why", [
    ("decision", {"ref": "ops/CC1", "text": "x", "into": "ops/CC2"}, "unknown field into"),
    ("adopt", {"ref": "ops/CC1", "text": "x"}, "unknown field text"),
    ("deploy_request", {"ref": "ops/CC1"}, "unknown field ref"),
    ("decision", {"ref": "ops/CC1", "text": "x", "answers": {"1": "y"}}, "a decision carries text or answers"),
    ("decision", {"ref": "ops/CC1"}, "a decision carries text or answers"),
    ("decision", {"ref": "ops/CC1", "answers": {"one": "y"}}, "an answer names a part by its number"),
    ("decision", {"ref": "ops/CC1", "answers": {"2": " "}}, "answer 2 is empty"),
    ("decision", {"ref": "ops/NOPE", "text": "x"}, "ref names no prompt"),
    ("adopt", {}, "missing ref"),
])
def test_unknown_new_kind_field_is_bad(tmp_path, kind, kw, why):
    """CC75: the three new kinds refuse any field outside their own (and a malformed decision); nothing is applied.
    An old kind keeps its CC72 shape: an extra field there is still taken."""
    r, seen = Rec(), []
    press(tmp_path, "n", kind, **kw)
    counts = pdesk.take_in(tmp_path, T, set(), r.answer, r.pause_off, r.queue_op, r.known,
                           decision=lambda *a: seen.append(a) or (True, "x"),
                           adopt=lambda *a: seen.append(a) or (True, "x"),
                           deploy_request=lambda *a: seen.append(a) or (True, "x"))
    assert counts["bad"] == 1 and seen == [] and (tmp_path / "inbox" / "n.bad").exists()
    assert results(tmp_path)[-1]["text"].startswith(f"malformed: {why}")
    press(tmp_path, "o", "start", ref="ops/CC1", extra="kept as before")
    assert r.take(tmp_path)["taken"] == 1 and r.ops == [("start", "ops/CC1")]


def test_board_filed_rows_are_redacted_and_capped(tmp_path, cbox):
    desk = tmp_path / "desk"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"].update(desk={"enabled": True, "dir": str(desk)}, cap=0)
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2"
    meta = {"status": "pending", "cost": "0 credits", "filed_by": "s-abc", "accepted": "no"}
    write_prompt(cbox, "ops/Ops-F1-X.md", {"id": "F1", **meta},
                 f"# Fix\n\n## Evidence\nkey {token} jane@customer.com " + "x" * 30000 + "\n")
    write_prompt(cbox, "ops/Ops-F2-X.md", {"id": "F2", **meta},
                 "# Fix\n\n## Evidence\nred\n\n## Tests\nFails first: `tests/test_x.py::test_y`\n")
    write_prompt(cbox, "ops/Ops-F3-X.md", {"id": "F3", **meta, "filed_by": "s-def", "accepted": "yes"})
    assert run("conduct") == 0
    rows = {r["ref"]: r for r in json.loads((desk / "board.json").read_text())["board"]["filed"]}
    assert set(rows) == {"ops/F1", "ops/F2"}
    assert set(rows["ops/F1"]) == {"ref", "title", "filed_by", "at", "evidence", "cost", "auto"}
    ev = rows["ops/F1"]["evidence"]
    assert token not in ev and "jane@" not in ev and len(ev) <= 4000
    assert rows["ops/F1"]["auto"] == "" and rows["ops/F2"]["auto"] == "auto: bug fix with a repro test"


def test_pause_press_turns_the_conductor_off(tmp_path):
    r = Rec()
    press(tmp_path, "p", "pause")
    r.take(tmp_path)
    assert r.pauses == [1] and results(tmp_path)[0]["text"] == "pause: conduct OFF"


def test_done_and_bad_files_older_than_14_days_are_removed(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    old, new = inbox / "o.done", inbox / "n.bad"
    old.write_text("{}")
    new.write_text("{}")
    os.utime(old, (T - 15 * 86400, T - 15 * 86400))
    os.utime(new, (T - 86400, T - 86400))
    assert pdesk.prune(inbox, T) == 1 and not old.exists() and new.exists()


def test_results_keep_the_last_50(tmp_path):
    r = Rec()
    for i in range(55):
        press(tmp_path, f"x{i:02d}", "start", at=f"2026-10-30T15:{i:02d}:00-04:00", ref="ops/CC1")
    r.take(tmp_path)
    got = results(tmp_path)
    assert len(got) == 50 and got[0]["id"] == "x05" and got[-1]["id"] == "x54"


# --- CC142: the setting press and the conductor block's settings -------------------------------------------------------

def test_setting_press_goes_through_the_callback(tmp_path):
    r, seen = Rec(), []
    assert pdesk.SETTING_KEYS == ("auto_start", "auto_approve_plans", "enabled", "auto_approve_holds.migration",
                                  "auto_approve_holds.restart_deploy", "auto_approve_holds.paid")
    for i, key in enumerate(pdesk.SETTING_KEYS):
        press(tmp_path, f"s{i}", "setting", key=key, value=bool(i % 2))
    counts = pdesk.take_in(tmp_path, T, set(), r.answer, r.pause_off, r.queue_op, r.known,
                           setting=lambda k, v: seen.append((k, v)) or (True, f"{k}: {'ON' if v else 'OFF'}"))
    assert counts["taken"] == 6 and counts["bad"] == 0
    assert seen == [(k, bool(i % 2)) for i, k in enumerate(pdesk.SETTING_KEYS)]
    assert results(tmp_path)[-1]["text"] == "auto_approve_holds.paid: ON" and results(tmp_path)[-1]["ok"] is True
    press(tmp_path, "n1", "setting", key="auto_start", value=True)
    assert r.take(tmp_path)["taken"] == 1  # no callback: recorded, not applied
    assert results(tmp_path)[-1] | {"applied_at": ""} == {"id": "n1", "kind": "setting", "at": LATER, "applied_at": "",
                                                          "ok": False, "text": "setting: not available here"}


@pytest.mark.parametrize("kw,why", [
    ({"key": "cap", "value": True}, "setting key is not allowed"),
    ({"key": "plan_model", "value": False}, "setting key is not allowed"),
    ({"key": "auto_approve_holds", "value": False}, "setting key is not allowed"),
    ({"value": False}, "setting key is not allowed"),
    ({"key": "auto_start", "value": "off"}, "setting value must be true or false"),
    ({"key": "auto_start", "value": 0}, "setting value must be true or false"),
    ({"key": "auto_start"}, "setting value must be true or false"),
    ({"key": "auto_start", "value": True, "text": "on"}, "unknown field text"),
    ({"key": "auto_start", "value": True, "ref": "ops/CC1"}, "unknown field ref"),
])
def test_bad_setting_press_is_bad_and_calls_nothing(tmp_path, kw, why):
    r, seen = Rec(), []
    press(tmp_path, "s", "setting", **kw)
    counts = pdesk.take_in(tmp_path, T, set(), r.answer, r.pause_off, r.queue_op, r.known,
                           setting=lambda *a: seen.append(a) or (True, "x"))
    assert counts["bad"] == 1 and seen == [] and (tmp_path / "inbox" / "s.bad").exists()
    assert results(tmp_path)[-1]["text"].startswith(f"malformed: {why}")


def test_apply_rechecks_the_setting_whitelist():
    seen = []
    ok, text = pdesk.apply({"kind": "setting", "key": "cap", "value": True}, set(), None, None, None,
                           setting=lambda *a: seen.append(a) or (True, "x"))
    assert not ok and seen == [] and "not allowed" in text


SETTINGS = {"settings": {"enabled": True, "auto_start": False, "auto_approve_plans": True,
                         "auto_approve_holds": {"migration": False, "restart_deploy": True, "paid": True}},
            "readonly": {"plan_model": "claude-fable-5-2", "build_model": "claude-opus-5-5", "build_effort": "medium",
                         "cap_mode": "fixed", "cap": 4},
            "holds_24h": {"migration": 2, "restart_deploy": 0, "paid": 1}}


def test_conductor_block_carries_settings_only_when_given():
    board = {"conduct": {"on": True, "mode": "fixed", "cap": 4, "working": 1, "waiting": 0, "cap_max": 4,
                         "mem_gb": 6.0, "auto_approve_plans": True}}
    old = pdesk.conductor(board, False, ["s"])
    assert set(old) == {"enabled", "auto_start", "cap_mode", "stops", "auto_approve_plans", "cap", "working",
                        "cap_max", "mem_gb"}
    got = pdesk.conductor(board, False, ["s"], settings=SETTINGS)
    assert {k: got.pop(k) for k in ("settings", "readonly", "holds_24h")} == SETTINGS and got == old
    c = pcd.config({"conduct": {"enabled": True, "auto_start": False, "auto_approve_plans": True,
                                "auto_approve_holds": {"migration": False}}})
    assert pdesk.settings_block(c, {"migration": 2, "restart_deploy": 0, "paid": 1}) == SETTINGS


def test_readonly_cap_is_the_cap_in_use():
    """CC142 fix: in auto mode the config's fixed cap (1) is not the cap in use (the board's 10)."""
    board = {"conduct": {"on": True, "mode": "auto", "cap": 10, "working": 1, "waiting": 0, "cap_max": 10,
                         "mem_gb": 6.0, "auto_approve_plans": True}}
    c = pcd.config({"conduct": {"cap": 1, "cap_mode": "auto"}})
    got = pdesk.conductor(board, True, [], settings=pdesk.settings_block(c, {}))
    assert (got["readonly"]["cap"], got["readonly"]["cap_mode"]) == (10, "auto") == (got["cap"], got["cap_mode"])
    assert set(got["readonly"]) == {"plan_model", "build_model", "build_effort", "cap_mode", "cap"}


def test_setting_press_in_a_tick_writes_one_key_and_the_board_shows_it(cbox, tmp_path, capsys, monkeypatch):
    import command_center as cc

    path, desk = desk_config(tmp_path, cap=0)
    before = json.loads(path.read_text())
    calls, real = [], cc.set_conduct_setting
    monkeypatch.setattr(cc, "set_conduct_setting", lambda k, v: calls.append((k, v)) or real(k, v))
    press(desk, "h1", "setting", key="auto_approve_holds.paid", value=False)
    assert run("conduct") == 0
    after = json.loads(path.read_text())
    assert after["prompts"]["conduct"].pop("auto_approve_holds") == {"paid": False} and after == before
    assert calls == [("auto_approve_holds.paid", False)] and results(desk)[-1]["ok"] is True
    assert results(desk)[-1]["text"].endswith(": OFF")
    k = json.loads((desk / "board.json").read_text())["conductor"]
    assert k["settings"]["auto_approve_holds"] == {"migration": True, "restart_deploy": True, "paid": False}
    assert k["holds_24h"] == {"migration": 0, "restart_deploy": 0, "paid": 0}
    assert set(k["readonly"]) == {"plan_model", "build_model", "build_effort", "cap_mode", "cap"}
    assert k["readonly"]["cap"] == 0
    press(desk, "e1", "setting", key="enabled", value=False)  # Pause all's path, for this tick too
    assert run("conduct") == 0
    assert json.loads(path.read_text())["prompts"]["conduct"]["enabled"] is False
    k = json.loads((desk / "board.json").read_text())["conductor"]
    assert k["enabled"] is False and k["settings"]["enabled"] is False
    press(desk, "e2", "setting", key="enabled", value=True)
    assert run("conduct") == 0
    assert json.loads((desk / "board.json").read_text())["conductor"]["settings"]["enabled"] is True
