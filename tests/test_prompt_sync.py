"""CC61: the approval page sync (``prompt_sync`` + the ``conduct`` tick's sync step); CC63: its hand-session cards.

Nothing real launches: the CLI tests reuse CC60's box (a fake ``claude`` under /dev/shm that logs its argv and serves
``agents --json``); a test plays the sync session by writing its ``out-<n>.json``. Fixed clock."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json
import os
import re

import pytest

try:
    import prompt_sync as ps
except ImportError:  # before CC61: the tests fail one by one, not at collection
    ps = None
import prompt_asks as pa
import prompt_center as pc
import prompt_conduct as pcd
from test_command_center_cc9 import NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_conduct import FAKE_CLAUDE, T, agent, argv_lines, cbox, conductor_state, set_agents  # noqa: F401
from test_prompt_join import session, write_sessions


def cfg(tmp_path, **over):
    return {**ps.config({"sync": {"enabled": True, "page_url": "https://claude.ai/artifact/PAGE",
                                  "dir": str(tmp_path / "sync")}}), **over}


def ask(aid, kind="plan", at=T - 60, **kw):
    base = {"id": aid, "at": pcd.datetime.fromtimestamp(at).astimezone().isoformat(timespec="seconds"),
            "prompt": "ops/CC99", "session_id": "s1", "kind": kind, "text": "do the thing", "file": None,
            "cost_credits": None, "answer": None, "answer_kind": None, "answered_at": None, "applied_at": None}
    return {**base, **kw}


def iso(t):
    return pcd.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


# --- redact ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, gone", [
    ("key sk-ant-api03-abcdefghijklmnopqrstuvwx in a log", "sk-ant-api03"),
    ("stripe sk_live_51Habcdefghij", "sk_live_51H"),
    ("token ghp_abcdefghijklmnopqrstuvwxyz0123", "ghp_abc"),
    ("STRIPE_SECRET_KEY=whsec_abcdef123456", "whsec_abcdef123456"),
    ("password: hunter2hunter2", "hunter2"),
    ("postgresql://neurogen:s3cretpass@localhost/db", "s3cretpass"),
    ("jwt eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "eyJhbGci"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----", "MIIE"),
    ("customer jane.doe@gmail.com wrote in", "jane.doe@gmail.com"),
])
def test_redact_removes_secrets_and_customer_addresses(text, gone):
    out = ps.redact(text)
    assert gone not in out and ("[secret]" in out or "[email]" in out)


def test_redact_keeps_fixture_addresses_and_plain_text():
    text = "probe proof-321@neurogen.invalid ran pytest tests/test_x.py: 12 passed"
    assert ps.redact(text) == text


# --- cards ----------------------------------------------------------------------------------------------------------

def test_cards_show_open_asks_and_sent_ones_until_applied(tmp_path):
    c = cfg(tmp_path)
    rows = [ask("a1"), ask("a2", answer_kind="approve", answered_at=iso(T - 30)),
            ask("a3", answer_kind="approve", answered_at=iso(T - 30), applied_at=iso(T - 20)),
            ask("a4", answer_kind="hold", answered_at=iso(T - 25 * 3600))]
    got, uploads = ps.cards(rows, {"ops/CC99": "The thing"}, {}, {}, T, c)
    assert [(x["id"], x["sent"]) for x in got] == [("a1", None), ("a2", "approve")]
    assert got[0]["title"] == "The thing" and got[0]["text"] == "do the thing" and uploads == []


def test_a_stalled_card_carries_its_cause_and_last_commit(tmp_path):  # CC131
    rows = [ask("s1", kind="stalled", text="stalled: c; Adopt or Stop?", cause="the turn ended", commit="abc1234 x"),
            ask("a1")]
    got, _ = ps.cards(rows, {}, {}, {}, T, cfg(tmp_path))
    assert (got[0]["cause"], got[0]["commit"]) == ("the turn ended", "abc1234 x")
    assert "cause" not in got[1] and "commit" not in got[1]


def test_a_plan_card_carries_its_file_capped_and_redacted(tmp_path):
    plan = tmp_path / "plan.md"
    plan.write_text("# Plan\nuse sk-ant-api03-abcdefghijklmnopqrstuvwx\n" + "x" * 50)
    (got,), _ = ps.cards([ask("a1", text=None, file=str(plan))], {}, {}, {}, T, cfg(tmp_path, text_cap=40))
    assert got["truncated"] is True and len(got["text"]) <= 40 and "sk-ant" not in got["text"]
    (got,), _ = ps.cards([ask("a1", text=None, file=str(tmp_path / "gone.md"))], {}, {}, {}, T, cfg(tmp_path))
    assert "cannot be read" in got["text"]


def test_a_review_lists_screenshots_to_upload_then_shows_their_urls(tmp_path):
    shot = tmp_path / "after.png"
    shot.write_bytes(b"\x89PNG")
    rep = tmp_path / "review.md"
    rep.write_text(f"walk PASS\n![after]({shot}) and {tmp_path}/missing.png\n")
    rows = [ask("r1", kind="review", text=None, file=str(rep))]
    blocks = {"ops/CC99": "holds the 15:00 deploy window"}
    (got,), uploads = ps.cards(rows, {}, blocks, {}, T, cfg(tmp_path))
    assert uploads == [str(shot)] and got["images"] == [] and got["blocks_window"] == blocks["ops/CC99"]
    assets = {str(shot): {"id": "abc", "url": "/_blob/abc"}}
    (got,), uploads = ps.cards(rows, {}, blocks, assets, T, cfg(tmp_path))
    assert uploads == [] and got["images"] == ["/_blob/abc"]
    (got,), _ = ps.cards([ask("p1")], {}, blocks, {}, T, cfg(tmp_path))
    assert got["blocks_window"] is None  # only a review holds a window


def test_fit_shrinks_card_texts_to_one_db_document():
    board = {"cards": [{"text": "y" * 90_000, "truncated": False} for _ in range(4)]}
    small = ps.fit(board)
    assert len(json.dumps(small)) <= ps.BOARD_MAX and all(c["truncated"] for c in small["cards"])
    assert len(board["cards"][0]["text"]) == 90_000  # the input is not changed


def test_the_hash_ignores_the_push_time_and_the_pace():
    a = {"cards": [], "pushed_at": "x", "pace": {"pct": 10}}
    b = {"cards": [], "pushed_at": "y", "pace": {"pct": 11}}
    assert ps.board_hash(a) == ps.board_hash(b) != ps.board_hash({"cards": [1]})


# --- due ------------------------------------------------------------------------------------------------------------

def st(**kw):
    return {"n": 1, "hash": "h", "pushed_at": T - 900, "polled_at": T - 900, "running": None,
            "pause_applied_at": None, "assets": {}, "last_answer_at": 0.0, **kw}


def board(*cards):
    return {"cards": list(cards)}


def test_due_pushes_on_change_and_is_idle_when_nothing_waits(tmp_path):
    c = cfg(tmp_path)
    assert ps.due(st(), "new", board(), T, c)[0] == "push"
    assert ps.due(st(), "h", board(), T, c)[0] == "idle"
    assert ps.due(st(), "h", board({"at": iso(T - 60), "sent": "approve"}), T, c)[0] == "idle"


def test_due_polls_every_5_min_for_2_h_then_every_30(tmp_path):
    c = cfg(tmp_path)
    fresh = board({"at": iso(T - 600), "sent": None})
    assert ps.due(st(polled_at=T - 299), "h", fresh, T, c)[0] == "skip"
    assert ps.due(st(polled_at=T - 300), "h", fresh, T, c)[0] == "poll"
    old = board({"at": iso(T - 3 * 3600), "sent": None})
    assert ps.due(st(polled_at=T - 600), "h", old, T, c)[0] == "skip"
    assert ps.due(st(polled_at=T - 1800), "h", old, T, c)[0] == "poll"
    # an answer in the last 2 h keeps it fast
    assert ps.due(st(polled_at=T - 300, last_answer_at=T - 60), "h", old, T, c)[0] == "poll"


def test_due_reads_the_pages_start_every_30_min_while_on(tmp_path):
    """CC64: no card waits, but the page offers Start: poll at the slow rate so a press is read; not when paused."""
    c = cfg(tmp_path)
    b = {"cards": [], "start": [{"ref": "ops/CC1"}], "conduct": {"on": True}}
    assert ps.due(st(polled_at=T - 1799), "h", b, T, c)[0] == "skip"
    assert ps.due(st(polled_at=T - 1800), "h", b, T, c)[0] == "poll"
    assert ps.due(st(polled_at=T - 1800), "h", {**b, "conduct": {"on": False}}, T, c)[0] == "idle"
    assert ps.due(st(polled_at=T - 1800), "h", {**b, "start": []}, T, c)[0] == "idle"


def test_due_waits_on_a_running_sync_and_times_it_out(tmp_path):
    c = cfg(tmp_path)
    assert ps.due(st(running={"n": 2, "at": T - 60}), "new", board(), T, c)[0] == "wait"
    assert ps.due(st(running={"n": 2, "at": T - 601}), "new", board(), T, c)[0] == "timeout"


def test_a_timed_out_sync_clears_the_hash_so_the_next_tick_pushes(tmp_path):
    """CC83: a sync that never wrote its out file: its board is pushed again on the next tick, and it says so."""
    c = cfg(tmp_path)
    s = st(running={"n": 4, "at": T - 601, "name": "cc-sync-4"}, hash="h")
    assert ps.due(s, "h", board(), T, c)[0] == "timeout"
    assert ps.timed_out(s) == "sync 4: timed out: pushed again next tick"
    assert s["hash"] is None and s["running"] is None
    assert s["board_error"] == {"n": 4, "error": "timed out"}
    assert ps.due(s, "h", board(), T + 120, c)[0] == "push"


def test_a_sync_that_finishes_cleanly_keeps_its_hash(tmp_path):
    """CC83: only a timeout (or CC82's board_set false) clears the hash; a clean finish does not."""
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir(exist_ok=True)
    ps.out_path(c, 4).write_text(json.dumps({"answers": {}, "board_set": True}))
    s = st(running={"n": 4, "at": T - 60}, hash="h")
    ps.ingest(c, s, T, lambda *a: None, set(), lambda: None)
    assert s["hash"] == "h" and s["board_error"] is None
    assert ps.due(s, "h", board(), T, c)[0] != "push"


# --- argv -----------------------------------------------------------------------------------------------------------

def test_the_sync_session_runs_hooks_off_in_dontask_with_only_the_page_tools(tmp_path):
    c = cfg(tmp_path)
    a = ps.argv(c, "claude", 3, "do it")
    d = "/" + str(tmp_path / "sync")
    assert a[:6] == ["claude", "--bg", "-n", "cc-sync-3", "--model", "claude-haiku-5-5"]
    i = a.index("--setting-sources")
    assert a[i + 1] == ""  # hooks off: the sync never claims a prompt
    assert a[a.index("--permission-mode") + 1] == "dontAsk"
    assert a[a.index("--allowedTools") + 1] == f"ArtifactData,Artifact,{ps.ARTIFACT_TOOLS},Read({d}/**),Edit({d}/**)"
    assert a[-2:] == ["--", "do it"]  # the variadic --allowedTools would eat a prompt without "--"
    assert "Bash" not in " ".join(a)
    text = ps.instructions("https://claude.ai/artifact/P", ps.payload_path(c, 3), ps.board_path(c, 3), ps.out_path(c, 3))
    assert "Never publish" in text and "state/board" in text and "answers" in text and "control/pause" in text
    assert "collection starts" in text and '"starts"' in text  # CC64


def test_a_tilde_sync_folder_is_expanded_and_the_default_stays(tmp_path, monkeypatch):
    """CC62 (from CT TW5): a ``~`` dir is expanded, else the rule would read ``Read(//~/...)``."""
    monkeypatch.setenv("HOME", str(tmp_path))
    assert ps.config(None)["dir"] == "/var/lib/neurogen-ops/cc-sync"
    c = ps.config({"sync": {"dir": "~/elsewhere"}})
    assert c["dir"] == str(tmp_path / "elsewhere")
    a = ps.argv(c, "claude", 1, "x")
    assert a[a.index("--allowedTools") + 1].endswith(f"Read(/{tmp_path}/elsewhere/**),Edit(/{tmp_path}/elsewhere/**)")


# --- ingest ---------------------------------------------------------------------------------------------------------

def test_ingest_applies_open_answers_once_and_pauses_once(tmp_path):
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 4, "at": T - 60, "name": "cc-sync-4"})
    got, paused = [], []
    out = ps.out_path(c, 4)
    out.write_text(json.dumps({
        "answers": {"a1": {"kind": "approve", "text": ""}, "a2": {"kind": "change", "text": "smaller"},
                    "gone": {"kind": "approve"}, "a3": {"kind": "rm -rf"}},
        "pause": {"paused": True, "at": "2026-10-30T15:59:00-04:00"},
        "assets": {"/x/a.png": {"id": "i1", "url": "/_blob/i1"}, "/x/b.png": {"id": "i2", "url": "https://evil/x"}}}))
    msgs = ps.ingest(c, s, T, lambda *a: got.append(a), {"a1", "a2", "a3"}, lambda: paused.append(1))
    assert got == [("a1", "", "approve"), ("a2", "smaller", "change")] and paused == [1]
    assert s["running"] is None and s["last_answer_at"] == T and s["assets"] == {"/x/a.png": {"id": "i1", "url": "/_blob/i1"}}
    assert not out.exists() and out.with_suffix(".done").exists() and len(msgs) == 3
    assert ps.ingest(c, s, T, lambda *a: got.append(a), {"a1"}, lambda: paused.append(1)) == []  # nothing running
    # the same pause again (a later poll still reads it) does not switch off twice
    s["running"] = {"n": 5, "at": T}
    ps.out_path(c, 5).write_text(json.dumps({"answers": {}, "pause": {"paused": True, "at": "2026-10-30T15:59:00-04:00"}}))
    ps.ingest(c, s, T, lambda *a: got.append(a), set(), lambda: paused.append(1))
    assert paused == [1]


