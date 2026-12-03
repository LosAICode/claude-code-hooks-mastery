"""CC69: the Approval Desk's Working now lists every live session, the conductor's and the owner's hand-started ones.
Pure: ``command_center.working_rows`` over plain dicts, no tracker files, no ``ps``."""
from datetime import datetime, timezone

import pytest

try:
    import command_center as cc
    import prompt_sync as ps
except ImportError:  # the tests fail one by one, not at collection
    cc = ps = None

T = datetime(2026, 11, 29, 9, 0, tzinfo=timezone.utc).timestamp()
INPUT = "Claude is waiting for your input"
PERMISSION = "Claude needs your permission to use Bash"


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def tracker(sid, state="working", reason=None, prompt="Documentation/Prompts/Ops/Pending/Ops-CC99-X.md", **kw):
    return {"session_id": sid, "state": state, "waiting_reason": reason, "prompt_file": prompt,
            "started": iso(T - 3600), "task": "run the thing", **kw}


CONDUCTOR = {"ops/CC90": {"sid": "c0c0c0c0-1111", "retired": ["c0c0dead-2222"], "stage": "running",
                          "state": "working", "stage_at": T - 600}}
HOLDERS = {"h1h1h1h1-3333": ("ops/CC99", "The thing")}
STAGES = {"ops/CC99": ("running", iso(T - 1200))}


def rows(tracker_sessions, live, conductor=CONDUCTOR, holders=HOLDERS, background=None):
    return cc.working_rows(conductor, tracker_sessions, live, holders, T, stages=STAGES, background=background)


def test_a_conductor_and_a_live_hand_session_both_come_back_with_every_field():
    out = rows([tracker("h1h1h1h1-3333")], {"c0c0c0c0-1111": {"tty": None, "name": "cc-ops-CC90"},
                                            "h1h1h1h1-3333": {"tty": "pts/9", "name": "x"}})
    assert [r["origin"] for r in out] == ["conductor", "hand"]
    con, hand = out
    assert con == {"origin": "conductor", "ref": "ops/CC90", "title": "", "stage": "running", "state": "working",
                   "tty": None, "since": iso(T - 600), "sid": "c0c0c0c0", "what": ""}
    assert hand == {"origin": "hand", "ref": "ops/CC99", "title": "The thing", "stage": "running", "state": "working",
                    "tty": "pts/9", "since": iso(T - 1200), "sid": "h1h1h1h1", "what": ""}


def test_a_conductor_sid_current_or_retired_is_never_a_hand_row():
    live = {s: {"tty": None, "name": "x"} for s in ("c0c0c0c0-1111", "c0c0dead-2222")}
    out = rows([tracker("c0c0c0c0-1111"), tracker("c0c0dead-2222")], live)
    assert [r["origin"] for r in out] == ["conductor"]


def test_ended_or_not_live_sessions_are_left_out():
    out = rows([tracker("h1h1h1h1-3333", state="ended"), tracker("gone0000-4444")],
               {"h1h1h1h1-3333": {"tty": "pts/9", "name": "x"}}, conductor={})
    assert out == []


def test_the_sync_session_is_left_out_or_each_sync_would_launch_the_next():
    out = rows([tracker("5y5y5y5y-5555")], {"5y5y5y5y-5555": {"tty": None, "name": ps.NAME + "-221"}}, conductor={})
    assert out == []


def test_a_session_with_no_prompt_comes_last_with_its_redacted_task():
    secret = "sk-ant-" + "a" * 40
    live = {"n0n0n0n0-6666": {"tty": "pts/3", "name": "x"}, "h1h1h1h1-3333": {"tty": "pts/9", "name": "x"}}
    out = rows([tracker("n0n0n0n0-6666", prompt=None, task="look at " + secret + " " + "y" * 300),
                tracker("h1h1h1h1-3333")], live, conductor={})
    assert [r["sid"] for r in out] == ["h1h1h1h1", "n0n0n0n0"]
    adhoc = out[-1]
    assert adhoc["ref"] == "" and adhoc["stage"] == "" and adhoc["since"] == iso(T - 3600)
    assert secret not in adhoc["task"] and len(adhoc["task"]) <= 120


