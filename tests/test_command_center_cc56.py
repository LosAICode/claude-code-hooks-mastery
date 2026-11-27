# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC56 (owner 11-27: see what's next without typing /cc-status): ``<tracker>/next.json`` is written by set, run and
request (and ``next-cache``); the status line renders a ``next:`` segment from it (``stale`` past 30 min, nothing
without it); each owner change is pushed once, through ``notify_cmd`` or the owner inbox, never twice."""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

import pytest

import prompt_inbox as pin
import prompt_next as pn
from test_prompt_join import NOW
from test_prompt_status_folders import run, tree  # noqa: F401  (fixture)

LINE = Path(__file__).resolve().parent.parent / ".claude" / "status_lines" / "status_line_v6.py"
STDIN = {"model": {"display_name": "Opus"}, "session_id": "abcd1234", "context_window": {"used_percentage": 10}}


@pytest.fixture(autouse=True)
def next_cache_on(monkeypatch):
    monkeypatch.setenv("CC_NEXT_CACHE", "1")


def status_line():
    spec = importlib.util.spec_from_file_location("status_line_v6", LINE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cache(tmp_path):
    return tmp_path / "tracker" / "next.json"


def owner_rows():
    return pin.load(pn.OWNER_INBOX)


# --- the writer ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", [
    ("set", "alpha/A3", "deployed", "--no-commit"),
    ("claim", "alpha/A1", "--session", "live0000-1111", "--no-commit"),  # run = claim (cmd_claim); run reads its own session
    ("request", "alpha/A3", "--verify", "none", "--proof-cost", "0"),
])
def test_set_run_and_request_write_next_json(tree, tmp_path, capsys, cmd):
    run(*cmd)
    got = json.loads(cache(tmp_path).read_text())
    assert {"updated", "next", "next_ref", "runnable", "proofs_owed", "deploy", "requests_waiting", "night"} <= set(got)
    assert got["updated"].startswith(NOW.strftime("%Y-%m-%dT%H:%M"))


def test_next_cache_command_writes_the_next_prompt_by_full_path(tree, tmp_path, capsys):
    assert run("next-cache") == 0
    got = json.loads(cache(tmp_path).read_text())
    assert got["next"] == str(tree / "docs/Prompts/Alpha/Alpha-A1-First.md") and got["next_ref"] == "alpha/A1"
    assert "alpha/A1" in got["runnable"]
    assert str(cache(tmp_path)) in capsys.readouterr().out


def test_a_dry_run_writes_no_cache(tree, tmp_path, capsys):
    run("set", "alpha/A3", "deployed", "--no-commit", "--dry-run")
    assert not cache(tmp_path).exists()


# --- the status line -------------------------------------------------------------------------------------------

def fixture_cache(path, age_s, now):
    data = {"updated": datetime.fromtimestamp(now - age_s).astimezone().isoformat(timespec="seconds"),
            "next": "/x/docs/Prompts/Ops/Pending/Ops-NF20261126b-Fix-test-cross-module-review-surface.md",
            "next_ref": "ops/NF20261126b", "runnable": [], "proofs_owed": 3,
            "deploy": {"next": "15:00", "last": {"window": "11:00", "result": "wait", "needs": "session or owner"}},
            "requests_waiting": [], "night": {"date": "2026-11-26", "new_failures": 2, "known": 1, "files": []}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def test_status_line_renders_the_segment_from_next_json(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    now = datetime(2026, 11, 27, 12, 0).timestamp()
    fixture_cache(cache(tmp_path), 60, now)
    sl = status_line()
    seg = sl.next_segment(now)
    assert "next: Ops-NF20261126b" in seg and "3 proofs owed" in seg and "deploy 15:00 WAIT" in seg
    assert "night 2 red" in seg
    assert sl.generate_status_line(STDIN, now).endswith(seg)


def test_status_line_says_stale_past_30_minutes(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    now = datetime(2026, 11, 27, 12, 0).timestamp()
    fixture_cache(cache(tmp_path), 31 * 60, now)
    assert "next: stale" in status_line().next_segment(now)


def test_status_line_renders_without_next_json(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    sl = status_line()
    assert sl.next_segment() == ""
    line = sl.generate_status_line(STDIN)
    assert "[Opus]" in line and "abcd1234" in line and "next:" not in line


# --- the push --------------------------------------------------------------------------------------------------

def state(**kw):
    base = {"runnable": [], "deploy": {"next": "15:00", "last": None}, "requests_waiting": [], "night": None}
    return {**base, **kw}


def test_first_cache_sends_nothing_then_each_change_once(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    cfg = {"prompts": {}}
    first = state(runnable=["alpha/A1"])
    assert pn.push(cfg, None, first) == [] and owner_rows() == []
    second = state(runnable=["alpha/A1", "alpha/A7"])
    assert pn.push(cfg, first, second) == [("runnable:alpha/A7", "inbox")]
    third = state(runnable=["alpha/A1", "alpha/A7"])
    assert pn.push(cfg, second, third) == []
    rows = owner_rows()
    assert len(rows) == 1 and "alpha/A7 can start now" in rows[0]["text"] and rows[0]["ref"] == "runnable:alpha/A7"


def test_window_wait_on_owner_and_red_night_each_send_once(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    cfg = {"prompts": {}}
    old = state()
    pn.push(cfg, None, old)
    win = {"window": "15:00", "start": "2026-11-27T15:00:01", "result": "wait", "needs": "session or owner",
           "why": "verify gap"}
    new = state(deploy={"next": "19:00", "last": win},
                night={"date": "2026-11-26", "new_failures": 1, "known": 0, "files": ["tests/test_x.py"]},
                requests_waiting=[{"id": "20261127T1200-ab12", "prompt": "ops/HF33"}])
    keys = [k for k, _ in pn.push(cfg, old, new)]
    assert keys == ["window:2026-11-27T15:00:01:wait", "request:20261127T1200-ab12", "night:2026-11-26:new-failures"]
    again = json.loads(json.dumps(new))
    assert pn.push(cfg, new, again) == []
    assert len(owner_rows()) == 3


def test_a_clean_window_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    old = state()
    pn.push({}, None, old)
    new = state(deploy={"next": "19:00", "last": {"window": "15:00", "start": "s", "result": "shipped", "needs": None}})
    assert pn.push({}, old, new) == []


def test_notify_cmd_gets_the_message_on_stdin(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    out = tmp_path / "got.txt"
    script = tmp_path / "fake-notify.sh"  # run through sh: /tmp and /var/tmp are noexec
    script.write_text(f"cat >> {out}\n")
    cfg = {"prompts": {"notify_cmd": ["/bin/sh", str(script)]}}
    old = state()
    pn.push(cfg, None, old)
    assert pn.push(cfg, old, state(runnable=["alpha/A7"])) == [("runnable:alpha/A7", "notify_cmd")]
    assert "alpha/A7 can start now" in out.read_text() and owner_rows() == []


def test_a_failing_notify_cmd_falls_back_to_the_inbox(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    cfg = {"prompts": {"notify_cmd": ["/nonexistent/notify"]}}
    old = state()
    pn.push(cfg, None, old)
    assert pn.push(cfg, old, state(runnable=["alpha/A7"])) == [("runnable:alpha/A7", "inbox")]
    assert len(owner_rows()) == 1


def test_refresh_pushes_a_newly_runnable_prompt_once(tree, tmp_path, capsys):
    """End to end: a cache exists; A6's live holder releases it to pending, the next refresh sends one push."""
    run("next-cache")
    assert owner_rows() == []
    run("set", "alpha/A6", "pending", "--no-commit", "--force", "fixture")
    run("next-cache")
    run("next-cache")
    rows = [r for r in owner_rows() if r["ref"] == "runnable:alpha/A6"]
    assert len(rows) == 1 and f"run {tree / 'docs/Prompts/Alpha/Pending/Alpha-A6-Live.md'}" in rows[0]["text"]