def test_ingest_waits_for_the_file_and_sets_a_torn_one_aside(tmp_path):
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 6, "at": T - 60})
    assert ps.ingest(c, s, T, None, set(), None) == [] and s["running"]
    ps.out_path(c, 6).write_text("{not json")
    (msg,) = ps.ingest(c, s, T, None, set(), None)
    assert "unreadable" in msg and s["running"] is None and ps.out_path(c, 6).with_suffix(".bad").exists()


def test_ingest_applies_each_page_start_once(tmp_path):
    """CC64: one ``starts/<id>`` doc per Start press; each newer than ``start_applied_at`` is applied once."""
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 7, "at": T - 60})
    started = []

    def start(op, ref):
        assert op == "start"
        if ref == "ops/CC404":
            raise LookupError("no prompt matches 'ops/CC404'")
        started.append(ref)
        return f"queued {ref}"

    starts = {"ops_CC2": {"ref": "ops/CC2", "at": "2026-10-30T15:58:00-04:00"},
              "ops_CC1": {"ref": "ops/CC1", "at": "2026-10-30T15:57:00-04:00"},
              "bad": {"ref": "ops/CC404", "at": "2026-10-30T15:57:30-04:00"}, "junk": {"at": "2026-10-30T15:59:00-04:00"}}
    ps.out_path(c, 7).write_text(json.dumps({"answers": {}, "pause": None, "starts": starts}))
    msgs = ps.ingest(c, s, T, None, set(), None, start)
    assert started == ["ops/CC1", "ops/CC2"]  # oldest press first
    assert s["start_applied_at"] == "2026-10-30T15:58:00-04:00"
    assert any("start from the page" in m and "queued ops/CC1" in m for m in msgs)
    assert any("ops/CC404" in m and "no prompt matches" in m for m in msgs)
    # a later poll reads the same docs again: nothing is applied twice; a new press is
    starts["ops_CC3"] = {"ref": "ops/CC3", "at": "2026-10-30T16:01:00-04:00"}
    s["running"] = {"n": 8, "at": T}
    ps.out_path(c, 8).write_text(json.dumps({"answers": {}, "starts": starts}))
    ps.ingest(c, s, T, None, set(), None, start)
    assert started == ["ops/CC1", "ops/CC2", "ops/CC3"] and s["start_applied_at"] == "2026-10-30T16:01:00-04:00"


def test_ingest_folds_each_ref_to_its_newest_press(tmp_path):
    """CC66: a Start then a newer Cancel for one ref cancel out (never queued); remove, close and open are applied
    once each, oldest first, on the one ``start_applied_at`` mark; each applied op is a message."""
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 7, "at": T - 60})
    ops = []

    def queue_op(op, ref):
        ops.append((op, ref))
        return f"{op} {ref} done"

    starts = {"a": {"ref": "ops/CC1", "at": "2026-10-30T15:57:00-04:00"},  # a CC64 doc: no op = start
              "a2": {"ref": "ops/CC1", "at": "2026-10-30T15:58:00-04:00", "op": "cancel"},
              "b": {"ref": "ops/CC2", "at": "2026-10-30T15:59:00-04:00", "op": "remove"},
              "_queue": {"ref": "_queue", "at": "2026-10-30T16:00:00-04:00", "op": "close"},
              "x": {"ref": "ops/CC3", "at": "2026-10-30T16:00:30-04:00", "op": "explode"}}
    ps.out_path(c, 7).write_text(json.dumps({"answers": {}, "starts": starts}))
    msgs = ps.ingest(c, s, T, None, set(), None, queue_op)
    assert ops == [("cancel", "ops/CC1"), ("remove", "ops/CC2"), ("close", "_queue")]  # never ("start", "ops/CC1")
    assert s["start_applied_at"] == "2026-10-30T16:00:00-04:00"
    assert any(m.startswith("cancel from the page") and "cancel ops/CC1 done" in m for m in msgs)
    assert any(m.startswith("remove from the page") for m in msgs) and any(m.startswith("close from the page") for m in msgs)
    # read again: nothing twice; a newer open is applied
    starts["_queue"] = {"ref": "_queue", "at": "2026-10-30T16:02:00-04:00", "op": "open"}
    s["running"] = {"n": 8, "at": T}
    ps.out_path(c, 8).write_text(json.dumps({"answers": {}, "starts": starts}))
    ps.ingest(c, s, T, None, set(), None, queue_op)
    assert ops[3:] == [("open", "_queue")] and s["start_applied_at"] == "2026-10-30T16:02:00-04:00"


def test_ingest_uses_shared_apply_functions(tmp_path, monkeypatch):
    """CC72: ``ingest`` applies through ``apply_answers``, ``apply_pause`` and ``apply_queue_op`` (the desk's inbox
    uses the same ones), with the same result as before the extract."""
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 3, "at": T - 60})
    used = []
    for name in ("apply_answers", "apply_pause", "apply_queue_op"):
        real = getattr(ps, name)
        monkeypatch.setattr(ps, name, lambda *a, _n=name, _r=real: used.append(_n) or _r(*a))
    got, paused, ops = [], [], []

    def queue_op(op, ref):
        if ref == "ops/CC404":
            raise LookupError("no prompt matches 'ops/CC404'")
        ops.append((op, ref))
        return f"queued {ref}"

    ps.out_path(c, 3).write_text(json.dumps({
        "answers": {"a1": {"kind": "approve", "text": "ok"}, "gone": {"kind": "hold"}},
        "pause": {"paused": True, "at": "2026-10-30T15:59:00-04:00"},
        "starts": {"x": {"ref": "ops/CC1", "at": "2026-10-30T15:57:00-04:00"},
                   "y": {"ref": "ops/CC404", "at": "2026-10-30T15:58:00-04:00"}}}))
    msgs = ps.ingest(c, s, T, lambda *a: got.append(a), {"a1"}, lambda: paused.append(1), queue_op)
    assert set(used) == {"apply_answers", "apply_pause", "apply_queue_op"}
    assert got == [("a1", "ok", "approve")] and paused == [1] and ops == [("start", "ops/CC1")]
    assert msgs == ["answer a1: approve", "pause from the page (2026-10-30T15:59:00-04:00): conduct OFF",
                    "start from the page (2026-10-30T15:57:00-04:00): queued ops/CC1",
                    "start from the page (2026-10-30T15:58:00-04:00): ops/CC404 not applied: no prompt matches 'ops/CC404'"]
    assert s["last_answer_at"] == T and s["start_applied_at"] == "2026-10-30T15:58:00-04:00"


def test_load_state_has_no_start_applied_yet(tmp_path):
    assert ps.load_state(cfg(tmp_path))["start_applied_at"] is None


