# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC116: the laptop's conductor tick (``laptop_conduct.tick``). On a box whose marker says laptop, ``conduct`` runs
five steps in order: sync (``laptop_sync.py``, ``memory_sync.py``), the desk's presses (``outbox-take``) applied
locally, decide/apply with new starts only from the server (``conduct-pick``), CC97's free on the laptop's floor, and
one snapshot. Plus the server side it needs: a claim through the gateway takes a laptop-held prompt, and
``conduct-pick --dry-run`` holds nothing.

Pure: CC60's box (a fake ``claude`` under /dev/shm), a temp tracker, a stub ``ssh`` (``CC_SSH_BIN``) that answers
each gateway verb from a canned file and logs every call, stub sync scripts that log into the same file."""
import json
import os
import sys
from datetime import datetime

import pytest

import cc_doctor
import cc_remote
import command_center as cc
import desk_bridge
import laptop_conduct as lc
import prompt_asks as pa
import prompt_conduct as pcd
import prompt_ready as pr
import slots
from test_command_center_cc9 import NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_conduct import T, agent, argv_lines, cbox, conductor_state, entry, set_agents  # noqa: F401
from test_prompt_join import session, write_sessions

SID = "dddd4444-0000-4000-8000-000000000004"
REF = "ops/CC99"
NO_PID = 2 ** 22 + 5

SSH_STUB = r'''
import json, os, sys
d = os.environ["CC_STUB_DIR"]
cmd = sys.argv[-1]
data = sys.stdin.buffer.read()
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"cmd": cmd, "bytes": len(data)}) + "\n")
if os.path.exists(os.path.join(d, "down")):
    sys.stderr.write("ssh: connect to host ng-server port 22: Connection timed out\n")
    sys.exit(255)
if cmd == "snapshot":
    open(os.path.join(d, "snapshot.json"), "wb").write(data)
resp = os.path.join(d, cmd.split()[0] + ".json")
if os.path.exists(resp):
    r = json.load(open(resp))
    sys.stdout.write(r.get("out", ""))
    sys.stderr.write(r.get("err", ""))
    sys.exit(r.get("rc", 0))
'''

SYNC_STUB = r'''
import json, os, sys
d = os.environ["CC_STUB_DIR"]
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"cmd": "sync NAME"}) + "\n")
p = os.path.join(d, "NAME.rc")
sys.exit(int(open(p).read()) if os.path.exists(p) else 0)
'''


def reply(d, verb, out="", rc=0, err=""):
    (d / f"{verb}.json").write_text(json.dumps({"out": out, "rc": rc, "err": err}))


def calls(d):
    f = d / "calls.jsonl"
    return [json.loads(x)["cmd"] for x in f.read_text().splitlines()] if f.exists() else []


def shipped(d):
    return json.loads((d / "snapshot.json").read_bytes())


def picks(*refs):
    return json.dumps({"picks": [{"ref": r, "path": f"/srv/Prompts/{r}.md", "title": r} for r in refs]})


@pytest.fixture
def lap(cbox, tmp_path, monkeypatch):
    """The CC60 box on a laptop: marker, stub ssh and sync scripts, 4 GB free, no memory guard; the server's outbox is
    empty and it picks nothing unless a test says so. Returns the stub's folder."""
    marker = tmp_path / "neurogen-host"
    marker.write_text("laptop\n")
    monkeypatch.setenv("NEUROGEN_HOST_FILE", str(marker))
    d = tmp_path / "stub"
    d.mkdir()
    (tmp_path / "ssh_stub.py").write_text(SSH_STUB)
    monkeypatch.setenv("CC_SSH_BIN", f"{sys.executable} {tmp_path / 'ssh_stub.py'}")
    monkeypatch.setenv("CC_STUB_DIR", str(d))
    syncs = []
    for name in ("laptop_sync", "memory_sync"):
        p = tmp_path / f"{name}.py"
        p.write_text(SYNC_STUB.replace("NAME", name))
        syncs.append(p)
    monkeypatch.setattr(lc, "SYNC_SCRIPTS", tuple(syncs))
    monkeypatch.setattr(cc, "tick_gauges", lambda view: (4.0, None))  # no usage cache on the laptop: the server's pace
    monkeypatch.setattr(slots, "guard_reason", lambda: None)
    monkeypatch.setattr(pr, "DEPLOY_RUN_LOCK", str(tmp_path / "deploy-run.lock"))
    reply(d, "outbox-take", json.dumps({"items": []}))
    reply(d, "conduct-pick", picks())
    return d


