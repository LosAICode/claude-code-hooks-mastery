# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC115: the server desk bridge for the laptop. The laptop ships a snapshot through the gateway (``cc_remote.py
snapshot``); the tick merges its sessions, working rows and asks into ``board.json`` with ``host: "laptop"``; a press on
a laptop row (answer, stop, message, start, adopt) and an inbox line for a laptop session go to the desk's
``outbox/laptop/``, which the laptop takes with ``outbox-take``; ``conduct.builder_host = laptop`` stops server starts
and ``conduct-pick`` hands the laptop the next prompts, each claimed once.

Pure: CC60's box (a fake ``claude`` under /dev/shm, ``CC_CLAUDE_BIN`` names it), a temp tracker, desk dir and prompts
repo. Fixed clock for the ticks; the gateway runs as a subprocess, as sshd runs it."""
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import cc_remote
import command_center as cc
import prompt_asks as pa
import prompt_center as pc
import prompt_inbox as pin
import prompt_ready as pr
from test_command_center_cc9 import LIVE_SID, NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_command_center_cc42 import transcript  # noqa: F401
from test_conduct import T, argv_lines, cbox, conductor_state, set_agents  # noqa: F401
from test_prompt_desk import desk_config, press, results

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
REMOTE = SCRIPTS / "cc_remote.py"
LAP = "cc115000-0000-4000-8000-000000000001"  # a laptop session
LAP2 = "cc115000-0000-4000-8000-000000000002"
SRV = "5e7e0000-0000-4000-8000-000000000003"  # not on the laptop
NOW_DT = datetime.fromisoformat(NOW).astimezone()


@pytest.fixture
def desk(cbox, fakebin, tmp_path, monkeypatch):
    """The desk on (cap 0: nothing launches unless a test says so), the gateway's log in tmp, no agents."""
    monkeypatch.setenv("CC_CLAUDE_BIN", str(fakebin / "claude"))
    assert not str(fakebin).startswith("/tmp")
    monkeypatch.setenv("CC_REMOTE_LOG", str(tmp_path / "cc-remote.log"))
    monkeypatch.setattr(pr, "DEPLOY_RUN_LOCK", str(tmp_path / "deploy-run.lock"))
    _, d = desk_config(tmp_path, cap=0)
    set_agents(tmp_path, [])
    return d


def gateway(cmd, stdin=b""):
    e = {**os.environ, "SSH_ORIGINAL_COMMAND": cmd, "SSH_CONNECTION": "10.0.0.9 5000 10.0.0.1 22"}
    return subprocess.run([sys.executable, str(REMOTE)], input=stdin, capture_output=True, env=e, timeout=120)


def snap(**over):
    base = {
        "sent_at": "2026-10-30T15:59:00-04:00",
        "sessions": [{"sid": LAP[:8], "sid_full": LAP, "origin": "hand", "ref": "ops/CC777", "title": "laptop work",
                      "group": "working", "why": "A turn is running.", "stage": "running", "tty": None,
                      "process": True, "mem_mb": 300, "started": "", "last_seen": "", "last_tool": "Edit",
                      "last_text": "editing", "cwd": "/home/me/wt", "branch": "laptop/ops-cc777", "last_commit": "",
                      "secret_extra": "dropped"}],
        "working": [{"origin": "hand", "ref": "ops/CC777", "title": "laptop work", "stage": "running",
                     "state": "working", "tty": None, "since": "", "sid": LAP[:8], "what": ""}],
        "asks": [{"id": "20261030T155000-aaaaaa", "at": "2026-10-30T15:50:00-04:00", "prompt": "ops/CC777",
                  "session_id": LAP, "kind": "plan", "text": "plan ready", "file": "/home/me/.claude/plans/p.md",
                  "cost_credits": None, "answer": None, "answer_kind": None, "answered_at": None,
                  "applied_at": None, "plan_text": "# The laptop plan\nstep 1"}],
        "conductor": {"enabled": True, "parked": ["ops/CC777"], "adoptable": ["ops/CC778"]},
        "usage": {"pct": 12}, "results": []}
    return {**base, **over}


def put_snapshot(tmp_path, doc, age_s=60):
    """A stored snapshot as the gateway writes it, received ``age_s`` before the box's clock."""
    d = tmp_path / "tracker" / "hosts"
    d.mkdir(parents=True, exist_ok=True)
    got = {**doc, "received_at": (NOW_DT - timedelta(seconds=age_s)).isoformat(timespec="seconds")}
    (d / "laptop-snapshot.json").write_text(json.dumps(got))
    return got