def test_sweep_stops_finished_syncs_but_not_the_running_or_a_busy_one():
    agents = [{"name": "cc-sync-1", "sessionId": "5a1b2c3d-0000-4000-8000-000000000001", "id": "5a1b2c3d", "pid": 1,
               "status": "idle"},
              {"name": "cc-sync-2", "sessionId": "s2", "pid": 2, "status": "busy"},
              {"name": "cc-sync-3", "sessionId": "s3", "pid": 3, "status": "idle"},
              {"name": "cc-sync-0", "sessionId": "s0", "pid": None, "status": None},
              {"name": "cc-ops-CC1", "sessionId": "s9", "pid": 9, "status": "idle"}]
    assert ps.sweep(agents, {"name": "cc-sync-3"}) == ["5a1b2c3d"]  # `claude stop` wants the short id


# --- hand sessions (CC63) -------------------------------------------------------------------------------------------

INPUT = "Claude is waiting for your input"
PERMISSION = "Claude needs your permission to use Bash"


def hand(sid, reason=INPUT, waited_min=45, state="waiting_on_owner", **kw):
    return {"session_id": sid, "state": state, "waiting_reason": reason, "waiting_since": iso(T - waited_min * 60),
            "cwd": "/opt/hooks", "task": "run Documentation/Prompts/Ops/Pending/Ops-CC99-X.md",
            "prompt_file": "Documentation/Prompts/Ops/Pending/Ops-CC99-X.md", "transcript_path": f"/t/{sid}.jsonl",
            **kw}


def hands(sessions, live=None, conductor=(), tail=lambda p: "Which one?", holders=(), unfinished=None, **over):
    held = {sid: ("ops/CC98", "The held one") for sid in holders}
    return ps.hand_cards(sessions, live or {}, set(conductor), tail, T, {**ps.config({}), **over},
                         {"Ops-CC99-X.md": ("ops/CC99", "The thing")}, held, unfinished=unfinished)


def lost(sid, end_reason="other", hung_min=20, **kw):
    """A session whose terminal hung up: SessionEnd ran (reason "other") and cleared its wait (11-27 19:33-19:52)."""
    return hand(sid, state="ended", reason=None, end_reason=end_reason, waiting_since=None,
                last_seen=iso(T - hung_min * 60), **kw)


def test_a_permission_wait_shows_at_once_and_sorts_first():
    got = hands([hand("old-input", waited_min=90), hand("new-perm", PERMISSION, waited_min=0),
                 hand("new-input", waited_min=40)])
    assert [(c["sid"], c["wait"]) for c in got] == [("new-perm", "permission"), ("old-input", "input"),
                                                     ("new-input", "input")]
    c = got[0]
    assert (c["id"], c["kind"], c["ref"], c["title"], c["reason"]) == ("hand-new-perm", "hand", "ops/CC99", "The thing",
                                                                      PERMISSION)
    assert c["at"] == iso(T) and c["text"] == "Which one?" and c["truncated"] is False


def test_a_turn_end_wait_shows_only_past_hand_wait_min():
    assert ps.config({})["hand_wait_min"] == 30
    assert [c["sid"] for c in hands([hand("a", waited_min=29), hand("b", waited_min=31)])] == ["b"]
    assert hands([hand("b", waited_min=31)], hand_wait_min=60) == []
    assert [c["sid"] for c in hands([hand("q", "AskUserQuestion", waited_min=0)])] == ["q"]  # a question dialog


def test_conductor_sync_and_ended_sessions_are_left_out():
    rows = [hand("cond"), hand("retired"), hand("sync"), hand("ended", state="ended"), hand("idle", state="idle"),
            hand("busy", state="working"), hand("mine")]
    live = {"sync": {"tty": None, "name": "cc-sync-12"}, "mine": {"tty": "pts/3", "name": "fix-it"}}
    assert [c["sid"] for c in hands(rows, live, conductor={"cond", "retired"})] == ["mine"]


def test_hand_text_is_redacted_and_capped_keeping_its_end():
    text = "x" * 5000 + " key sk-ant-api03-abcdefghijklmnopqrstuvwx and jane.doe@gmail.com. Merge it?"
    (c,) = hands([hand("s1", task="mail jane.doe@gmail.com")], tail=lambda p: text, text_cap=200)
    assert len(c["text"]) <= 200 and c["text"].endswith("Merge it?") and c["truncated"] is True
    assert "sk-ant" not in c["text"] and "jane.doe" not in c["text"] and "[secret]" in c["text"]
    assert "jane.doe" not in c["task"]
    asked = []
    hands([hand("s1")], tail=lambda p: asked.append(p) or "")
    assert asked == ["/t/s1.jsonl"]


def test_a_running_session_names_its_tty_and_has_no_resume_line():
    (c,) = hands([hand("abcd1234-0000-0000-0000-000000000001")],
                 {"abcd1234-0000-0000-0000-000000000001": {"tty": "pts/5", "name": "land-ux21"}})
    assert (c["running"], c["tty"], c["name"], c["resume"]) == (True, "pts/5", "land-ux21", None)


def test_a_gone_process_gets_the_resume_line():
    sid = "abcd1234-0000-0000-0000-000000000002"
    (c,) = hands([hand(sid)])
    assert (c["running"], c["tty"], c["name"]) == (False, None, "abcd1234")
    # the owner pastes it into the Claude Code session they are already in (owner 11-28), so no shell line; the
    # folder it started in is shown beside it
    assert (c["resume"], c["cwd"]) == (f"/resume {sid}", "/opt/hooks")
    (c,) = hands([hand(sid, cwd=None)])
    assert (c["resume"], c["cwd"]) == (f"/resume {sid}", "")


def test_a_gone_process_also_gets_the_adopt_line_and_a_running_one_does_not():
    """CC65: beside /resume, the line that hands it to the conductor instead (it goes on in the background)."""
    sid = "abcd1234-0000-0000-0000-000000000002"
    (c,) = hands([hand(sid)])
    assert c["adopt"] == "/cc adopt abcd1234"
    (c,) = hands([hand(sid)], {sid: {"tty": "pts/5", "name": "x"}})
    assert c["adopt"] is None


def test_a_hung_up_session_that_still_holds_an_open_prompt_gets_a_lost_card():
    got = hands([hand("input"), lost("hung"), hand("perm", PERMISSION, waited_min=0)], holders={"hung"})
    assert [(c["sid"], c["wait"]) for c in got] == [("perm", "permission"), ("hung", "lost"), ("input", "input")]
    c = got[1]
    # it names the open prompt it holds, not the older one its tracker file last named (11-28: e0d8a43c held
    # Security-I while its tracker still said HF7, done)
    assert (c["running"], c["tty"], c["at"], c["ref"], c["title"]) == (False, None, iso(T - 20 * 60), "ops/CC98",
                                                                       "The held one")
    assert c["resume"] == "/resume hung" and c["cwd"] == "/opt/hooks" and "hung up" in c["reason"]
    assert c["text"] == "Which one?"


def test_a_lost_card_needs_a_hang_up_and_the_prompt_still_held():
    assert hands([lost("hung")]) == []  # its prompt was taken over or finished: nothing to resume
    assert hands([lost("quit", end_reason="prompt_input_exit")], holders={"quit"}) == []  # the owner quit it
    assert hands([lost("clear", end_reason="clear")], holders={"clear"}) == []
    assert hands([lost("cond")], holders={"cond"}, conductor={"cond"}) == []
    assert hands([lost("back")], {"back": {"tty": "pts/2", "name": "x"}}, holders={"back"}) == []  # resumed: it runs


def test_hand_cards_do_not_poll_but_a_change_still_pushes(tmp_path):
    c = cfg(tmp_path)
    b = board(*hands([hand("s1", PERMISSION, waited_min=1)]))
    assert ps.due(st(polled_at=0), "h", b, T, c)[0] == "idle"
    assert ps.due(st(), "new", b, T, c)[0] == "push"


def test_fit_keeps_the_end_of_a_hand_text():
    b = ps.fit({"cards": [{"kind": "hand", "text": "a" * 300_000 + "the question?", "truncated": False}]})
    assert b["cards"][0]["text"].endswith("the question?") and b["cards"][0]["truncated"] is True


def turn(kind, text, side=False):
    return json.dumps({"type": kind, "isSidechain": side,
                       "message": {"role": kind, "content": [{"type": "text", "text": text}]}})


def test_last_text_reads_only_the_tail(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join([turn("assistant", "old"), turn("user", "an answer"), turn("assistant", "the new question?"),
                            json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}),
                            turn("assistant", "a subagent's words", side=True), turn("user", "x")]) + "\n")
    assert ps.last_text(str(p)) == "the new question?"  # tool use and sidechain entries are not the question
    big = tmp_path / "big.jsonl"
    big.write_text(turn("assistant", "old " + "z" * 300_000) + "\n" + turn("user", "x") + "\n")
    assert ps.last_text(str(big)) == ""  # it starts before the last 256 KB: never read
    cut = tmp_path / "cut.jsonl"
    tail = turn("assistant", "half a line") + "\n" + turn("user", "x") + "\n"
    cut.write_text("#" * 10 + tail)
    assert ps.last_text(str(cut), tail=len(tail)) == ""  # the cut first line is dropped, even when it parses
    assert ps.last_text(str(tmp_path / "missing.jsonl")) == "" and ps.last_text(None) == ""


# --- the tick (CLI) -------------------------------------------------------------------------------------------------

@pytest.fixture
def sbox(cbox, tmp_path):
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"]["sync"] = {"enabled": True, "page_url": "https://claude.ai/artifact/PAGE",
                                       "dir": str(tmp_path / "sync")}
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    return cbox


def sync_lines(tmp_path):
    return [x for x in argv_lines(tmp_path) if "cc-sync-" in x]


def sync_state(tmp_path):
    return json.loads((tmp_path / "sync" / "sync.json").read_text())


def payload(tmp_path, n):
    return json.loads((tmp_path / "sync" / f"payload-{n}.json").read_text())


def test_sync_off_by_default_changes_nothing(cbox, tmp_path, capsys):
    assert run("conduct") == 0
    assert "Sync · off" in capsys.readouterr().out and sync_lines(tmp_path) == []