def waiting_session(cbox, tmp_path, kind="background"):
    """ops/CC99 running in the conductor's session SID, at its plan dialog, with an open plan ask."""
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "running", "session_id": SID})
    write_sessions(tmp_path / "tracker", [session(SID, seen=1)])
    set_agents(tmp_path, [{**agent("cc-ops-CC99", SID, "waiting", waitingFor="plan approval", kind=kind),
                           "pid": NO_PID}])
    pcd.save_state({"sessions": {REF: entry(REF, SID, state="waiting_owner", at=T - 600)}})
    plan = tmp_path / "plans" / f"cc99-plan-{SID}.md"
    plan.write_text("# The laptop plan\nstep 1\n")
    return pa.add(REF, SID, "plan", text="plan ready", file=str(plan), now=T - 300)


# --- the five steps -------------------------------------------------------------------------------------------------

def test_a_tick_runs_the_five_steps_in_order_and_ships_one_snapshot(lap, cbox, tmp_path, capsys):
    reply(lap, "conduct-pick", picks(REF))
    assert run("conduct") == 0
    got = calls(lap)
    assert got == ["sync laptop_sync", "sync memory_sync", "outbox-take", "conduct-pick --slots 1", "snapshot"]
    (launch,) = argv_lines(tmp_path)
    assert launch.endswith(f"run {cbox / 'docs/Prompts/ops/Ops-CC99-X.md'}")  # the laptop's own copy of the prompt
    assert conductor_state(tmp_path)["sessions"][REF]["state"] == "working"
    out = capsys.readouterr().out
    at = [out.index(w) for w in ("sync:", "outbox:", "starts:", "freed:", "snapshot:")]
    assert at == sorted(at)
    snap = shipped(lap)
    assert set(snap) >= {"sent_at", "sessions", "working", "asks", "conductor", "usage", "results"}
    assert lc.load_status()["last_good_snapshot"]


def test_no_local_pick_only_the_servers(lap, cbox, tmp_path, capsys):
    """ops/CC99 is pending in the laptop's copy, but the server picked nothing: nothing starts."""
    assert run("conduct") == 0
    assert argv_lines(tmp_path) == []
    assert conductor_state(tmp_path)["sessions"] == {}


def test_builder_host_server_starts_nothing(lap, tmp_path, capsys):
    reply(lap, "conduct-pick", rc=4, err="conduct-pick: refused, the builder host is server\n")
    assert run("conduct") == 0
    assert "builder_host is server: no picks" in capsys.readouterr().out
    assert argv_lines(tmp_path) == []
    assert calls(lap)[-1] == "snapshot"


def test_a_pick_that_fails_to_launch_gives_its_hold_back(lap, fakebin, tmp_path, capsys):
    (fakebin / "claude").write_text((fakebin / "claude").read_text().replace(
        '*) echo "started in the background" ;;', '*) echo "Workspace not trusted" >&2; exit 1 ;;'))
    reply(lap, "conduct-pick", picks(REF))
    assert run("conduct") == 1
    assert f"cc claim {REF} --release" in calls(lap)
    assert conductor_state(tmp_path)["sessions"] == {}
    assert lc.load_status()["release"] == []


def test_a_pick_a_dead_tick_never_launched_is_released_when_the_server_answers(lap, tmp_path, capsys):
    lc.save_status({"launching": [REF]})  # picked, then the tick died before the launch was saved
    (lap / "down").write_text("")
    (lap / "laptop_sync.rc").write_text("3")
    assert run("conduct") == 0
    assert lc.load_status()["release"] == [REF]  # kept while the server cannot be asked
    (lap / "down").unlink()
    (lap / "laptop_sync.rc").unlink()
    assert run("conduct") == 0
    assert f"cc claim {REF} --release" in calls(lap) and lc.load_status()["release"] == []


