# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC26 (2026-11-09): Tell lines name sessions the way SendMessage addresses them, an owed proof with no live holder
is recorded (``proof_owed``) and listed in /cc, a session counts as live while its process is, ``request`` names the
deploy coordinator and never the requester, ``set`` stamps each stage's time, the restart window fits the plan."""
import json
import os
from datetime import datetime
from pathlib import Path

import pytest

import command_center as cc
import prompt_center as pc
import prompt_ready as pr
from test_command_center_cc9 import LIVE_SID, NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_prompt_join import session, write_sessions

OTHER = "dddd4444-0000-0000-0000-000000000004"
GONE = "eeee5555-0000-0000-0000-000000000005"
DEAD_PID = 4_194_000  # above any pid this box hands out and never ours
A1 = "docs/Prompts/agents/Agents-A1-X.md"
A2 = "docs/Prompts/agents/Agents-A2-X.md"


def view():
    return cc.View(cc.load_config(), datetime.fromisoformat(NOW).timestamp())


def meta_of(box, rel):
    return pc.parse_frontmatter((box / rel).read_text())[0]


@pytest.fixture
def names(tmp_path, monkeypatch):
    """The Claude Code sessions dir (``<pid>.json``: pid, sessionId, name)."""
    d = tmp_path / "claude-sessions"
    d.mkdir()
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(d))

    def put(sid, name, pid=None):
        pid = os.getpid() if pid is None else pid
        (d / f"{pid}-{sid[:4]}.json").write_text(json.dumps({"pid": pid, "sessionId": sid, "name": name}))
    return put


def sessions(box, *rows):
    write_sessions(box.parent / "tracker", list(rows))


# --- 1. names ------------------------------------------------------------------------------------------------------


def test_tell_lines_use_the_sendmessage_name(box, names):
    sessions(box, session(LIVE_SID, seen=1))  # the tracker file has no name
    names(LIVE_SID, "socket-customer-boundary-guard")
    [line] = cc.tell_lines(view(), [A1])
    assert line.startswith("Tell: socket-customer-boundary-guard · agents/A1 · owes:")


def test_tell_lines_fall_back_to_the_id_in_brackets(box, names):
    sessions(box, session(LIVE_SID, seen=1))
    [line] = cc.tell_lines(view(), [A1])
    assert line.startswith("Tell: [aaaa1111] · agents/A1")


def test_live_others_use_the_sendmessage_name(box, names):
    sessions(box, session(LIVE_SID, seen=1), session(OTHER, seen=1))
    names(OTHER, "assistants-lander")
    assert set(cc._live_others(view())) == {(LIVE_SID, "[aaaa1111]"), (OTHER, "assistants-lander")}  # CC40: + sid


# --- 2. owed proofs ------------------------------------------------------------------------------------------------


def test_a_deployed_prompt_with_no_live_holder_records_proof_owed(box, names):
    write_prompt(box, "agents/Agents-A3-X.md", {"id": "A3", "status": "deployed", "session_id": GONE,
                                                "deployed": "\"2026-10-28T16:00:00-04:00\"", "proof": "\"probe\""})
    write_prompt(box, "agents/Agents-A4-X.md", {"id": "A4", "status": "deployed", "session_id": LIVE_SID})
    sessions(box, session(LIVE_SID, seen=1))
    write_prompt(box, "agents/Agents-A5-X.md", {"id": "A5", "status": "deployed", "session_id": GONE})
    a3, a4, a5 = (f"docs/Prompts/agents/Agents-{i}-X.md" for i in ("A3", "A4", "A5"))
    marked = cc.mark_proof_owed(view(), [a3, a4], no_commit=True)  # A5: deployed earlier, not by this deploy
    assert marked == [a3, a4]  # CC40: a live holder's prompt owes its proof too
    assert meta_of(box, a3)["proof_owed"] == "2026-10-28T16:00:00-04:00"
    assert meta_of(box, a4)["proof_owed"] and "proof_owed" not in meta_of(box, a5)
    assert cc.mark_proof_owed(view(), [a3], no_commit=True) == []  # once only


def test_cc_lists_proofs_owed_with_their_age(box, names, capsys):
    write_prompt(box, "agents/Agents-A3-X.md", {"id": "A3", "status": "deployed", "session_id": GONE,
                                                "proof_owed": "\"2026-10-28T00:00:00+00:00\"", "proof": "\"probe 320\""})
    sessions(box, session(LIVE_SID, seen=1))
    assert run("work") == 0  # CC39: proofs owed are session work
    out = capsys.readouterr().out
    block = out.split("Proofs owed", 1)[1]
    assert "agents/A3" in block and "2 d" in block and "probe 320" in block