def test_dry_run_says_what_the_sync_would_do_and_starts_nothing(sbox, tmp_path, capsys):
    assert run("conduct", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Sync · push: the board changed" in out and sync_lines(tmp_path) == []
    assert not (tmp_path / "sync" / "sync.json").exists()


def test_a_page_approval_resumes_the_session_in_the_tick_that_reads_it(sbox, tmp_path, capsys):
    assert run("conduct") == 0  # launches CC99 and pushes the first board
    (line,) = sync_lines(tmp_path)
    assert line.startswith("--bg -n cc-sync-1 --model claude-haiku-5-5 --setting-sources  --permission-mode dontAsk ")
    b = payload(tmp_path, 1)["board"]
    assert b["conduct"]["on"] is True and b["working"][0]["ref"] == "ops/CC99" and b["cards"] == []
    # the session sits at its plan dialog: a plan ask; the first sync is still running
    sid = "dddd4444-0000-0000-0000-000000000004"
    write_prompt(sbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "running", "session_id": sid})
    write_sessions(tmp_path / "tracker", [session(sid, seen=1)])
    set_agents(tmp_path, [agent("cc-ops-CC99", sid, "waiting", waitingFor="plan approval")])
    (tmp_path / "plans" / f"p-{sid}.md").write_text("# plan\nstep one\n")
    capsys.readouterr()
    assert run("conduct") == 0
    assert "Sync · wait" in capsys.readouterr().out and len(sync_lines(tmp_path)) == 1
    (a,) = pa.open_asks()
    # sync 1 finishes (no answers yet); the board changed (a plan card): sync 2 pushes it
    (tmp_path / "sync" / "out-1.json").write_text(json.dumps({"answers": {}, "pause": None, "assets": {}}))
    assert run("conduct") == 0 and len(sync_lines(tmp_path)) == 2
    (card,) = payload(tmp_path, 2)["board"]["cards"]
    assert (card["id"], card["kind"], card["text"]) == (a["id"], "plan", "# plan\nstep one\n")
    # the owner taps Approve; sync 2 brings it back: the resume runs in the same tick
    (tmp_path / "sync" / "out-2.json").write_text(json.dumps({"answers": {a["id"]: {"kind": "approve", "text": ""}}}))
    n = len(argv_lines(tmp_path))
    assert run("conduct") == 0
    new = argv_lines(tmp_path)[n:]
    assert new[0] == f"stop {sid.split('-')[0]}" and re.match(rf"--bg --resume {sid} .*Approved\. Go ahead\.$", new[1])
    got = pa.load()[0]
    assert got["answer_kind"] == "approve" and got["applied_at"]
    assert sync_state(tmp_path)["n"] == 3  # the answered card drops off: pushed again


def test_pause_all_on_the_page_turns_the_conductor_off_before_it_starts_anything(sbox, tmp_path, capsys):
    s = {"n": 1, "running": {"n": 1, "at": 0, "name": "cc-sync-1"}, "hash": None}
    (tmp_path / "sync").mkdir()
    (tmp_path / "sync" / "sync.json").write_text(json.dumps(s))
    (tmp_path / "sync" / "out-1.json").write_text(json.dumps({"answers": {}, "pause": {"paused": True, "at": NOW}}))
    assert run("conduct") == 0
    out = capsys.readouterr().out
    assert "conduct OFF" in out
    assert json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]["enabled"] is False
    assert not [x for x in argv_lines(tmp_path) if "cc-ops-CC99" in x]  # nothing launched
    st_ = sync_state(tmp_path)
    assert st_["pause_applied_at"] == NOW and payload(tmp_path, 2)["board"]["conduct"]["on"] is False


def test_a_timed_out_sync_is_stopped_and_the_next_tick_starts_again(sbox, tmp_path, capsys):
    (tmp_path / "sync").mkdir()
    (tmp_path / "sync" / "sync.json").write_text(json.dumps({"n": 1, "running": {"n": 1, "at": T - 3600, "name": "cc-sync-1"},
                                                            "hash": "old"}))
    set_agents(tmp_path, [{"name": "cc-sync-1", "sessionId": "5f00d001-0000-4000-8000-000000000007", "pid": 7,
                           "status": "busy"}])
    assert run("conduct", "off") == 0
    assert run("conduct") == 0
    assert "stop 5f00d001" in argv_lines(tmp_path) and sync_state(tmp_path)["running"] is None
    assert "sync 1: timed out: pushed again next tick" in capsys.readouterr().out  # CC83: the log says so
    assert sync_state(tmp_path)["hash"] is None and sync_state(tmp_path)["board_error"]["n"] == 1
    assert run("conduct") == 0 and len(sync_lines(tmp_path)) == 1  # retried as sync 2


def test_launch_keeps_only_the_newest_sync_files(tmp_path):
    c = cfg(tmp_path)
    d = tmp_path / "sync"
    d.mkdir()
    for k in (1, 2, 250):
        (d / f"payload-{k}.json").write_text("{}")
        (d / f"board-{k}.json").write_text("{}")
        (d / f"out-{k}.done").write_text("{}")
    (d / "sync.json").write_text("{}")
    (d / "notes.txt").write_text("mine")
    s = st(n=250)
    assert ps.launch(c, s, {"cards": []}, [], "h", "push", T, "claude", lambda a: (0, "")) is None
    left = sorted(f.name for f in d.iterdir())
    assert left == ["board-250.json", "board-251.json", "notes.txt", "out-250.done", "payload-250.json",
                    "payload-251.json", "sync.json"]
    assert s["running"]["n"] == 251 and s["hash"] == "h" and s["pushed_at"] == T


def test_dry_run_lists_the_hand_sessions_waiting_on_the_owner(sbox, tmp_path, capsys, monkeypatch):
    files = tmp_path / "claude-sessions"
    files.mkdir()
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(files))
    mine, gone = "eeee5555-0000-4000-8000-000000000005", "ffff6666-0000-4000-8000-000000000006"
    (files / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": mine, "name": "fix-it",
                                                           "procStart": pc.proc_start(os.getpid())}))
    write_sessions(tmp_path / "tracker", [
        session(mine, "waiting_on_owner", seen=1, waiting_reason=PERMISSION, waiting_since=iso(T - 60), cwd="/opt/h"),
        session(gone, "waiting_on_owner", seen=300, waiting_reason=INPUT, waiting_since=iso(T - 5 * 3600),
                cwd="/opt/h"),
        session("abab7777-0000-4000-8000-000000000007", "waiting_on_owner", seen=1, waiting_reason=INPUT,
                waiting_since=iso(T - 60))])  # a turn-end wait of 1 min: not yet
    hung = "cdcd8888-0000-4000-8000-000000000009"
    write_prompt(sbox, "ops/Ops-CC98-X.md", {"id": "CC98", "status": "on-branch", "session_id": hung})
    write_sessions(tmp_path / "tracker", [session(hung, "ended", seen=30, end_reason="other", cwd="/opt/h",
                                                  prompt_file="docs/Prompts/ops/Ops-CC98-X.md")])
    assert run("conduct", "--dry-run") == 0
    out = capsys.readouterr().out
    head, rest = out.split("Hand sessions waiting on you (3")[1].split("\n", 1)
    first, second, third = rest.splitlines()[:3]
    assert "eeee5555" in first and "permission" in first and "running" in first and "/resume" not in first
    assert "cdcd8888" in second and "lost" in second and "ops/CC98" in second
    assert f"/resume {hung} (started in /opt/h)" in second and "claude --resume" not in out
    assert "ffff6666" in third and f"/resume {gone} (started in /opt/h)" in third
    assert "abab7777" not in out


def test_a_tick_puts_hand_cards_after_the_ask_cards(sbox, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(tmp_path / "no-sessions"))
    pa.add("ops/CC99", "s1", "question", text="which db?", now=T - 60)
    sid = "abab1212-0000-4000-8000-000000000008"
    write_sessions(tmp_path / "tracker", [session(sid, "waiting_on_owner", seen=1, waiting_reason=PERMISSION,
                                                  waiting_since=iso(T - 60))])
    assert run("conduct") == 0
    cards = payload(tmp_path, 1)["board"]["cards"]
    assert [c["kind"] for c in cards] == ["question", "hand"]
    assert cards[1]["sid"] == sid and cards[1]["running"] is True and cards[1]["resume"] is None  # live by last_seen


def test_a_start_on_the_page_queues_the_prompt_and_the_same_tick_starts_it(sbox, tmp_path, capsys):
    """CC64: the board carries the startable candidates and the queue; a Start ingested first is in this tick's queue."""
    write_prompt(sbox, "ops/Ops-CC98-Y.md", {"id": "CC98", "status": "pending", "cost": "0 credits"})
    assert run("conduct", "add", "ops/CC99") == 0
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"]["cap"] = 1
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    assert run("conduct") == 0  # launches CC99 (the queue), pushes sync 1
    b = payload(tmp_path, 1)["board"]
    assert b["queue"] == ["ops/CC99"]
    rows = {r["ref"]: r for r in b["start"]}
    assert rows["ops/CC98"]["cost"] == "0 credits" and rows["ops/CC98"]["queued"] is False and "title" in rows["ops/CC98"]
    assert "ops/CC99" not in rows  # owner 11-29: started (Working now), so never shown as "Queued" in Start next
    (tmp_path / "sync" / "out-1.json").write_text(json.dumps(
        {"answers": {}, "starts": {"ops_CC98": {"ref": "ops/CC98", "at": NOW}}}))
    capsys.readouterr()
    assert run("conduct") == 0
    out = capsys.readouterr().out
    assert "start from the page" in out and "queued ops/CC98" in out
    assert json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]["only"] == ["ops/CC99", "ops/CC98"]
    assert sync_state(tmp_path)["start_applied_at"] == NOW
    assert not [x for x in argv_lines(tmp_path) if "cc-ops-CC98" in x]  # cap 1: CC99 still works
    assert payload(tmp_path, 2)["board"]["start_applied_at"] == NOW


def test_cancel_and_remove_on_the_page_take_a_prompt_out_and_the_last_closes_the_queue(sbox, tmp_path, capsys):
    """CC66: a Cancel before any sync never queues; a Remove of a queued prompt takes it off; the last one closes the
    queue (``["none"]``, the board says ``queue_closed``) and nothing starts."""
    write_prompt(sbox, "ops/Ops-CC98-Y.md", {"id": "CC98", "status": "pending", "cost": "0 credits"})
    assert run("conduct", "add", "ops/CC99") == 0
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"]["cap"] = 0  # nothing launches: only the queue is under test
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    assert run("conduct") == 0  # pushes sync 1
    later = "2026-10-30T16:05:00-04:00"
    (tmp_path / "sync" / "out-1.json").write_text(json.dumps(
        {"answers": {}, "starts": {"ops_CC98": {"ref": "ops/CC98", "at": later, "op": "cancel"}}}))
    capsys.readouterr()
    assert run("conduct") == 0
    out = capsys.readouterr().out
    assert "cancel from the page" in out and "never queued" in out
    assert json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]["only"] == ["ops/CC99"]
    n = sync_state(tmp_path)["running"]["n"]
    later2 = "2026-10-30T16:06:00-04:00"
    (tmp_path / "sync" / f"out-{n}.json").write_text(json.dumps(
        {"answers": {}, "starts": {"ops_CC98": {"ref": "ops/CC98", "at": later, "op": "cancel"},
                                   "ops_CC99": {"ref": "ops/CC99", "at": later2, "op": "remove"}}}))
    capsys.readouterr()
    assert run("conduct") == 0
    out = capsys.readouterr().out
    assert "remove from the page" in out and "closed (nothing starts)" in out
    assert json.loads((tmp_path / "config.json").read_text())["prompts"]["conduct"]["only"] == ["none"]
    b = payload(tmp_path, sync_state(tmp_path)["running"]["n"])["board"]
    assert b["queue_closed"] is True and b["queue"] == [] and b["start_applied_at"] == later2
    assert not [x for x in argv_lines(tmp_path) if "cc-ops-CC9" in x]