def test_a_pick_the_laptop_already_has_is_not_started_again(lap, cbox, tmp_path, capsys):
    pcd.save_state({"sessions": {REF: entry(REF, SID, state="parked", at=T - 600)}})
    reply(lap, "conduct-pick", picks(REF))
    assert run("conduct") == 0
    assert argv_lines(tmp_path) == []
    assert conductor_state(tmp_path)["sessions"][REF]["state"] == "parked"
    assert f"cc claim {REF} --release" in calls(lap)
    assert "already here" in capsys.readouterr().out


def test_an_ssh_call_that_hangs_counts_as_unreachable(tmp_path, monkeypatch):
    import cc_proxy

    (tmp_path / "hang.py").write_text("import time\ntime.sleep(30)\n")
    monkeypatch.setenv("CC_SSH_BIN", f"{sys.executable} {tmp_path / 'hang.py'}")
    with pytest.raises(cc_proxy.Unreachable, match="no answer"):
        cc_proxy.ssh({}, ["outbox-take"], capture=True, timeout=1)


# --- routed presses -------------------------------------------------------------------------------------------------

def test_a_routed_answer_resumes_the_right_session_and_its_result_ships(lap, cbox, tmp_path, capsys):
    ask = waiting_session(cbox, tmp_path)
    reply(lap, "outbox-take", json.dumps({"items": [{"v": 1, "id": "p1", "kind": "answer", "ask_id": ask["id"],
                                                     "answer_kind": "approve", "text": "", "at": NOW}]}))
    assert run("conduct") == 0
    new = argv_lines(tmp_path)
    assert new[0] == f"stop {SID.split('-')[0]}"
    assert new[1].startswith(f"--bg --resume {SID} -n cc-ops-CC99 ")
    assert pa.load()[0]["applied_at"]
    (res,) = shipped(lap)["results"]
    assert (res["id"], res["ok"]) == ("p1", True)
    reply(lap, "outbox-take", json.dumps({"items": []}))
    assert run("conduct") == 0  # the server shows the newest snapshot's results only: sent again, once
    assert [r["id"] for r in shipped(lap)["results"]] == ["p1"]
    assert lc.keep_results(lc.load_status()["results"], T + lc.RESULTS_KEEP_S) == []  # an hour later it is gone


def test_an_unfinished_take_is_resent_and_nothing_runs_twice(lap, cbox, tmp_path, capsys):
    import prompt_inbox as pin

    waiting_session(cbox, tmp_path)
    lc.save_status({"taking": True, "applied": ["id:p1"]})  # the last tick died after p1
    reply(lap, "outbox-take", json.dumps({"items": [
        {"v": 1, "id": "p1", "kind": "stop", "sid": SID, "at": NOW},
        {"v": 1, "id": "p2", "kind": "message", "sid": SID, "text": "hello", "at": NOW}]}))
    assert run("conduct") == 0
    assert calls(lap)[2:4] == ["outbox-take --resend", "outbox-take"]
    assert [x for x in argv_lines(tmp_path) if x.startswith("stop")] == []  # p1 is not run again
    assert len(pin.load(SID)) == 1  # p2 once, though both takes returned it
    assert [r["id"] for r in shipped(lap)["results"]] == ["p2"]
    assert lc.load_status()["taking"] is False