def board(d):
    return json.loads((d / "board.json").read_text())


def outbox(d):
    o = d / "outbox" / "laptop"
    return sorted(json.loads(p.read_text()) for p in o.glob("*.json")) if o.is_dir() else []


def tick(d, fid=None, kind=None, **kw):
    if fid:
        press(d, fid, kind, **kw)
    assert run("conduct") in (0, 1)
    return results(d)[-1] if (d / "results.json").exists() else None


def set_conduct(tmp_path, **kw):
    path = tmp_path / "config.json"
    c = json.loads(path.read_text())
    c["prompts"]["conduct"].update(kw)
    path.write_text(json.dumps(c, indent=2))


# --- the gateway: snapshot ------------------------------------------------------------------------------------------


def test_snapshot_is_stored_with_server_time_and_junk_sids_dropped(desk, tmp_path):
    (tmp_path / "tracker" / f"{SRV}.json").write_text("{}")  # a server session's id: never the laptop's
    doc = snap()
    doc["sessions"] += [{"sid_full": "not-a-uuid", "group": "idle"}, {"sid_full": SRV, "group": "idle"}]
    doc["asks"] = doc["asks"] + [{**doc["asks"][0], "id": f"a{i}", "plan_text": "x" * 8500} for i in range(25)]
    r = gateway("snapshot", json.dumps(doc).encode())
    assert r.returncode == 0, r.stderr
    got = json.loads((tmp_path / "tracker" / "hosts" / "laptop-snapshot.json").read_text())
    assert datetime.fromisoformat(got["received_at"]).year >= 2026
    assert [s["sid_full"] for s in got["sessions"]] == [LAP]
    assert len(got["asks"]) == 20 and max(len(a.get("plan_text") or "") for a in got["asks"]) <= 8000
    assert got["conductor"]["parked"] == ["ops/CC777"]


def test_snapshot_counts_as_the_heartbeat(desk, tmp_path):
    with pytest.raises(cc_remote.Refused):
        cc_remote.classify(["cc", "--session", LAP, "view"])
    assert gateway("snapshot", json.dumps(snap()).encode()).returncode == 0
    hb = json.loads((tmp_path / "tracker" / "hosts" / "laptop.json").read_text())
    assert [s["sid"] for s in hb["sessions"]] == [LAP] and hb["received_at"]
    assert cc_remote.classify(["cc", "--session", LAP, "view"])[:2] == ("cc", LAP)


def test_snapshot_over_the_cap_or_not_a_dict_is_refused(desk, tmp_path):
    r = gateway("snapshot", b" " * (256 * 1024 + 1))
    assert r.returncode == 2 and b"refused" in r.stderr
    assert gateway("snapshot", b"[1, 2]").returncode == 2
    assert gateway("snapshot", b"not json").returncode == 2
    c = json.loads((tmp_path / "config.json").read_text())
    c["host"] = {"snapshot_max_bytes": 100}
    (tmp_path / "config.json").write_text(json.dumps(c))
    assert gateway("snapshot", json.dumps(snap()).encode()).returncode == 2
    assert not (tmp_path / "tracker" / "hosts" / "laptop-snapshot.json").exists()


# --- the board ------------------------------------------------------------------------------------------------------


def test_board_merges_laptop_rows_with_the_host_tag(desk, tmp_path):
    server_ask = pa.add("ops/CC99", SRV, "question", text="server q", now=T - 60)
    put_snapshot(tmp_path, snap(asks=snap()["asks"] + [{**snap()["asks"][0], "id": server_ask["id"],
                                                        "text": "a colliding laptop ask"}]))
    tick(desk)
    b = board(desk)
    lap = [r for r in b["sessions"]["rows"] if r.get("host") == "laptop"]
    assert [r["sid_full"] for r in lap] == [LAP] and "secret_extra" not in lap[0]
    assert b["sessions"]["counts"]["total"] == len(b["sessions"]["rows"])
    assert [w["ref"] for w in b["board"]["working"] if w.get("host") == "laptop"] == ["ops/CC777"]
    cards = {c["id"]: c for c in b["board"]["cards"]}
    assert cards["20261030T155000-aaaaaa"]["host"] == "laptop"
    assert "The laptop plan" in cards["20261030T155000-aaaaaa"]["text"]
    assert cards[server_ask["id"]].get("host") is None and cards[server_ask["id"]]["text"] == "server q"
    assert b["board"]["laptop_host"]["offline_since"] is None