# --- CC67: Needs you on the board -----------------------------------------------------------------------------------

def needs_rows(now):
    """Rows shaped as ``needs_you_rows`` returns them: a restart plan, a held, a blocked (no session: its run line), a
    waiting session the board already has a hand card for, a decision answered in its session, and a memory row."""
    return [
        {"kind": "restart plan", "ref": "ops/CC90, crm/CRM3", "rel": None, "n": 2, "requests": ["r1", "r2"],
         "units": ["u"], "unit_names": ["web x3"], "also_ships": [], "no_restart": [], "guards": [],
         "proof_rows": [], "age_s": 3600},
        {"kind": "held", "ref": "ops/CC91", "rel": "docs/Prompts/ops/Ops-CC91-X.md", "age_s": 7200, "quote": "not yet"},
        {"kind": "blocked", "ref": "ops/CC92", "rel": "docs/Prompts/ops/Ops-CC92-X.md", "age_s": 600,
         "reason": "which provider?", "session": None},
        {"kind": "waiting", "ref": "ops/CC93", "rel": None, "age_s": 300, "session": "abab1212", "waiting_on": None,
         "last_tool": None},
        {"kind": "decision", "ref": "ops/CC94", "rel": "docs/Prompts/ops/Ops-CC94-X.md", "status": "pending",
         "ask": "decision: A or B", "session": "cdcd3434", "age_s": None, "escalated": False},
        {"kind": "memory", "ref": "MEMORY.md", "rel": None, "age_s": None, "kb": 30.0, "cap": 25.0},
    ]


def needs(now, rows=None, **kw):
    import command_center as cc

    args = {"held": {"ops/cc91": ["ops/CC95", "ops/CC96"], "ops/cc92": ["ops/CC97"]},
            "hand_sids": {"abab1212-0000-4000-8000-000000000008"},
            "repo": "/opt/h", **kw}
    return cc.needs_items(rows if rows is not None else needs_rows(now), now, **args)


def test_needs_carries_kind_ref_title_why_at_blocks_and_the_line_to_type():
    items, total = needs(T, titles={"ops/CC91": "Held one"})
    by = {i["kind"]: i for i in items}
    assert all(set(i) == {"kind", "ref", "title", "why", "at", "blocks", "held_refs", "do", "answer", "where", "links", "quick", "id"} for i in items)
    plan, held, blocked = by["restart plan"], by["held"], by["blocked"]
    assert plan["blocks"] == 2 and plan["held_refs"] == ["ops/CC90", "crm/CRM3"] and plan["do"] == '/cc deploy-run --owner-ok "<your words>"' and "web x3" in plan["why"]
    assert plan["at"] == iso((T - 3600) // 60 * 60)
    assert held["title"] == "Held one" and held["blocks"] == 2 and held["held_refs"] == ["ops/CC95", "ops/CC96"] and held["do"] == '/cc unhold ops/CC91 --owner "<your words>"'
    assert "not yet" in held["why"] and held["at"] == iso((T - 7200) // 60 * 60)
    assert blocked["blocks"] == 1 and blocked["why"] == "which provider?"
    assert blocked["do"] == "run /opt/h/docs/Prompts/ops/Ops-CC92-X.md"  # pasted into a Claude Code session
    assert by["decision"]["do"] == "" and by["decision"]["at"] == "" and by["decision"]["blocks"] == 0  # its session
    assert by["memory"]["do"] == ""
    assert "waiting" not in by and total == 5  # the hand card has that session: no duplicate


def test_needs_is_capped_at_20_with_the_uncapped_total():
    rows = [{"kind": "held", "ref": f"ops/CC{n}", "rel": f"docs/Prompts/ops/Ops-CC{n}-X.md", "age_s": 60,
             "quote": "q"} for n in range(30)]
    items, total = needs(T, rows)
    assert len(items) == 20 and total == 30 and items[0]["ref"] == "ops/CC0"


def test_needs_at_is_stable_between_ticks_so_an_unchanged_board_hashes_the_same():
    a, _ = needs(T)
    for later in (59, 125, 600):  # each row's age_s grows with the clock; the wait began at the same time
        rows = [{**r, "age_s": r["age_s"] + later if r["age_s"] is not None else None} for r in needs_rows(T)]
        b, _ = needs(T + later, rows)
        assert a == b
        assert ps.board_hash({"cards": [], "needs": a, "needs_total": 5}) == ps.board_hash(
            {"cards": [], "needs": b, "needs_total": 5})
    moved = [{**i, "at": "2026-01-01T00:00:00+00:00"} for i in a]  # and an `at` alone never relaunches a sync
    assert ps.board_hash({"cards": [], "needs": a}) == ps.board_hash({"cards": [], "needs": moved})


def test_a_tick_puts_needs_and_card_blocks_on_the_board(sbox, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(tmp_path / "no-sessions"))
    write_prompt(sbox, "ops/Ops-CC97-Y.md", {"id": "CC97", "status": "pending", "depends_on": "[CC99]"})
    write_prompt(sbox, "ops/Ops-CC96-Y.md", {"id": "CC96", "status": "blocked", "needs_owner": '"which db?"'})
    pa.add("ops/CC99", "s1", "question", text="which db?", now=T - 60)
    assert run("conduct") == 0
    b = payload(tmp_path, 1)["board"]
    (card,) = [c for c in b["cards"] if c["kind"] == "question"]
    assert card["blocks"] == 1 and card["held_refs"] == ["ops/CC97"] and card["at"]
    assert b["needs_total"] == len(b["needs"]) >= 1
    row = next(i for i in b["needs"] if i["ref"] == "ops/CC96")
    assert row["kind"] == "blocked" and row["why"] == "which db?" and row["blocks"] == 0
    assert set(row) == {"kind", "ref", "title", "why", "at", "blocks", "held_refs", "do", "answer", "where", "links", "quick", "id"}
    assert sync_state(tmp_path)["hash"] == ps.board_hash(b)


def test_held_counts_follow_overlaps_and_waits_transitively(tmp_path, monkeypatch):
    """Owner 11-28 (M22W4 held 7 BI prompts unseen): X on a branch overlaps pending Y, Z waits on Y: X holds Y and Z;
    Y holds Z. Each held prompt counts once per holder."""
    import command_center as cc
    from conftest import commit_file, git

    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit_file(r, "README.md", "x", "init", when="2026-10-30T08:00:00")
    sha = commit_file(r, "modules/shared.py", "s", "x work", when="2026-10-30T09:00:00")
    write_prompt(r, "sec/Sec-X1-A.md", {"id": "X1", "status": "on-branch", "commit": f'"{sha[:9]}"'})
    write_prompt(r, "bi/Bi-Y1-A.md", {"id": "Y1", "status": "pending"}, "# Y1\nEdits `modules/shared.py`.\n")
    write_prompt(r, "bi/Bi-Z1-A.md", {"id": "Z1", "status": "pending", "depends_on": "[Y1]"}, "# Z1\n")
    write_prompt(r, "bi/Bi-W1-A.md", {"id": "W1", "status": "pending", "depends_on": "[Y1, Z1]"}, "# W1\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "prompts", env={"GIT_AUTHOR_DATE": "2026-10-30T10:00:00",
                                                  "GIT_COMMITTER_DATE": "2026-10-30T10:00:00"})
    (tmp_path / "config.json").write_text(json.dumps({"prompts": {"repo": str(r), "root": "docs/Prompts"}}))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    view = cc.View(cc.load_config(), T)
    got = cc.held_counts(view, {})
    assert got["sec/X1"] == 3 and got["bi/Y1"] == 2 and got["bi/Z1"] == 1 and "bi/W1" not in got
    assert cc.held_refs(view, {})["sec/X1"] == ["bi/Y1", "bi/W1", "bi/Z1"]  # nearest first, W1 once


def every_kind_rows():
    """One row of every kind ``needs_you_rows`` makes (a decision with and without ``escalated``)."""
    return [
        {"kind": "verify", "ref": "main", "rel": None, "age_s": None, "summary": "3 modules changed since /verify"},
        *needs_rows(T)[:1],
        {"kind": "deploy request", "ref": "ops/CC80", "rel": None, "age_s": 1800, "id": "r80", "session": "aaaa1111",
         "note": "web x3, 0 cr", "verify": "PASS", "proof_cost": 0},
        {"kind": "stale request", "ref": "ops/CC81", "rel": None, "age_s": 200000, "id": "r81",
         "stale": "stale: answered 2026-11-25, never run", "verify": None, "proof_cost": None},
        {"kind": "waiting", "ref": "ops/CC82", "rel": None, "age_s": 900, "session": "bbbb2222",
         "waiting_on": None, "last_tool": "Bash: pytest"},
        {"kind": "decision", "ref": "ops/CC83", "rel": "docs/Prompts/ops/Ops-CC83-X.md", "status": "pending",
         "ask": "decision: A or B", "session": None, "age_s": 3600, "escalated": False},
        {"kind": "decision", "ref": "ops/CC84", "rel": "docs/Prompts/ops/Ops-CC84-X.md", "status": "on-main",
         "ask": "decision: keep it?", "session": "cccc3333", "age_s": 700000, "escalated": True},
        *needs_rows(T)[1:3],
        {"kind": "owner-todo", "ref": "ops/OT-x", "rel": "docs/Prompts/ops/Ops-OT-x.md", "reason": "add a key",
         "parent": "x/C9", "session": None, "age_s": 5000},
        needs_rows(T)[5],
    ]


def test_an_unchanged_board_hashes_the_same_an_hour_later_for_every_needs_kind():
    """Round 3: a `why` with an age in it ("… 30 min ago …") changed the hash each tick: a billed sync every */2."""
    rows = every_kind_rows()
    later = [{**r, "age_s": r["age_s"] + 3600 if r.get("age_s") is not None else None} for r in rows]
    a, _ = needs(T, rows, hand_sids=set())
    b, _ = needs(T + 3600, later, hand_sids=set())
    assert {i["kind"] for i in a} == {"verify", "restart plan", "deploy request", "stale request", "waiting",
                                      "decision", "held", "blocked", "owner-todo", "memory"}
    assert [i["why"] for i in a] == [i["why"] for i in b]
    assert ps.board_hash({"cards": [], "needs": a}) == ps.board_hash({"cards": [], "needs": b})


def test_a_blocked_row_says_run_and_the_real_prompt_path_in_the_prompts_repo(sbox, tmp_path, capsys, monkeypatch):
    """Round 5: the owner pastes `run <abs path>` into a Claude Code session; `cc run` in a shell claims for the
    shell. The path is the prompt's own file in the repo the view reads, not the hooks clone."""
    from pathlib import Path

    import command_center as cc

    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(tmp_path / "no-sessions"))
    write_prompt(sbox, "ops/Ops-CC96-Y.md", {"id": "CC96", "status": "blocked", "needs_owner": '"which db?"'})
    assert run("conduct") == 0
    row = next(i for i in payload(tmp_path, 1)["board"]["needs"] if i["ref"] == "ops/CC96")
    want = sbox / "docs/Prompts/ops/Ops-CC96-Y.md"
    assert row["do"] == "run " + str(want)
    path = Path(row["do"].removeprefix("run "))
    assert path.is_absolute() and path.is_file() and path.resolve() == want.resolve()
    assert not str(path.resolve()).startswith(str(Path(cc.__file__).resolve().parent.parent) + os.sep)