def test_a_press_that_raises_does_not_stop_the_tick(lap, cbox, tmp_path, monkeypatch, capsys):
    waiting_session(cbox, tmp_path)
    monkeypatch.setattr(cc, "desk_message", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    reply(lap, "outbox-take", json.dumps({"items": [{"v": 1, "id": "m1", "kind": "message", "sid": SID,
                                                     "text": "x", "at": NOW}]}))
    assert run("conduct") == 0
    (res,) = shipped(lap)["results"]
    assert res["ok"] is False and "OSError" in res["text"]


def test_a_routed_stop_stops_the_session_and_closes_its_asks(lap, cbox, tmp_path, capsys):
    ask = waiting_session(cbox, tmp_path)
    reply(lap, "outbox-take", json.dumps({"items": [{"v": 1, "id": "s1", "kind": "stop", "sid": SID, "at": NOW}]}))
    assert run("conduct") == 0
    assert argv_lines(tmp_path) == [f"stop {SID.split('-')[0]}"]
    assert conductor_state(tmp_path)["sessions"][REF]["state"] == "parked"
    got = {a["id"]: a for a in pa.load()}[ask["id"]]
    assert got["answer_kind"] == "hold" and got["applied_at"]
    (res,) = shipped(lap)["results"]
    assert res["id"] == "s1" and res["ok"] is True
    assert shipped(lap)["conductor"]["parked"] == [REF]


def test_an_inbox_item_lands_in_the_local_inbox(lap, tmp_path, capsys):
    import prompt_inbox as pin

    reply(lap, "outbox-take", json.dumps({"items": [{"kind": "inbox", "sid": SID, "inbox_kind": "deploy",
                                                     "text": "shipped", "ref": REF}]}))
    assert run("conduct") == 0
    (row,) = pin.load(SID)
    assert (row["kind"], row["text"], row["ref"]) == ("deploy", "shipped", REF)


# --- failures --------------------------------------------------------------------------------------------------------

def test_a_failed_sync_starts_nothing_but_still_reports(lap, tmp_path, capsys):
    (lap / "laptop_sync.rc").write_text("1")
    reply(lap, "conduct-pick", picks(REF))
    assert run("conduct") == 0
    got = calls(lap)
    assert "conduct-pick --slots 1" not in got and got[-1] == "snapshot"
    assert argv_lines(tmp_path) == []
    assert "sync failed" in capsys.readouterr().out


def test_server_unreachable_no_starts_running_sessions_go_on_doctor_shows_last_snapshot(lap, cbox, tmp_path, capsys):
    assert run("conduct") == 0
    good = lc.load_status()["last_good_snapshot"]
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "running", "session_id": SID})
    write_sessions(tmp_path / "tracker", [session(SID, seen=1)])
    set_agents(tmp_path, [{**agent("cc-ops-CC99", SID, "busy"), "pid": NO_PID}])
    pcd.save_state({"sessions": {REF: entry(REF, SID, state="working", at=T - 600)}})
    (lap / "laptop_sync.rc").write_text("3")
    (lap / "down").write_text("")
    n = len(calls(lap))
    assert run("conduct") == 0
    assert calls(lap)[n:] == ["sync laptop_sync", "sync memory_sync"]  # nothing over ssh after it
    assert argv_lines(tmp_path) == []  # the running session was not stopped
    assert conductor_state(tmp_path)["sessions"][REF]["state"] == "working"
    assert "server unreachable" in capsys.readouterr().out
    (chk,) = cc_doctor.check_laptop_conduct(tmp_path / "tracker", datetime.fromisoformat(NOW).timestamp() + 3600)
    assert chk.status == "WARN" and good in chk.text


def test_ssh_down_mid_tick_skips_the_rest(lap, tmp_path, capsys):
    (lap / "down").write_text("")  # the sync stubs still pass: the outbox call is the first to fail
    assert run("conduct") == 0
    assert calls(lap) == ["sync laptop_sync", "sync memory_sync", "outbox-take"]
    assert "server unreachable" in capsys.readouterr().out


# --- the snapshot, dry run, claims ------------------------------------------------------------------------------------

def test_the_snapshot_round_trips_through_the_servers_store(lap, cbox, tmp_path, monkeypatch, capsys):
    waiting_session(cbox, tmp_path)
    assert run("conduct") == 0
    raw = (lap / "snapshot.json").read_bytes()
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "server-tracker"))  # the server's own tracker
    got = desk_bridge.store(raw, T)
    assert SID in {s["sid_full"] for s in got["sessions"]}
    (a,) = got["asks"]
    assert a["prompt"] == REF and a["plan_text"].startswith("# The laptop plan")
    rows = desk_bridge.session_rows(got)
    assert rows and all(r["host"] == "laptop" for r in rows)
    assert desk_bridge.cards(got, set())[0]["ref"] == REF
    assert len(raw) <= cc_remote.SNAPSHOT_MAX