def test_offline_since_shows_once_the_snapshot_is_ten_minutes_old(desk, tmp_path):
    got = put_snapshot(tmp_path, snap(), age_s=9 * 60)
    tick(desk)
    assert board(desk)["board"]["laptop_host"] == {"received_at": got["received_at"], "offline_since": None}
    got = put_snapshot(tmp_path, snap(), age_s=11 * 60)
    tick(desk)
    b = board(desk)
    assert b["board"]["laptop_host"]["offline_since"] == got["received_at"]
    assert [r["sid_full"] for r in b["sessions"]["rows"] if r.get("host")] == [LAP]  # rows stay while offline


def test_no_snapshot_board_is_the_board_without_laptop_keys(desk, tmp_path):
    tick(desk)
    before = board(desk)
    assert "laptop_host" not in before["board"] and "builder_host" not in before["board"]["conduct"]
    assert "builder_host" not in before["conductor"]
    put_snapshot(tmp_path, snap())
    tick(desk)
    assert "laptop_host" in board(desk)["board"]
    (tmp_path / "tracker" / "hosts" / "laptop-snapshot.json").unlink()
    set_conduct(tmp_path, builder_host="server")
    tick(desk)
    assert board(desk) == before


# --- routing --------------------------------------------------------------------------------------------------------


@pytest.fixture
def server_calls(monkeypatch):
    calls = []
    for name in ("desk_stop", "desk_message", "unpark", "queue_add", "adopt_queue"):
        monkeypatch.setattr(cc, name, lambda *a, _n=name, **k: calls.append(_n) or (True, "x"))
    return calls


@pytest.mark.parametrize("kind,kw", [
    ("answer", {"ask_id": "20261030T155000-aaaaaa", "answer_kind": "approve", "text": "go"}),
    ("stop", {"sid": LAP}),
    ("message", {"sid": LAP, "text": "hello laptop"}),
    ("start", {"ref": "ops/CC777"}),  # parked on the laptop; the server has no such prompt
    ("adopt", {"ref": "ops/CC778"}),
])
def test_a_press_on_a_laptop_row_is_routed_not_applied(desk, tmp_path, server_calls, kind, kw):
    put_snapshot(tmp_path, snap())
    pa.add("ops/CC99", SRV, "question", text="server q", now=T - 60)
    asks_before = (tmp_path / "tracker" / "asks.jsonl").read_bytes()
    got = tick(desk, "p1", kind, **kw)
    assert got["ok"] is True and got["routed"] == "laptop" and got["text"] == "routed to the laptop"
    (item,) = outbox(desk)
    assert item["kind"] == kind and item["id"] == "p1" and all(item[k] == v for k, v in kw.items())
    assert (desk / "inbox" / "p1.done").exists()
    assert server_calls == [] and argv_lines(tmp_path) == []
    assert (tmp_path / "tracker" / "asks.jsonl").read_bytes() == asks_before


def test_a_press_on_a_server_row_is_applied_as_before(desk, tmp_path, server_calls):
    put_snapshot(tmp_path, snap())
    ask = pa.add("ops/CC99", SRV, "question", text="server q", now=T - 60)
    got = tick(desk, "p1", "answer", ask_id=ask["id"], answer_kind="approve", text="ok")
    assert got["ok"] is True and "routed" not in got
    assert {a["id"]: a for a in pa.load()}[ask["id"]]["answer_kind"] == "approve"
    tick(desk, "p2", "message", sid=SRV, text="hi")
    assert server_calls == ["desk_message"] and outbox(desk) == []
    got = tick(desk, "p3", "start", ref="ops/CC779")  # neither the server's nor the laptop's: still malformed
    assert got["ok"] is False and "names no prompt" in got["text"]


def test_an_inbox_line_for_a_laptop_session_goes_to_the_outbox(desk, tmp_path):
    put_snapshot(tmp_path, snap())
    assert cc.notify(LAP, "deploy", "Tell: web restarted", ref="ops/CC777") is True
    (item,) = outbox(desk)
    assert item == {"kind": "inbox", "sid": LAP, "inbox_kind": "deploy", "text": "Tell: web restarted",
                    "ref": "ops/CC777"}
    assert pin.load(LAP) == []
    assert cc.notify(SRV, "deploy", "Tell: x") is True and len(pin.load(SRV)) == 1 and len(outbox(desk)) == 1