def test_needs_keeps_the_20_that_hold_back_the_most_before_the_cap():
    """Round 6: the cap keeps the page's rank (blocks descending, oldest `at` first, unknown `at` last, stable ties),
    not the first 20 in needs_you_rows' kind order; needs_total stays uncapped."""
    import command_center as cc

    rows = [{"kind": "held", "ref": f"ops/CC{n}", "rel": f"docs/Prompts/ops/Ops-CC{n}-X.md",
             "age_s": None if n % 7 == 0 else 60 * (n + 1), "quote": "q"} for n in range(25)]
    held = {f"ops/cc{n}": [f"ops/H{n}-{k}" for k in range(n // 5)] for n in range(25)}  # the late rows hold most
    items, total = cc.needs_items(rows, T, held, set(), "/opt/h")
    assert total == 25 and len(items) == 20

    def key(i):
        return -i["blocks"], i["at"] == "", i["at"]

    # blocks n // 5 descending; then the oldest wait (the largest age, n + 1 minutes) first; an unknown age last
    want = sorted(range(25), key=lambda n: (-(n // 5), n % 7 == 0, -(n + 1)))[:20]
    assert [i["ref"] for i in items] == [f"ops/CC{n}" for n in want]
    assert items == sorted(items, key=key)  # in rank order
    assert items[0]["blocks"] == 4 and min(i["blocks"] for i in items) >= 1
    later = [{**r, "age_s": r["age_s"] + 3600 if r["age_s"] is not None else None} for r in rows]
    b, _ = cc.needs_items(later, T + 3600, held, set(), "/opt/h")
    assert ps.board_hash({"cards": [], "needs": items}) == ps.board_hash({"cards": [], "needs": b})


def test_a_hand_card_and_a_needs_row_for_the_same_ref_show_once_as_the_hand_card(sbox, tmp_path, capsys,
                                                                                    monkeypatch):
    """Round 7: the hand card's resume line leads to the session that asks it: a needs row with the same ref (any case,
    any kind but a restart plan, whose ref is a list) is dropped; needs_total counts after the drop."""
    import command_center as cc

    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(tmp_path / "no-sessions"))
    sid = "cdcd3434-0000-4000-8000-000000000009"
    hand = {"id": f"hand-{sid}", "kind": "hand", "wait": "turn", "ref": "engine/R20", "title": "R20", "sid": sid,
            "running": False, "resume": f"/resume {sid}", "text": "", "at": iso(T - 600), "name": "cdcd3434",
            "task": "", "reason": "", "truncated": False, "tty": None, "cwd": ""}
    monkeypatch.setattr(cc, "hand_board", lambda *a, **k: [hand])
    plan = {**needs_rows(T)[0], "ref": "engine/R20, ops/CC90"}  # its ref is a list: it stays
    rows = [{"kind": "decision", "ref": "Engine/R20", "rel": "docs/Prompts/engine/Engine-R20-X.md",
             "status": "pending", "ask": "decision: which way?", "session": "other-session", "age_s": 600,
             "escalated": False},
            plan,
            {"kind": "owner-todo", "ref": "ops/OT-x", "rel": "docs/Prompts/ops/Ops-OT-x.md", "reason": "add a key",
             "parent": None, "session": None, "age_s": 60}]
    monkeypatch.setattr(cc, "needs_you_rows", lambda view, rows_=None: rows)
    assert run("conduct") == 0
    b = payload(tmp_path, 1)["board"]
    assert [c["ref"] for c in b["cards"] if c["kind"] == "hand"] == ["engine/R20"]
    assert [i["kind"] for i in b["needs"] if i["ref"].lower() == "engine/r20"] == []
    assert {i["kind"] for i in b["needs"]} == {"restart plan", "owner-todo"} and b["needs_total"] == 2


# --- CC68: Enhanced Auto Mode on the board ------------------------------------------------------------------------

def test_the_hash_ignores_the_memory_derived_cap_and_memory():
    a = {"cards": [], "conduct": {"on": True, "mode": "auto", "cap": 1, "cap_max": 4, "mem_gb": 3.1, "working": 1}}
    b = {"cards": [], "conduct": {"on": True, "mode": "auto", "cap": 2, "cap_max": 4, "mem_gb": 2.2, "working": 1}}
    assert ps.board_hash(a) == ps.board_hash(b)
    c = {"cards": [], "conduct": {**b["conduct"], "working": 2}}  # a real change still pushes
    assert ps.board_hash(c) != ps.board_hash(b)


def test_an_auto_tick_puts_mode_cap_and_ready_waits_on_the_board(sbox, tmp_path, capsys, monkeypatch):
    import slots
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(tmp_path / "no-sessions"))
    real = slots.memory()
    monkeypatch.setattr(slots, "memory", lambda: {**real, "available_kb": int(3.1 * 1048576)})
    write_prompt(sbox, "ops/Ops-CC97-Y.md", {"id": "CC97", "status": "pending", "needs_owner": '"yes: pick a tier"'})
    write_prompt(sbox, "ops/Ops-CC96-Y.md", {"id": "CC96", "status": "pending", "cost": '"~575 credits"'})
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"]["cap_mode"] = "auto"
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    assert run("conduct") == 0
    b = payload(tmp_path, 1)["board"]
    assert b["conduct"]["mode"] == "auto" and b["conduct"]["cap_max"] == 4 and b["conduct"]["cap"] == 1
    assert {w["ref"] for w in b["ready_waits"]} == {"ops/CC97", "ops/CC96"} and b["ready_total"] == 2
    row = next(i for i in b["needs"] if i["ref"] == "ops/CC97")
    assert row["ready"] is True
    assert [x for x in argv_lines(tmp_path) if "cc-ops-CC99" in x]  # the free one started
    assert not [x for x in argv_lines(tmp_path) if "cc-ops-CC96" in x or "cc-ops-CC97" in x]


def test_a_plan_card_from_a_conductor_session_is_ready(sbox, tmp_path, monkeypatch):
    import prompt_conduct as pcd
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(tmp_path / "no-sessions"))
    pcd.save_state({"sessions": {"ops/CC99": {"ref": "ops/CC99", "name": "cc-ops-CC99", "sid": "s1", "stage": "plan",
                                             "state": "waiting_owner", "launched_at": T - 600, "stage_at": T - 600,
                                             "retired": [], "path": "/x"}}})
    pa.add("ops/CC99", "s1", "plan", text="the plan", now=T - 60)
    assert run("conduct") == 0
    b = payload(tmp_path, 1)["board"]
    (card,) = [c for c in b["cards"] if c["kind"] == "plan"]
    assert card["ready"] is True and b["ready_total"] >= 1


def test_board_words_drop_the_memory_numbers_so_a_hovering_floor_never_pushes():
    """CC68 verify: a moving number in Next/stops changed the hash each tick (a billed sync). CC84: the texts come from
    ``decide`` itself, so new wording ``calm_words`` does not know fails here."""
    import command_center as cc
    import prompt_conduct as pcd
    from test_conduct import auto, cand, inp

    def calmed(**over):
        out = pcd.decide({}, inp(**{"cfg": auto(), "mem_gb": 4.0, "candidates": [cand(1)], **over}))
        (stop,) = out["stops"]
        assert out["next"][0]["why"] == stop
        return cc.calm_words(stop)

    assert calmed(mem_gb=2.2) == calmed(mem_gb=2.4) == "Memory is below the 2.5 GB floor"
    assert (calmed(guard="MemAvailable 1.20 GB < 1.5 GB") == calmed(guard="MemAvailable 1.31 GB < 1.5 GB")
            == "Memory is below the 1.5 GB floor")
    assert (calmed(guard="memory pressure avg10 25.0 > 20") == calmed(guard="memory pressure avg10 31.4 > 20")
            == "Memory is under pressure")
    assert (calmed(pace=91.0) == calmed(pace=97.0)
            == "This week's usage is at or over the 90% limit: running sessions finish, none start")


# --- CC69: every live session in Working now ------------------------------------------------------------------------

def test_the_hash_ignores_a_working_rows_state_tty_since_and_what_but_not_a_new_row_or_stage():
    row = {"origin": "hand", "ref": "ops/CC99", "title": "X", "stage": "running", "state": "working", "tty": "pts/9",
           "since": "2026-11-29T08:00:00+00:00", "sid": "h1h1h1h1", "what": ""}
    a = {"cards": [], "working": [row], "working_total": 1}
    flipped = {**a, "working": [{**row, "state": "background", "what": "sandbox tests", "tty": None,
                                 "since": "2026-11-29T08:30:00+00:00"}]}
    assert ps.board_hash(a) == ps.board_hash(flipped)  # a turn flip launches no billed sync
    assert ps.board_hash(a) != ps.board_hash({**a, "working": [{**row, "stage": "on-branch"}]})
    two = {**a, "working": [row, {**row, "sid": "h2h2h2h2"}], "working_total": 2}
    assert ps.board_hash(a) != ps.board_hash(two)


# --- CC71: answer decisions on the desk, links, honest session rows -------------------------------------------------

def test_ingest_applies_each_needs_answer_once_newest_per_ref(tmp_path):
    """A ``needs/<id>`` doc ``{ref, text, at}`` newer than ``needs_applied_at`` becomes one ``answered: <words>``
    write, applied once, oldest first; a refused ref is a line; a later read of the same docs applies nothing."""
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 3, "at": T - 60})
    wrote = []

    def needs_answer(ref, words):
        if ref == "ops/CC404":
            raise LookupError("no prompt matches 'ops/CC404'")
        wrote.append((ref, words))
        return f"{ref}: needs_owner answered"

    docs = {"ops_CC2": {"ref": "ops/CC2", "text": "yes", "at": "2026-10-30T15:58:00-04:00"},
            "ops_CC1": {"ref": "ops/CC1", "text": "  not now\nlater  ", "at": "2026-10-30T15:57:00-04:00"},
            "bad": {"ref": "ops/CC404", "text": "yes", "at": "2026-10-30T15:57:30-04:00"},
            "empty": {"ref": "ops/CC5", "text": "   ", "at": "2026-10-30T15:59:00-04:00"},
            "junk": {"text": "yes", "at": "2026-10-30T15:59:30-04:00"}}
    ps.out_path(c, 3).write_text(json.dumps({"answers": {}, "needs": docs}))
    msgs = ps.ingest(c, s, T, None, set(), None, None, needs_answer)
    assert wrote == [("ops/CC1", "answered: not now later"), ("ops/CC2", "answered: yes")]
    assert s["needs_applied_at"] == "2026-10-30T15:58:00-04:00"
    assert any("ops/CC404" in m and "no prompt matches" in m for m in msgs)
    s["running"] = {"n": 4, "at": T}
    docs["ops_CC3"] = {"ref": "ops/CC3", "text": "no longer needed (owner, page)", "at": "2026-10-30T16:01:00-04:00"}
    ps.out_path(c, 4).write_text(json.dumps({"answers": {}, "needs": docs}))
    ps.ingest(c, s, T, None, set(), None, None, needs_answer)
    assert wrote[2:] == [("ops/CC3", "answered: no longer needed (owner, page)")]


def test_the_sync_is_told_to_read_the_needs_collection():
    text = ps.instructions("https://claude.ai/artifact/P", ps.Path("/s/payload-1.json"), ps.Path("/s/board-1.json"),
                           ps.Path("/s/out-1.json"))
    assert "collection needs" in text and '"needs": {<doc id>: <doc body>' in text


def test_due_reads_the_page_every_30_min_while_a_decision_is_answerable_here():
    c = ps.config({})
    b = {"cards": [], "start": [], "conduct": {"on": True}, "needs": [{"kind": "decision", "answer": "here"}]}
    assert ps.due(st(polled_at=T - 1800), "h", b, T, c)[0] == "poll"
    assert ps.due(st(polled_at=T - 1799), "h", b, T, c)[0] == "skip"
    only_elsewhere = {**b, "needs": [{"kind": "verify", "answer": "elsewhere"}]}
    assert ps.due(st(polled_at=T - 1800), "h", only_elsewhere, T, c)[0] == "idle"


def test_links_are_https_only_and_lose_trailing_punctuation():
    text = ("UX23 design gate: approve at https://claude.ai/artifact/27cCdAoGw4whhtXFAP4s7K ; or "
            "(see https://claude.ai/artifact/GkwDjLRa3UpmVZmmtJGQtK). http://x.test/no javascript:alert(1)")
    assert ps.links(text) == ["https://claude.ai/artifact/27cCdAoGw4whhtXFAP4s7K",
                              "https://claude.ai/artifact/GkwDjLRa3UpmVZmmtJGQtK"]


def test_quick_replies_only_for_a_plain_yes_question():
    assert ps.quick("yes: apply the migration by hand") == ["yes", "not now"]
    assert ps.quick("yes, three: (1) …") == []
    assert ps.quick("OK the paid re-seed?") == []


def test_where_a_row_is_answered():
    assert ps.answer_where("decision", "yes: OK the build", []) == "here"
    assert ps.answer_where("decision", "approve at https://claude.ai/artifact/X", ["https://claude.ai/artifact/X"]) == "artifact"
    assert ps.answer_where("decision", "type the Turnstile secret with ! into the vault", []) == "elsewhere"
    assert ps.answer_where("blocked", "which provider?", []) == "elsewhere"
    assert ps.answer_where("verify", "", []) == "elsewhere"


def test_an_ended_holder_is_lost_only_while_its_prompt_is_mid_stage():
    """CRM25b (owner 11-29): its session ended after the handoff (prompt on-main) and still read "terminal hung up".
    The tracker stores "other" for a deliberate close from some clients too, so the reason alone cannot tell: the
    holder is lost only while its prompt is still running (an unfinished stage)."""
    assert hands([lost("done-stage")], holders={"done-stage"}, unfinished=set()) == []
    (c,) = hands([lost("mid")], holders={"mid"}, unfinished={"mid"})
    assert c["wait"] == "lost"
    assert hands([lost("quit", end_reason="prompt_input_exit")], holders={"quit"}, unfinished={"quit"}) == []
    assert hands([lost("out", end_reason="logout")], holders={"out"}, unfinished={"out"}) == []


def test_a_path_titled_session_resolves_to_its_ref_and_shows_once():
    """L10 showed twice: once by ref, once titled with the prompt's full PATH (its tracker named no prompt_file)."""
    by_ref = hand("a1", prompt_file="Documentation/Prompts/Ops/Pending/Ops-CC99-X.md", waited_min=50)
    by_path = hand("b2", prompt_file=None, task="/opt/neurogenserver/Documentation/Prompts/Ops/Pending/Ops-CC99-X.md",
                   waited_min=40)
    (c,) = hands([by_ref, by_path])
    assert (c["ref"], c["title"], c["sid"]) == ("ops/CC99", "The thing", "a1")
    (c,) = hands([by_path])
    assert (c["ref"], c["title"]) == ("ops/CC99", "The thing")


def test_a_needs_row_says_where_it_is_answered_with_links_and_quick_replies():
    rows = [{"kind": "decision", "ref": "ux/UX23", "rel": "d/UX-UX23.md", "status": "pending", "session": None,
             "ask": "UX23 design gate: approve 21 layout questions at https://claude.ai/artifact/27cCdAoGw4whhtXFAP4s7K ;"
                    " copy-only half builds meanwhile", "age_s": 60, "escalated": False},
            {"kind": "decision", "ref": "funnels/WB5", "rel": "d/F-WB5.md", "status": "pending", "session": None,
             "ask": "yes: apply the migration by hand", "age_s": 60, "escalated": False},
            {"kind": "held", "ref": "ops/CC91", "rel": "d/O-CC91.md", "age_s": 60, "quote": "not yet"}]
    items, _ = needs(T, rows)
    by = {i["ref"]: i for i in items}
    assert by["ux/UX23"]["answer"] == "artifact"
    assert by["ux/UX23"]["links"] == ["https://claude.ai/artifact/27cCdAoGw4whhtXFAP4s7K"]
    assert by["funnels/WB5"]["answer"] == "here" and by["funnels/WB5"]["quick"] == ["yes", "not now"]
    assert by["funnels/WB5"]["id"] == "funnels_WB5"
    assert by["ops/CC91"]["answer"] == "elsewhere" and by["ops/CC91"]["where"]
    assert by["ops/CC91"]["do"] == '/cc unhold ops/CC91 --owner "<your words>"'  # the copy line is kept


def test_last_deploy_words_name_where_it_stopped_and_why():
    import command_center as cc

    rec = {"id": "20261128T190049", "at": T, "units": ["web", "neurogenserver-celery", "neurogenserver-celery-beat"],
           "result": "failed at neurogenserver-celery-beat: memory below the floor before neurogenserver-celery-beat: "
                     "1404 MB available, needs 1500", "deployed": []}
    got = cc.last_deploy_board(rec)
    assert got["ok"] is False and got["id"] == "20261128T190049"
    assert got["line"] == "last deploy stopped at celery-beat: memory 1404 MB < 1500"
    assert got["restarted"] == ["web", "celery"]
    assert cc.last_deploy_board({**rec, "result": "ok"})["line"] == "last deploy OK"
    assert cc.last_deploy_board(None) is None


def test_a_failed_last_deploy_is_a_needs_row_at_the_top_and_an_ok_one_is_not():
    import command_center as cc

    failed = {"id": "d1", "ok": False, "line": "last deploy stopped at celery-beat: memory 1404 MB < 1500",
              "restarted": ["web", "celery"], "stopped": "celery-beat", "reason": "memory 1404 MB < 1500"}
    row = cc.deploy_needs_row(failed)
    assert row["kind"] == "deploy" and row["answer"] == "elsewhere" and row["do"] == "/cc deploy-ready"
    assert "celery-beat" in row["why"] and "web, celery" in row["why"] and row["at"] == ""
    assert cc.deploy_needs_row({**failed, "ok": True}) is None and cc.deploy_needs_row(None) is None


def test_the_hash_moves_with_a_new_deploy_record_or_proofs_count_only():
    a = {"cards": [], "proofs_owed": 73, "last_deploy": {"id": "d1", "ok": False, "line": "x"}}
    assert ps.board_hash(a) == ps.board_hash(dict(a))
    assert ps.board_hash(a) != ps.board_hash({**a, "proofs_owed": 74})
    assert ps.board_hash(a) != ps.board_hash({**a, "last_deploy": {"id": "d2", "ok": True, "line": "y"}})


def test_a_tick_writes_a_page_answer_into_the_prompt_and_the_row_leaves_needs_you(sbox, tmp_path, capsys,
                                                                                  monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(tmp_path / "no-sessions"))
    write_prompt(sbox, "ops/Ops-CC96-Y.md", {"id": "CC96", "status": "pending", "needs_owner": '"yes: pick a tier"'})
    assert run("conduct") == 0
    b = payload(tmp_path, 1)["board"]
    row = next(i for i in b["needs"] if i["ref"] == "ops/CC96")
    assert row["answer"] == "here" and row["quick"] == ["yes", "not now"]
    assert "proofs_owed" in b and "last_deploy" in b and "deploy_windows" in b
    docs = {row["id"]: {"ref": "ops/CC96", "text": "yes", "at": "2026-10-30T15:58:00-04:00"}}
    (tmp_path / "sync" / "out-1.json").write_text(json.dumps({"answers": {}, "needs": docs}))
    assert run("conduct") == 0
    text = (sbox / "docs/Prompts/ops/Ops-CC96-Y.md").read_text()
    assert re.search(r'^needs_owner: "?answered: yes"?$', text, re.M), text[:400]
    assert sync_state(tmp_path)["needs_applied_at"] == "2026-10-30T15:58:00-04:00"
    b = payload(tmp_path, 2)["board"]
    assert not [i for i in b["needs"] if i["ref"] == "ops/CC96"]
    assert b["needs_applied_at"] == "2026-10-30T15:58:00-04:00"


def test_the_board_sends_every_blocked_prompt_sorted_by_ref(sbox, tmp_path):
    """CC145: the desk's Blocked list carries every blocked prompt (it was cut at 10), in ref order."""
    for i in reversed(range(10, 46)):
        write_prompt(sbox, f"ops/Ops-B{i}-X.md", {"id": f"B{i}", "status": "blocked", "needs_owner": '"which one?"'})
    assert run("conduct") == 0
    b = payload(tmp_path, 1)["board"]
    refs = [r["ref"] for r in b["blocked"]]
    assert len(refs) == 36 == b["blocked_total"] and refs == sorted(refs)


# --- CC70: Adopt on the page -------------------------------------------------------------------------------------------

def test_ingest_carries_an_adopt_press_as_its_own_op(tmp_path):
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 3, "at": T - 60})
    ops = []
    starts = {"ops_CC97": {"ref": "ops/CC97", "at": "2026-10-30T15:57:00-04:00", "op": "adopt"}}
    ps.out_path(c, 3).write_text(json.dumps({"answers": {}, "starts": starts}))
    msgs = ps.ingest(c, s, T, None, set(), None, lambda op, ref: ops.append((op, ref)) or "queued")
    assert ops == [("adopt", "ops/CC97")] and s["start_applied_at"] == "2026-10-30T15:57:00-04:00"
    assert msgs == ["adopt from the page (2026-10-30T15:57:00-04:00): queued"]
    assert not ps.queue_op_ok("adopt", ps.QUEUE_DOC)  # adopt names a prompt, never the whole queue


