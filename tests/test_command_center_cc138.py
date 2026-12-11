"""CC138 (#1829): ``cc watch <sid8|ref> [--follow]`` prints a session's feed (scripts/session_feed.py), read-only.

Feeds live in the autouse ``CC_WATCH_DIR`` (tests/conftest.py); the box's tracker holds LIVE_SID, which holds A1.
Every secret here is an obvious fake.
"""
import json
import os
import time
from pathlib import Path

import command_center as cc
from test_command_center_cc9 import LIVE_SID, box, fakebin, run  # noqa: F401
from test_prompt_join import session, write_sessions

OTHER_SID = "aaaa2222-0000-0000-0000-000000000002"
FAKE_SECRET = "sk_test_FAKEFAKEFAKE0123456789abcdefFAKE"


def feed(sid, **kw):
    doc = {"now": "edit: scripts/x.py", "waits": "nothing", "ref": "agents/A1", "model": "claude-opus-5-5",
           "effort": "medium", "tty": "/dev/pts/7", "worktree": "/w/a1", "sid": sid,
           "written_at": "2026-10-30T15:59:00+00:00",
           "steps": [{"at": "2026-10-30T15:58:00Z", "kind": "read", "text": "scripts/x.py", "result": "ok"},
                     {"at": "2026-10-30T15:58:30Z", "kind": "say", "text": "first line\nsecond line"},
                     {"at": "2026-10-30T15:59:00Z", "kind": "edit", "text": "scripts/x.py"}]}
    doc.update(kw)
    p = Path(os.environ["CC_WATCH_DIR"]) / f"{sid[:8]}.json"
    p.write_text(json.dumps(doc))
    return p


def test_watch_by_sid8_prints_header_now_waits_and_each_step(box, capsys):
    feed(LIVE_SID)
    assert run("watch", LIVE_SID[:8]) == 0
    out = capsys.readouterr().out
    head = out.splitlines()[0]
    for word in ("aaaa1111", "agents/A1", "claude-opus-5-5/medium", "/dev/pts/7", "/w/a1", "2026-10-30T15:59:00"):
        assert word in head
    assert "now: edit: scripts/x.py" in out and "waits: nothing" in out
    assert "read" in out and "→ ok" in out
    assert out.index("scripts/x.py") < out.index("first line") < out.index("second line")
    second = next(ln for ln in out.splitlines() if "second line" in ln)
    assert second.startswith(" ") and "say" not in second  # a continuation line is indented


def test_watch_by_a_sid_prefix_of_four_or_more(box, capsys):
    feed(LIVE_SID)
    assert run("watch", "aaaa1") == 0
    assert "aaaa1111" in capsys.readouterr().out.splitlines()[0]


def test_watch_by_ref_reads_the_holders_feed(box, capsys):
    feed(LIVE_SID)
    for ref in ("agents/A1", "A1"):
        assert run("watch", ref) == 0
        assert capsys.readouterr().out.startswith("aaaa1111")


def test_an_unknown_target_or_a_ref_with_no_feed_is_2_with_one_line(box, capsys):
    assert run("watch", "zzzz9999") == 2
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1 and "Traceback" not in err
    assert run("watch", "agents/A1") == 2  # A1's holder has no feed yet
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1 and "aaaa1111" in err
    assert run("watch", "agents/A2") == 2  # nobody holds A2
    assert len(capsys.readouterr().err.strip().splitlines()) == 1


def test_an_ambiguous_prefix_is_2(box, capsys):
    feed(LIVE_SID)
    feed(OTHER_SID)
    assert run("watch", "aaaa") == 2
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1 and "aaaa1111" in err and "aaaa2222" in err


def test_a_planted_secret_in_a_step_prints_redacted_never_the_value(box, capsys):
    steps = [{"at": "2026-10-30T15:58:00Z", "kind": "run", "text": f"curl -H 'Authorization: Bearer {FAKE_SECRET}'",
              "result": f"failed: token={FAKE_SECRET}"}]
    feed(LIVE_SID, steps=steps, now=f"run: API_KEY={FAKE_SECRET}")
    assert run("watch", LIVE_SID[:8]) == 0
    out = capsys.readouterr().out
    assert FAKE_SECRET not in out and "FAKEFAKEFAKE" not in out
    assert "<redacted" in out


def test_waits_is_recomputed_from_the_tracker(box, tmp_path, capsys):
    feed(LIVE_SID)  # the feed says nothing
    write_sessions(tmp_path / "tracker", [session(LIVE_SID, state="waiting_on_owner",
                                                  waiting_reason="Claude needs your permission to use Bash")])
    assert run("watch", LIVE_SID[:8]) == 0
    assert "waits: permission: Claude needs your permission to use Bash" in capsys.readouterr().out


def test_follow_reprints_after_the_file_changes_and_ends_cleanly(box, capsys, monkeypatch):
    p = feed(LIVE_SID)
    calls = []

    def fake_sleep(s):
        calls.append(s)
        if len(calls) == 1:
            feed(LIVE_SID, now="edit: scripts/y.py")
            t = time.time() + 5
            os.utime(p, (t, t))
        elif len(calls) > 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(cc, "_watch_sleep", fake_sleep)
    assert run("watch", LIVE_SID[:8], "--follow") == 0
    out = capsys.readouterr().out
    assert out.count("aaaa1111") >= 2 and "now: edit: scripts/x.py" in out and "now: edit: scripts/y.py" in out
    assert out.count("now: edit: scripts/y.py") == 1  # an unchanged file is not reprinted
    assert calls == [1, 1, 1]


def test_watch_is_read_only_and_does_not_refresh():
    assert "watch" not in cc.REFRESHING