def test_outbox_take_then_resend_then_take_again(desk, tmp_path):
    import desk_bridge as bridge

    bridge.outbox_put(desk, {"kind": "stop", "sid": LAP})
    bridge.outbox_put(desk, {"kind": "inbox", "sid": LAP, "text": "x"})
    first = gateway("outbox-take")
    assert first.returncode == 0, first.stderr
    items = json.loads(first.stdout)["items"]
    assert sorted(i["kind"] for i in items) == ["inbox", "stop"]
    o = desk / "outbox" / "laptop"
    assert not list(o.glob("*.json")) and len(list(o.glob("*.sent"))) == 2
    again = gateway("outbox-take --resend")
    assert again.returncode == 0 and json.loads(again.stdout)["items"] == items
    last = gateway("outbox-take")
    assert json.loads(last.stdout)["items"] == [] and not list(o.glob("*.sent"))
    assert gateway("outbox-take --all").returncode == 2


# --- builder_host ---------------------------------------------------------------------------------------------------


def test_builder_host_needs_the_owners_quote(desk, tmp_path, transcript, capsys):
    path = tmp_path / "config.json"
    assert run("conduct", "builder-host", "laptop") == 2
    assert "--owner" in capsys.readouterr().err
    assert run("conduct", "builder-host", "laptop", "--owner", "restart all") == 2
    assert "builder_host" not in json.loads(path.read_text())["prompts"]["conduct"]
    assert run("conduct", "builder-host", "moon", "--owner", "ship it") == 1
    assert run("conduct", "builder-host", "laptop", "--owner", "ship it") == 0
    assert json.loads(path.read_text())["prompts"]["conduct"]["builder_host"] == "laptop"