def test_a_prompt_found_by_its_file_name_when_the_holder_map_misses():
    out = cc.working_rows({}, [tracker("z9z9z9z9-7777")], {"z9z9z9z9-7777": {"tty": None, "name": "x"}}, {}, T,
                          refs={"Ops-CC99-X.md": ("ops/CC99", "The thing")}, stages=STAGES)
    assert (out[0]["ref"], out[0]["title"], out[0]["stage"]) == ("ops/CC99", "The thing", "running")


@pytest.mark.parametrize("state,reason,want", [("waiting_on_owner", INPUT, "waiting_owner"),
                                               ("waiting_on_owner", PERMISSION, "permission"),
                                               ("idle", None, "idle"), ("working", None, "working")])
def test_the_state_word_follows_the_tracker(state, reason, want):
    out = rows([tracker("h1h1h1h1-3333", state=state, reason=reason)], {"h1h1h1h1-3333": {"tty": None, "name": "x"}},
               conductor={})
    assert out[0]["state"] == want


def test_a_turn_end_with_its_own_background_work_running_is_background_not_waiting():
    live = {"h1h1h1h1-3333": {"tty": "pts/9", "name": "x"}}
    bg = {"h1h1h1h1-3333": "sandbox tests"}
    out = rows([tracker("h1h1h1h1-3333", state="waiting_on_owner", reason=INPUT)], live, conductor={}, background=bg)
    assert (out[0]["state"], out[0]["what"]) == ("background", "sandbox tests")
    # a permission dialog still waits on the owner, background work or not
    out = rows([tracker("h1h1h1h1-3333", state="waiting_on_owner", reason=PERMISSION)], live, conductor={},
               background=bg)
    assert out[0]["state"] == "permission"


def test_a_conductor_session_waiting_with_background_work_is_background():
    con = {"ops/CC90": {**CONDUCTOR["ops/CC90"], "state": "waiting_owner"}}
    out = rows([], {}, conductor=con, background={"c0c0c0c0-1111": "tests"})
    assert (out[0]["state"], out[0]["what"]) == ("background", "tests")


def test_hand_cards_leave_out_a_turn_end_whose_background_work_runs():
    s = {"session_id": "h1h1h1h1-3333", "state": "waiting_on_owner", "waiting_reason": INPUT,
         "waiting_since": iso(T - 3600), "prompt_file": "x.md", "transcript_path": None}
    live = {"h1h1h1h1-3333": {"tty": "pts/9", "name": "x"}}
    args = ([s], live, set(), lambda p: "", T, ps.config({}))
    assert len(ps.hand_cards(*args)) == 1
    assert ps.hand_cards(*args, background={"h1h1h1h1-3333": "sandbox tests"}) == []


@pytest.mark.parametrize("cmd,want", [
    ("cd /w && venv/bin/python scripts/affected_tests.py --run --sbx /var/tmp/sbx-x > /var/tmp/a.log", "sandbox tests"),
    ("scripts/run_sandboxed_tests.sh --root=/var/tmp/sbx tests/x.py", "sandbox tests"),
    ("venv/bin/python scripts/run_tests.py --list f.txt", "tests"),
    ("python -m pytest tests/test_x.py", "tests"),
    ("sleep 600", "a shell command")])
def test_what_a_background_command_runs_is_named_in_fixed_words(cmd, want):
    assert cc.background_what(cmd) == want


def test_more_than_twenty_rows_keep_twenty_and_the_board_reports_the_total():
    live = {f"h{i:07d}-x": {"tty": None, "name": "x"} for i in range(25)}
    out = rows([tracker(s, prompt=None) for s in live], live, conductor={})
    assert len(out) == 25
    board = cc.working_board(out)
    assert len(board["working"]) == 20 and board["working_total"] == 25