def test_a_stuck_prompt_shows_on_the_board_and_an_adopt_press_launches_it_land_only(sbox, tmp_path, capsys):
    """CC70: an on-branch prompt whose session is gone is under "Stuck, no session"; the page's Adopt is taken in by
    the next tick, which (no transcript to resume) starts a fresh session told to land the branch."""
    write_prompt(sbox, "ops/Ops-CC97-Stuck.md", {"id": "CC97", "status": "on-branch", "title": "Stuck one",
                                                "session_id": "dead0000-0000-4000-8000-000000000097"})
    assert run("conduct") == 0  # pushes sync 1
    b = payload(tmp_path, 1)["board"]
    assert [r["ref"] for r in b["adoptable"]] == ["ops/CC97"] and b["adoptable_total"] == 1
    assert b["adoptable"][0]["status"] == "on-branch" and b["adoptable"][0]["queued"] == ""
    assert not any("cc-ops-CC97" in x for x in argv_lines(tmp_path))  # nothing adopts it without a press
    (tmp_path / "sync" / "out-1.json").write_text(json.dumps(
        {"answers": {}, "starts": {"ops_CC97": {"ref": "ops/CC97", "at": "2026-10-30T16:05:00-04:00", "op": "adopt"}}}))
    capsys.readouterr()
    assert run("conduct") == 0
    out = capsys.readouterr().out
    assert "adopt from the page" in out and "start  ops/CC97" in out
    launch = [x for x in argv_lines(tmp_path) if "cc-ops-CC97" in x]
    assert len(launch) == 1 and "--permission-mode plan" in launch[0]
    assert "land and prove it, rebuild nothing" in (tmp_path / "state" / "claude-argv").read_text()  # its 2nd line
    e = conductor_state(tmp_path)["sessions"]["ops/CC97"]
    assert e["adopted"] is True and conductor_state(tmp_path)["adopt"] == []