def test_with_the_laptop_as_builder_the_server_starts_nothing(desk, tmp_path, capsys):
    set_conduct(tmp_path, cap=4, builder_host="laptop")
    assert run("conduct", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "the laptop is the builder" in out and "builder host: laptop" in out and "start  ops/CC99" not in out
    tick(desk)
    assert argv_lines(tmp_path) == [] and conductor_state(tmp_path)["sessions"] == {}
    b = board(desk)
    assert b["board"]["conduct"]["builder_host"] == "laptop" and b["conductor"]["builder_host"] == "laptop"


def pick(n=1):
    r = subprocess.run([sys.executable, str(SCRIPTS / "command_center.py"), "--now", NOW, "conduct-pick", "--slots",
                        str(n)], capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout, r.stderr


def test_two_concurrent_picks_return_disjoint_refs(desk, tmp_path):
    write_prompt(desk.parent / "proj", "ops/Ops-CC98-X.md", {"id": "CC98", "status": "pending"})
    set_conduct(tmp_path, builder_host="laptop")
    got = [None, None]

    def go(i):
        got[i] = pick(1)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    refs = []
    for rc, out, err in got:
        assert rc == 0, err
        refs += [p["ref"] for p in json.loads(out)["picks"]]
    assert sorted(refs) == ["ops/CC98", "ops/CC99"]
    for ref, rel in (("ops/CC98", "ops/Ops-CC98-X.md"), ("ops/CC99", "ops/Ops-CC99-X.md")):
        m = pc.parse_frontmatter((desk.parent / "proj" / "docs/Prompts" / rel).read_text())[0]
        assert (m["holder"], m["branch"], m["status"]) == ("laptop", f"laptop/{ref.replace('/', '-').lower()}",
                                                           "pending")
    rc, out, _ = pick(4)
    assert rc == 0 and json.loads(out)["picks"] == []  # both held for the laptop now
    raw = tmp_path / "state" / "claude-argv"
    assert not raw.exists() or "agents" not in raw.read_text()  # it never lists `claude agents`


def test_pick_is_refused_unless_the_laptop_is_the_builder(desk, tmp_path):
    rc, out, err = pick(1)
    assert rc == 4 and out == "" and len(err.strip().splitlines()) == 1
    assert gateway("conduct-pick --slots 1").returncode == 4
    for bad in ("conduct-pick --slots 9", "conduct-pick --slots x", "conduct-pick", "conduct-pick --slots 1 --x"):
        assert gateway(bad).returncode == 2, bad


# --- review fixes: the server's memory guard, the board's size, the laptop's press results -------------------------


def pick_here(capsys, n=1):
    rc = run("conduct-pick", "--slots", str(n))
    return rc, [x["ref"] for x in json.loads(capsys.readouterr().out.strip().splitlines()[-1])["picks"]]


def test_pick_ignores_the_servers_memory_guard_but_not_the_weeks_pace(desk, tmp_path, monkeypatch, capsys):
    import slots

    set_conduct(tmp_path, builder_host="laptop")
    monkeypatch.setattr(slots, "guard_reason", lambda: "MemAvailable 0.50 GB < 1.50 GB")  # the server's, not the laptop's
    assert pick_here(capsys) == (0, ["ops/CC99"])
    pc.set_laptop_hold(json.loads((tmp_path / "config.json").read_text())["prompts"],
                       "docs/Prompts/ops/Ops-CC99-X.md", None)
    (tmp_path / "usage.json").write_text(json.dumps({"fetched": NOW, "week_cost": 21.4 * 95}))  # 95% of the week
    assert pick_here(capsys) == (0, [])


def test_a_maximum_snapshot_adds_at_most_the_laptop_share_and_keeps_server_rows(desk, tmp_path):
    import desk_bridge as bridge

    pa.add("ops/CC99", SRV, "question", text="server q", now=T - 60)
    tick(desk)
    before = board(desk)
    long = "é—x" * 700  # non-ASCII: board.json escapes it, six bytes a character
    one = snap()
    put_snapshot(tmp_path, {
        **one,
        "sessions": [{**one["sessions"][0], "sid_full": f"cc115000-0000-4000-8000-{i:012d}", "last_seen": f"t{i:03d}",
                      **{k: long for k in ("title", "why", "last_text", "last_tool", "cwd", "branch", "last_commit")}}
                     for i in range(200)],
        "working": [{**one["working"][0], "since": f"t{i:03d}", "title": long, "what": long, "task": long}
                    for i in range(200)],
        "asks": [{**one["asks"][0], "id": f"a{i:02d}", "at": f"2026-10-30T15:{i:02d}:00-04:00", "text": long,
                  "plan_text": long * 4} for i in range(20)]})
    tick(desk)
    after = board(desk)
    path = desk / "board.json"
    assert path.stat().st_size < 1024 * 1024
    lap = {"cards": [c for c in after["board"]["cards"] if c.get("host")],
           "working": [w for w in after["board"]["working"] if w.get("host")],
           "sessions": [r for r in after["sessions"]["rows"] if r.get("host")]}
    assert lap["cards"] and lap["working"] and lap["sessions"]
    assert sum(bridge._size(v) for v in lap.values()) <= bridge.LAPTOP_MAX
    assert len(lap["sessions"]) <= bridge.SESSIONS_MAX and len(lap["working"]) <= bridge.WORKING_MAX
    assert lap["cards"][-1]["id"] == "a19" and lap["sessions"][-1]["last_seen"] == "t199"  # the oldest go first
    assert [c for c in after["board"]["cards"] if not c.get("host")] == before["board"]["cards"]
    assert [r for r in after["sessions"]["rows"] if not r.get("host")] == before["sessions"]["rows"]
    assert [w for w in after["board"]["working"] if not w.get("host")] == before["board"]["working"]


def test_the_laptops_result_replaces_routed_on_the_board_only(desk, tmp_path):
    put_snapshot(tmp_path, snap())
    ask = pa.add("ops/CC99", SRV, "question", text="server q", now=T - 60)
    tick(desk, "p1", "message", sid=LAP, text="hi")
    tick(desk, "p2", "answer", ask_id=ask["id"], answer_kind="approve", text="ok")
    kept = results(desk)
    put_snapshot(tmp_path, snap(results=[
        {"id": "p1", "kind": "message", "ok": False, "text": "message lap: not on the laptop's board any more",
         "applied_at": "2026-10-30T16:01:00-04:00"},
        {"id": "p2", "kind": "answer", "ok": False, "text": "the laptop never had this press"}]))
    tick(desk)
    rows = {r["id"]: r for r in board(desk)["results"]}
    assert rows["p1"]["routed"] == "laptop" and rows["p1"]["ok"] is False
    assert rows["p1"]["text"] == "message lap: not on the laptop's board any more"
    assert rows["p1"]["applied_at"] == "2026-10-30T16:01:00-04:00"
    assert rows["p2"] == next(r for r in kept if r["id"] == "p2")  # a server press: the laptop's word is ignored
    assert results(desk) == kept  # results.json itself is unchanged