def test_dry_run_prints_each_step_and_writes_nothing_over_ssh(lap, tmp_path, capsys):
    reply(lap, "conduct-pick", rc=4, err="conduct-pick: refused, the builder host is server\n")
    assert run("conduct", "--dry-run") == 0
    assert calls(lap) == ["conduct-pick --slots 1 --dry-run"]  # read-only on the server
    out = capsys.readouterr().out
    for w in ("sync:", "outbox:", "starts:", "freed:", "snapshot:", "builder_host is server: no picks"):
        assert w in out
    assert argv_lines(tmp_path) == [] and not (lap / "snapshot.json").exists()


def test_a_reclaim_goes_through_the_gateway(lap, cbox, tmp_path):
    before = (cbox / "docs/Prompts/ops/Ops-CC99-X.md").read_text()
    assert lc.forward_claim(cc.load_config(), REF, SID) == 0
    assert calls(lap) == ["heartbeat", f"cc --session {SID} claim {REF}"]
    assert (cbox / "docs/Prompts/ops/Ops-CC99-X.md").read_text() == before  # nothing written locally


def test_queue_switches_are_the_servers(lap, capsys):
    assert run("conduct", "add", REF) == 4
    assert "server only" in capsys.readouterr().err


# --- the server side ---------------------------------------------------------------------------------------------------

def held(cbox):
    write_prompt(cbox, "ops/Ops-CC99-X.md", {"id": "CC99", "status": "pending", "holder": "laptop",
                                             "branch": "laptop/ops-cc99"})


def test_a_gateway_claim_takes_a_laptop_held_prompt(cbox, tmp_path, monkeypatch):
    held(cbox)
    write_sessions(tmp_path / "tracker", [session(SID, seen=1)])
    path = cbox / "docs/Prompts/ops/Ops-CC99-X.md"
    assert run("claim", REF, "--session", SID) == 2  # a server session: still refused
    monkeypatch.setenv("CC_REMOTE_GATEWAY", "1")
    assert run("--host", "laptop", "claim", REF, "--session", SID) == 2  # not in the laptop's heartbeat
    hb = tmp_path / "tracker" / "hosts" / "laptop.json"
    hb.parent.mkdir(parents=True, exist_ok=True)
    hb.write_text(json.dumps({"received_at": NOW, "sessions": [{"sid": SID}]}))
    assert run("--host", "laptop", "claim", REF, "--session", SID) == 0
    text = path.read_text()
    assert "status: running" in text and f"session_id: {SID}" in text and "holder: laptop" not in text
    assert "host: laptop" in text


def test_conduct_pick_dry_run_holds_nothing(cbox, tmp_path, capsys):
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"]["builder_host"] = "laptop"
    (tmp_path / "config.json").write_text(json.dumps(c))
    path = cbox / "docs/Prompts/ops/Ops-CC99-X.md"
    before = path.read_text()
    assert run("conduct-pick", "--slots", "1", "--dry-run") == 0
    assert json.loads(capsys.readouterr().out)["picks"][0]["ref"] == REF
    assert path.read_text() == before


def test_the_gateway_takes_a_dry_run_pick():
    assert cc_remote.classify(["conduct-pick", "--slots", "2", "--dry-run"]) == ("pick", "2", True)
    assert cc_remote.classify(["conduct-pick", "--slots", "2"]) == ("pick", "2", False)
    with pytest.raises(cc_remote.Refused):
        cc_remote.classify(["conduct-pick", "--slots", "2", "--x"])


def test_doctor_passes_a_fresh_snapshot(lap, tmp_path):
    assert run("conduct") == 0
    (chk,) = cc_doctor.check_laptop_conduct(tmp_path / "tracker", datetime.fromisoformat(NOW).timestamp() + 60)
    assert chk.status == "PASS"
    os.environ["NEUROGEN_HOST_FILE"] = str(tmp_path / "no-marker")
    assert cc_doctor.check_laptop_conduct(tmp_path / "tracker", T) == []  # the server prints no line