# --- CC82: the board push needs no Bash, and a failed push is retried --------------------------------------------

def test_launch_writes_the_board_alone_to_its_own_file(tmp_path):
    c = cfg(tmp_path)
    b = {"cards": [{"id": "a1", "text": "x" * 70000}], "start": []}
    seen = []
    assert ps.launch(c, st(n=6), b, ["/x/a.png"], "h", "push", T, "claude", lambda a: (seen.append(a), (0, ""))[1]) is None
    assert json.loads(ps.board_path(c, 7).read_text()) == b
    assert json.loads(ps.payload_path(c, 7).read_text())["uploads"] == ["/x/a.png"]
    assert str(ps.board_path(c, 7)) in seen[0][-1]


def test_step_3_uploads_the_board_as_an_asset_and_sets_a_small_pointer(tmp_path):
    """CC71b: since 2026-12-01 17:31 the db write takes inline data only (no file_path), and a 52-132 KB board could not
    be sent (76 failed pushes). The board goes up as an asset by its path; state/board holds only a pointer to it."""
    c = cfg(tmp_path)
    text = ps.instructions("https://claude.ai/artifact/P", ps.payload_path(c, 3), ps.board_path(c, 3), ps.out_path(c, 3))
    step3 = next(line for line in text.splitlines() if line.startswith("3)"))
    assert "upload_asset" in step3 and str(ps.board_path(c, 3)) in step3
    assert "db_write" in step3 and "state/board" in step3 and '"asset_url"' in step3 and '"asset_id"' in step3
    assert "file_path" not in text  # no db write and no upload is told to take a file_path
    assert not re.search(r"bash|extract|retyp", text, re.I)
    assert '"board_set"' in text and '"board_asset"' in text


def test_step_3_deletes_only_the_previous_board_asset_after_the_set(tmp_path):
    c = cfg(tmp_path)
    text = ps.instructions("https://claude.ai/artifact/P", ps.payload_path(c, 3), ps.board_path(c, 3), ps.out_path(c, 3),
                           prev_board_asset="oldid123")
    assert "delete_asset" in text and "oldid123" in text
    assert "delete_asset" not in ps.instructions("https://claude.ai/artifact/P", ps.payload_path(c, 3),
                                                 ps.board_path(c, 3), ps.out_path(c, 3)).split("If the set failed")[0]


def test_launch_hands_the_recorded_board_asset_to_delete(tmp_path):
    c = cfg(tmp_path)
    seen = []
    s = st(n=6, board_asset={"id": "prev9", "url": "/_blob/prev9"})
    assert ps.launch(c, s, board(), [], "h", "push", T, "claude", lambda a: (seen.append(a), (0, ""))[1]) is None
    assert "prev9" in seen[0][-1]


def test_the_sync_may_use_the_artifact_asset_and_db_tools(tmp_path):
    a = ps.argv(cfg(tmp_path), "claude", 3, "do it")
    tools = a[a.index("--allowedTools") + 1].split(",")
    for t in ("upload_asset", "delete_asset", "db_get", "db_list", "db_write"):
        assert f"mcp__claude-artifacts__{t}" in tools
    assert "Bash" not in " ".join(a)


def test_a_set_board_records_its_asset_and_a_failed_one_keeps_the_old(tmp_path):
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 12, "at": T - 60}, board_asset={"id": "old", "url": "/_blob/old"})
    ps.out_path(c, 12).write_text(json.dumps({"answers": {}, "board_set": True,
                                              "board_asset": {"id": "new1", "url": "/_blob/new1"}}))
    ps.ingest(c, s, T, None, set(), None)
    assert s["board_asset"] == {"id": "new1", "url": "/_blob/new1"}
    s["running"] = {"n": 13, "at": T - 60}
    ps.out_path(c, 13).write_text(json.dumps({"answers": {}, "board_set": False, "error": "board set refused",
                                              "board_asset": {"id": "x", "url": "/_blob/x"}}))
    ps.ingest(c, s, T, None, set(), None)
    assert s["board_asset"] == {"id": "new1", "url": "/_blob/new1"}  # the page still points at new1
    s["running"] = {"n": 14, "at": T - 60}
    ps.out_path(c, 14).write_text(json.dumps({"answers": {}, "board_set": True,
                                              "board_asset": {"id": "e", "url": "https://evil/x"}}))
    ps.ingest(c, s, T, None, set(), None)
    assert s["board_asset"] == {"id": "new1", "url": "/_blob/new1"}  # only a /_blob/ url is kept


@pytest.mark.parametrize("out", [
    {"board_set": False, "error": "step 3 failed: the set was refused"},
    {"error": "step 3 not done: state/board was NOT set. Bash is denied in this session"},
])
def test_a_failed_board_write_is_pushed_again_next_tick_and_said(tmp_path, out):
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 9, "at": T - 60})
    got, started = [], []
    ps.out_path(c, 9).write_text(json.dumps({
        "answers": {"a1": {"kind": "approve", "text": ""}},
        "starts": {"_queue": {"ref": "ops/CC5", "at": "2026-10-30T15:59:00-04:00"}}, **out}))
    msgs = ps.ingest(c, s, T, lambda *a: got.append(a), {"a1"}, None, lambda op, ref: started.append(ref) or "ok")
    assert got == [("a1", "", "approve")] and started == ["ops/CC5"]  # the page's presses still count
    assert s["hash"] is None and ps.due(s, "h", board(), T, c)[0] == "push"
    assert f"sync 9: board not set: {out['error'][:120]}: pushed again next tick" in msgs
    assert s["board_error"] == {"n": 9, "error": out["error"][:120]}


def test_a_clean_sync_keeps_the_hash_and_clears_a_past_failure(tmp_path):
    c = cfg(tmp_path)
    (tmp_path / "sync").mkdir()
    s = st(running={"n": 10, "at": T - 60}, board_error={"n": 9, "error": "x"})
    ps.out_path(c, 10).write_text(json.dumps({"answers": {}, "board_set": True}))
    assert ps.ingest(c, s, T, None, set(), None) == []
    assert s["hash"] == "h" and s["board_error"] is None and ps.due(s, "h", board(), T, c)[0] != "push"
    s["running"] = {"n": 11, "at": T - 60}
    ps.out_path(c, 11).write_text(json.dumps({"answers": {}, "error": "upload of /x/a.png failed"}))
    assert ps.ingest(c, s, T, None, set(), None) == [] and s["hash"] == "h"  # not a board error


def test_the_sync_line_shows_the_last_failed_push():
    import command_center as cc
    line = cc.sync_line({"enabled": True, "what": "push", "why": "the board changed", "cards": 2,
                         "board_error": {"n": 9, "error": "set refused"}})
    assert "last push failed: sync 9: set refused" in line
    assert "last push failed" not in cc.sync_line({"enabled": True, "what": "idle", "why": "x", "board_error": None})