def test_done_clears_proof_owed(box, names):
    write_prompt(box, "agents/Agents-A3-X.md", {"id": "A3", "status": "deployed", "session_id": GONE,
                                                "proof_owed": "\"2026-10-28T16:00:00-04:00\"", "proof": "\"probe\""})
    sessions(box, session(LIVE_SID, seen=1))
    assert run("set", "agents/A3", "done", "--no-deploy", "fixture", "--no-commit") == 0
    assert "proof_owed" not in meta_of(box, "docs/Prompts/agents/Agents-A3-X.md")


# --- 3. liveness ---------------------------------------------------------------------------------------------------


def test_a_session_whose_process_lives_is_live_past_the_cutoff(names):
    now = datetime.fromisoformat(NOW).timestamp()
    old = session(LIVE_SID, state="waiting_on_owner", seen=300)
    assert LIVE_SID not in pc.live_session_ids([old], now)
    names(LIVE_SID, "l16-websites")
    assert LIVE_SID in pc.live_session_ids([old], now)
    assert pc.session_display_state(old, now) == "WAITING ON YOU"


def test_a_dead_process_or_ended_session_stays_dead(names):
    now = datetime.fromisoformat(NOW).timestamp()
    names(LIVE_SID, "gone", pid=DEAD_PID)
    names(OTHER, "ended")
    rows = [session(LIVE_SID, seen=300), session(OTHER, state="ended", seen=1)]
    assert pc.live_session_ids(rows, now) == set()


# --- 4. holder -----------------------------------------------------------------------------------------------------


def coordinator(tmp_path, name):
    f = tmp_path / "config.json"
    c = json.loads(f.read_text())
    c["prompts"]["deploy_coordinator"] = name
    f.write_text(json.dumps(c))


def test_request_names_the_deploy_coordinator_when_set(box, names, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    sessions(box, session(LIVE_SID, seen=1, cc_at="2026-10-30T15:59:00"), session(OTHER, seen=1),
             session(GONE, seen=1, cc_at="2026-10-30T15:58:00"))
    names(LIVE_SID, "me")
    names(OTHER, "Command Center")
    names(GONE, "newer cc user")
    coordinator(tmp_path, "Command Center")
    assert cc.cc_holder(view(), LIVE_SID) == {"session": OTHER, "name": "Command Center"}


def test_a_coordinator_not_live_falls_back_to_the_newest_cc(box, names, tmp_path):
    sessions(box, session(OTHER, seen=1, cc_at="2026-10-30T15:58:00"))
    names(OTHER, "older cc")
    coordinator(tmp_path, "Command Center")
    assert cc.cc_holder(view(), None) == {"session": OTHER, "name": "older cc"}


def test_the_requester_is_found_by_its_process_too(box, names, monkeypatch):
    sessions(box, session(OTHER, seen=1, cc_at="2026-10-30T15:59:00"))
    names(OTHER, "the requester", pid=os.getppid())  # this process descends from it; no env var says so
    assert OTHER in pr.own_session_ids()
    assert cc.cc_holder(view(), None) is None


# --- 5. stage times ------------------------------------------------------------------------------------------------


def test_set_stamps_each_stage(box, names, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)  # CC41: its live holder sets it
    assert run("set", "agents/A1", "deployed", "--no-commit") == 0
    st1 = meta_of(box, A1)["stages"]
    assert set(st1) == {"deployed"}
    assert run("set", "agents/A1", "done", "--no-deploy", "fixture", "--proof", "p", "--no-commit") == 0
    m = meta_of(box, A1)
    assert set(m["stages"]) == {"deployed", "done"} and m["stages"]["deployed"] == st1["deployed"]
    assert m["stages"]["done"] == m["updated"]


# --- 7. window length ----------------------------------------------------------------------------------------------


def record(d: Path, rid, steps):
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{rid}.json").write_text(json.dumps({"id": rid, "steps": [
        {"unit": u, "start": 1000, "end": 1000 + s} for u, s in steps]}))


def test_window_fits_the_plan(box, tmp_path):
    deploys = tmp_path / "tracker" / "deploys"
    record(deploys, "20261101T000000", [("web", 600), ("app-celery", 30)])
    record(deploys, "20261102T000000", [("web", 900)])
    plan = {"steps": [{"unit": "web"}, {"unit": "app-celery"}, {"unit": "app-voice"}]}
    # web 900 s (longest recent) + celery 30 s + voice 180 s (no record) = 18.5 min, + 10 → 29
    assert cc.window_minutes(plan) == 29
    assert cc.window_minutes({"steps": [{"unit": "app-celery"}]}) == 15


def test_dry_run_prints_the_window_length(box, names, capsys):
    sessions(box, session(LIVE_SID, seen=1))
    names(LIVE_SID, "a04b-lander")
    run("deploy-run", "--owner-ok", "dry", "--dry-run")
    out = capsys.readouterr().out
    assert "restart window would be 16 min" in out  # 2 steps, no records: 2 × 180 s = 6 min, + 10
    assert "would tell: a04b-lander" in out
