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
import prompt_sync as ps
from test_command_center_cc9 import NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_conduct import T, cbox  # noqa: F401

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
