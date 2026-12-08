# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC111: a laptop session claims, sets, requests and asks through a forced-command SSH gateway on the server
(``scripts/cc_remote.py``). The server stays the one writer; a ``host: laptop`` prompt's session is live while the
newest server-stamped heartbeat (``<tracker>/hosts/laptop.json``) lists it, and it stays held when the heartbeat goes
stale (no automatic takeover). The laptop's ``command_center.py`` and the ``run <path>`` hook forward over ``ssh``.

Pure: tmp repos and trackers only. ``ssh`` is a Python stub (``CC_SSH_BIN``) that runs ``cc_remote.py`` locally with the
server's environment; no real claude (CC_CLAUDE_BIN names a stub that never runs)."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import cc_remote
import command_center as cc
import prompt_center as pc
import session_tracker as st
from test_command_center_cc18 import add
from test_prompt_join import NOW, session, write_sessions
from test_prompt_status_folders import run, tree  # noqa: F401  (tree: fixture)

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
REMOTE = SCRIPTS / "cc_remote.py"
LAP = "cc111000-0000-4000-8000-000000000001"  # a laptop session (uuid shape: the gateway checks it)
SERVER = "live0000-1111"  # the tree fixture's live server session
GONE = "gone0000-2222"


def meta(repo, rel):
    return pc.parse_frontmatter((Path(repo) / rel).read_text())[0]


def heartbeat(tmp, sids, age_s, when=NOW):
    d = tmp / "tracker" / "hosts"
    d.mkdir(parents=True, exist_ok=True)
    got = (when - timedelta(seconds=age_s)).isoformat(timespec="seconds")
    (d / "laptop.json").write_text(json.dumps({"received_at": got, "sessions": [{"sid": s} for s in sids]}))


@pytest.fixture
def srv(tree, tmp_path, monkeypatch):
    """The server: the tree fixture's repo + tracker, one pending prompt, the gateway's log and uploads in tmp."""
    monkeypatch.setenv("CC_CLAUDE_BIN", str(tmp_path / "claude-stub-never-runs"))
    monkeypatch.setenv("CC_REMOTE_LOG", str(tmp_path / "cc-remote.log"))
    monkeypatch.setenv("CC_REMOTE_UPLOADS", str(tmp_path / "uploads"))
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    rel = add(tree, "Zeta", "L1", "pending")
    return {"repo": tree, "rel": rel, "tmp": tmp_path}


def gateway(cmd, stdin=b"", env=None):
    """``cc_remote.py`` as sshd runs it: the laptop's words in SSH_ORIGINAL_COMMAND."""
    e = {**os.environ, "SSH_ORIGINAL_COMMAND": cmd, "SSH_CONNECTION": "10.0.0.9 5000 10.0.0.1 22", **(env or {})}
    return subprocess.run([sys.executable, str(REMOTE)], input=stdin, capture_output=True, env=e, timeout=120)


def log_lines(srv):
    p = srv["tmp"] / "cc-remote.log"
    return p.read_text().splitlines() if p.exists() else []


# --- liveness -----------------------------------------------------------------------------------------------------


def test_heartbeat_liveness_fresh_stale_absent(srv):
    now = NOW.timestamp()
    assert LAP not in pc.live_session_ids([], now)  # absent
    heartbeat(srv["tmp"], [LAP], 60)
    assert LAP in pc.live_session_ids([], now)  # fresh
    heartbeat(srv["tmp"], [LAP], 700)
    assert LAP not in pc.live_session_ids([], now)  # stale (default 600 s)


def test_laptop_live_s_comes_from_config(srv):
    cfg_path = srv["tmp"] / "config.json"
    cfg = json.loads(cfg_path.read_text())
    cfg["host"] = {"laptop_live_s": 1200}
    cfg_path.write_text(json.dumps(cfg))
    heartbeat(srv["tmp"], [LAP], 700)
    assert LAP in pc.live_session_ids([], NOW.timestamp())


def _laptop_running(srv):
    pc.write_meta(Path(srv["repo"]) / srv["rel"], {"status": "running", "session_id": LAP, "host": "laptop"})


def _held(srv):
    """CC121: the laptop-held prompt and its runs, as the view joins them (no server tracker record for LAP)."""
    cfg = json.loads((srv["tmp"] / "config.json").read_text())
    ps = pc.scan(cfg)
    p = next(p for p in ps if p.rel == srv["rel"])
    return p, pc.join(ps, [], cfg, NOW.timestamp()).get(p.rel, [])


def test_laptop_held_prompt_reads_running_while_heartbeat_fresh(srv):
    _laptop_running(srv)
    heartbeat(srv["tmp"], [LAP], 60)  # fresh
    p, runs = _held(srv)
    assert [r["sid"] for r in runs] == [LAP]
    assert runs[0]["live"] is True and runs[0]["worktree"] is None and runs[0]["sid8"] == LAP[:8]
    assert pc.effective_status(p, runs) == "running"
    assert pc.work_status(p, runs) == "running"
    assert pc.status_label(p, runs) == "running"

    heartbeat(srv["tmp"], [LAP], 700)  # stale
    p, runs = _held(srv)
    assert runs == [] and pc.effective_status(p, runs) == "stalled"

    (srv["tmp"] / "tracker" / "hosts" / "laptop.json").unlink()  # absent
    p, runs = _held(srv)
    assert runs == [] and pc.effective_status(p, runs) == "stalled"


def test_prompt_without_host_gets_no_laptop_run(srv):
    pc.write_meta(Path(srv["repo"]) / srv["rel"], {"status": "running", "session_id": LAP})
    heartbeat(srv["tmp"], [LAP], 60)
    p, runs = _held(srv)
    assert runs == [] and pc.effective_status(p, runs) == "stalled"


@pytest.mark.parametrize("age,state", [(60, "(laptop live)"), (700, "(laptop offline since "), (None, "(no laptop heartbeat yet)")])
def test_server_claim_of_a_laptop_held_prompt_is_refused(srv, capsys, age, state):
    _laptop_running(srv)
    if age is not None:
        heartbeat(srv["tmp"], [LAP], age)
    capsys.readouterr()
    assert run("claim", "zeta/L1", "--session", SERVER) == 2
    err = capsys.readouterr().err
    assert f"zeta/L1 is held by laptop session {LAP[:8]} {state}" in err
    assert '--force "<why>"' in err
    m = meta(srv["repo"], srv["rel"])
    assert (m["session_id"], m["host"]) == (LAP, "laptop")


def test_server_set_of_a_laptop_held_prompt_is_refused_when_stale(srv, capsys):
    _laptop_running(srv)
    heartbeat(srv["tmp"], [LAP], 700)
    capsys.readouterr()
    assert run("set", "zeta/L1", "blocked") == 2
    assert f"held by laptop session {LAP[:8]} (laptop offline since " in capsys.readouterr().err
    assert meta(srv["repo"], srv["rel"])["status"] == "running"


def test_hook_run_on_the_server_never_takes_a_stale_laptop_hold(srv):
    _laptop_running(srv)
    heartbeat(srv["tmp"], [LAP], 7200)
    path = str(Path(srv["repo"]) / srv["rel"])
    notice = st.track("UserPromptSubmit", {"session_id": GONE, "cwd": "/elsewhere", "prompt": f"run {path}"})
    s = st.load_session(GONE)
    assert not s.get("prompt_claimed")
    assert f"held by laptop session {LAP[:8]} (laptop offline since " in (s.get("claim_notice") or notice or "")
    assert meta(srv["repo"], srv["rel"])["session_id"] == LAP


def test_forced_server_claim_takes_it_and_clears_host(srv, capsys):
    _laptop_running(srv)
    heartbeat(srv["tmp"], [LAP], 700)
    assert run("claim", "zeta/L1", "--session", SERVER, "--force", "laptop lost") == 0
    m = meta(srv["repo"], srv["rel"])
    assert m["session_id"] == SERVER and "host" not in m
    assert "laptop lost" in m["notes"]


def test_prompt_without_host_behaves_as_before(srv, capsys):
    """A running prompt of a gone server session (no host) is claimable, exactly as before CC111."""
    pc.write_meta(Path(srv["repo"]) / srv["rel"], {"status": "running", "session_id": GONE})
    assert run("claim", "zeta/L1", "--session", SERVER) == 0
    m = meta(srv["repo"], srv["rel"])
    assert m["session_id"] == SERVER and "host" not in m


def test_host_flag_is_the_gateways_only(srv, capsys):
    assert run("--host", "laptop", "view") == 2
    assert "gateway" in capsys.readouterr().err


# --- the gateway ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cmd", [
    "",  # a shell
    "bash -i",
    "cc deploy-run",
    "cc hold zeta/L1 --why x",
    "git-receive-pack '/opt/neurogenserver'",
    "git-upload-pack '/etc'",
    "cc view --board",
    "cc view --boa",  # an abbreviation of a refused flag
    f"cc --session {LAP} claim zeta/L1 --session {SERVER}",
    f"cc --session {LAP} set zeta/L1 on-branch --no-commit",
    "cc --session not-a-uuid run zeta/L1",
    "cc run zeta/L1",  # run without a session
    "cc set zeta/L1 on-branch --tests /etc/passwd",
    "cc set zeta/L1 on-branch --tests=/etc/passwd",
    "cc ask plan --file /etc/hostname",
    "upload tests ''",
    "upload key x.json",
    "heartbeat extra",
    "cc 'unclosed",
    "fetch-input ../../etc/passwd",  # CC112
    "fetch-input nightly",
    "fetch-input schema.sql extra",
])
def test_gateway_refuses_and_logs(srv, cmd):
    r = gateway(cmd)
    assert r.returncode == 2, (r.stdout, r.stderr)
    err = r.stderr.decode().strip()
    assert err.startswith("cc_remote: refused:") and "\n" not in err
    assert any(" REFUSE " in line for line in log_lines(srv))


@pytest.mark.parametrize("cmd,kind", [
    ("git-upload-pack '/opt/neurogenserver'", "git"),
    ("git-upload-pack '/opt/claude-code-hooks-mastery'", "git"),
    ("heartbeat", "heartbeat"),
    ("upload tests results.json", "upload"),
    ("cc view --module zeta --json", "cc"),
    ("cc", "cc"),
    ("cc next --parallel", "cc"),
    ("cc status zeta", "cc"),
    ("cc prompts pending --module zeta", "cc"),
    ("cc inbox --mine", "cc"),
    ("cc asks --open", "cc"),
    (f"cc --session {LAP} run zeta/L1", "cc"),
    (f"cc --session {LAP} set zeta/L1 on-branch --commit abc --notes 'x y'", "cc"),
    (f"cc --session {LAP} request zeta/L1 --verify PASS --proof-cost 0", "cc"),
    (f"cc --session {LAP} ask question --text 'which alias?'", "cc"),
    ("cc set zeta/L1 on-branch --tests 'none: docs'", "cc"),
    ("fetch-input schema.sql", "input"),  # CC112
    ("fetch-input --stat cdn-mirror", "input"),
])
def test_gateway_allows(srv, cmd, kind):
    import shlex

    heartbeat(srv["tmp"], [LAP], 0)
    assert cc_remote.classify(shlex.split(cmd))[0] == kind


def test_uploaded_path_is_allowed_in_set(srv):
    heartbeat(srv["tmp"], [LAP], 0)
    up = Path(os.environ["CC_REMOTE_UPLOADS"]) / "2026-12-05"
    up.mkdir(parents=True)
    (up / "abcd1234-results.json").write_text("{}")
    got = cc_remote.classify(["cc", "--session", LAP, "set", "zeta/L1", "on-branch", "--tests",
                              str(up / "abcd1234-results.json")])
    assert got[0] == "cc"


def test_gateway_forwarded_run_claims_with_host_laptop_and_is_live(srv):
    hb = json.dumps({"sessions": [{"sid": LAP, "prompt": "", "cwd": "/opt/x", "branch": "laptop/a",
                                   "last_tool": "Bash: x", "last_seen": "2026-12-05T12:00:00-05:00"}]})
    r = gateway("heartbeat", hb.encode())
    assert r.returncode == 0, r.stderr
    got = json.loads((srv["tmp"] / "tracker" / "hosts" / "laptop.json").read_text())
    assert got["received_at"] and [s["sid"] for s in got["sessions"]] == [LAP]
    assert got["sessions"][0]["branch"] == "laptop/a"
    r = gateway(f"cc --session {LAP} run zeta/L1")
    assert r.returncode == 0, (r.stdout, r.stderr)
    m = meta(srv["repo"], srv["rel"])
    assert (m["status"], m["session_id"], m["host"]) == ("running", LAP, "laptop")
    import time

    assert LAP in cc.View(st.load_config(), time.time()).live
    assert any(" ALLOW " in line and "run zeta/L1" in line for line in log_lines(srv))


SERVER_UUID = "5e7e7000-0000-4000-8000-000000000002"


def test_a_server_sessions_id_never_passes_the_gateway(srv):
    """A laptop that names a live server session's id cannot act as it: the heartbeat drops a sid with a server
    tracker file, and a forwarded --session must be in the newest heartbeat."""
    write_sessions(srv["tmp"] / "tracker", [session(SERVER_UUID)])
    r = gateway("heartbeat", json.dumps({"sessions": [{"sid": SERVER_UUID}, {"sid": LAP}]}).encode())
    assert r.returncode == 0
    got = json.loads((srv["tmp"] / "tracker" / "hosts" / "laptop.json").read_text())
    assert [s["sid"] for s in got["sessions"]] == [LAP]
    r = gateway(f"cc --session {SERVER_UUID} set zeta/L1 blocked")
    assert r.returncode == 2 and b"not a session of the newest laptop heartbeat" in r.stderr
    assert meta(srv["repo"], srv["rel"])["status"] == "pending"


def test_heartbeat_drops_bad_sids_and_refuses_junk(srv):
    r = gateway("heartbeat", json.dumps({"sessions": [{"sid": "x; reboot"}, {"sid": LAP}]}).encode())
    assert r.returncode == 0
    got = json.loads((srv["tmp"] / "tracker" / "hosts" / "laptop.json").read_text())
    assert [s["sid"] for s in got["sessions"]] == [LAP]
    assert gateway("heartbeat", b"not json").returncode == 2
    assert gateway("heartbeat", b"{" + b" " * (70 * 1024) + b"}").returncode == 2


def test_upload_cap_and_name(srv):
    r = gateway("upload tests ../../etc/results.json", b'{"ok": 1}')
    assert r.returncode == 0, r.stderr
    path = Path(r.stdout.decode().strip())
    root = Path(os.environ["CC_REMOTE_UPLOADS"])
    assert path.resolve().is_relative_to(root.resolve()) and path.name.endswith("-results.json")
    assert path.read_bytes() == b'{"ok": 1}'
    cfg_path = srv["tmp"] / "config.json"
    cfg = json.loads(cfg_path.read_text())
    cfg["host"] = {"upload_max_bytes": 10}
    cfg_path.write_text(json.dumps(cfg))
    r = gateway("upload tests big.json", b"x" * 11)
    assert r.returncode == 2 and b"over 10 bytes" in r.stderr
    assert not [p for p in root.rglob("*big.json")]


def test_print_authorized_key(tmp_path):
    pub = tmp_path / "k.pub"
    pub.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample laptop\n")
    r = subprocess.run([sys.executable, str(REMOTE), "--print-authorized-key", str(pub)], capture_output=True, text=True)
    assert r.returncode == 0
    line = r.stdout.strip()
    assert line.startswith('command="') and str(REMOTE) in line
    assert ",no-pty,no-port-forwarding,no-agent-forwarding,no-X11-forwarding ssh-ed25519 AAAAC3" in line
    bad = tmp_path / "bad.pub"
    bad.write_text("command=\"sh\" ssh-ed25519 AAAA\n")
    assert subprocess.run([sys.executable, str(REMOTE), "--print-authorized-key", str(bad)]).returncode == 2


# --- the laptop proxy -----------------------------------------------------------------------------------------------


STUB = '''import json, os, subprocess, sys
with open(os.environ["CC_STUB_ARGV"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("CC_STUB_DOWN"):
    sys.stderr.write("ssh: connect to host srv port 22: Connection refused\\n")
    sys.exit(255)
env = {**os.environ, **json.loads(os.environ["CC_STUB_SERVER_ENV"]), "SSH_ORIGINAL_COMMAND": sys.argv[-1]}
sys.exit(subprocess.run([sys.executable, os.environ["CC_STUB_REMOTE"]], env=env).returncode)
'''


@pytest.fixture
def laptop(srv, monkeypatch):
    """The laptop: its own marker and tracker (one live session, LAP), ssh = the stub that runs the gateway with the
    server's environment. Both use the same repo and config file (as both machines use /opt/... paths)."""
    tmp = srv["tmp"]
    (tmp / "laptop-host").write_text("laptop\n")
    stub = tmp / "ssh_stub.py"
    stub.write_text(STUB)
    server_env = {"NEUROGEN_HOST_FILE": str(tmp / "no-host-file"), "SESSION_TRACKER_DIR": str(tmp / "tracker"),
                  "SESSION_TRACKER_CONFIG": str(tmp / "config.json")}
    lap_tracker = tmp / "lap-tracker"
    seen = datetime.now().astimezone().isoformat(timespec="seconds")  # the laptop's hooks: real time
    write_sessions(lap_tracker, [session(LAP, branch="laptop/a", last_tool="Bash: x", last_seen=seen)])
    cfg_path = tmp / "config.json"
    cfg = json.loads(cfg_path.read_text())
    cfg["host"] = {"server_ssh": "srv"}
    cfg_path.write_text(json.dumps(cfg))
    monkeypatch.setenv("NEUROGEN_HOST_FILE", str(tmp / "laptop-host"))
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(lap_tracker))
    monkeypatch.setenv("CC_SSH_BIN", f"{sys.executable} {stub}")
    monkeypatch.setenv("CC_STUB_ARGV", str(tmp / "ssh-argv.jsonl"))
    monkeypatch.setenv("CC_STUB_SERVER_ENV", json.dumps(server_env))
    monkeypatch.setenv("CC_STUB_REMOTE", str(REMOTE))
    monkeypatch.setenv("CLAUDE_SESSION_ID", LAP)
    return {**srv, "argv": tmp / "ssh-argv.jsonl", "lap_tracker": lap_tracker}


def ssh_calls(laptop):
    return [json.loads(x) for x in laptop["argv"].read_text().splitlines()] if laptop["argv"].exists() else []


def test_proxy_run_claims_on_the_server(laptop, capfd):
    import time

    assert cc.main(["run", "zeta/L1"]) == 0
    out = capfd.readouterr().out
    assert f"running ({LAP[:8]})" in out
    m = meta(laptop["repo"], laptop["rel"])
    assert (m["status"], m["session_id"], m["host"]) == ("running", LAP, "laptop")
    calls = ssh_calls(laptop)
    assert all(c[:4] == ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"] and c[4] == "srv" for c in calls)
    assert [c[-1] for c in calls] == ["heartbeat", f"cc --session {LAP} run zeta/L1"]
    hb = json.loads((laptop["tmp"] / "tracker" / "hosts" / "laptop.json").read_text())
    assert hb["sessions"][0]["sid"] == LAP and hb["sessions"][0]["branch"] == "laptop/a"
    assert time.time() - pc._parse_iso(hb["received_at"]) < 60  # stamped by the server


def test_proxy_relays_a_refusal(laptop, capfd):
    seen = datetime.now().astimezone().isoformat(timespec="seconds")
    write_sessions(laptop["tmp"] / "tracker", [session(SERVER, last_seen=seen)])  # live on the server, real time
    pc.write_meta(Path(laptop["repo"]) / laptop["rel"], {"status": "running", "session_id": SERVER})
    assert cc.main(["run", "zeta/L1"]) == 2
    assert f"zeta/L1 is held by live session {SERVER[:8]}" in capfd.readouterr().err  # the server's words, relayed
    assert meta(laptop["repo"], laptop["rel"])["session_id"] == SERVER


def test_proxy_unreachable_claims_nothing(laptop, capfd, monkeypatch):
    monkeypatch.setenv("CC_STUB_DOWN", "1")
    assert cc.main(["run", "zeta/L1"]) == 3
    assert "server unreachable: claim not made" in capfd.readouterr().err
    assert meta(laptop["repo"], laptop["rel"])["status"] == "pending"


def test_proxy_uploads_test_files_first(laptop, capfd):
    pc.write_meta(Path(laptop["repo"]) / laptop["rel"], {"status": "running", "session_id": LAP, "host": "laptop"})
    res = laptop["tmp"] / "local-results.txt"
    res.write_text("SUMMARY PASS=3 | files=1 | OK\n")
    rc = cc.main(["set", "zeta/L1", "on-branch", "--commit", "abc1234", "--tests", str(res)])
    err = capfd.readouterr().err
    calls = [c[-1] for c in ssh_calls(laptop)]
    assert calls[1].startswith("upload tests local-results.txt")
    sent = calls[-1]
    assert str(res) not in sent and os.environ["CC_REMOTE_UPLOADS"] in sent
    assert rc == 0, err
    m = meta(laptop["repo"], laptop["rel"])
    assert m["status"] == "on-branch" and os.environ["CC_REMOTE_UPLOADS"] in m["tests"]


def test_hook_run_on_the_laptop_claims_through_the_server(laptop):
    path = str(Path(laptop["repo"]) / laptop["rel"])
    st.track("UserPromptSubmit", {"session_id": LAP, "cwd": "/elsewhere", "prompt": f"run {path}"})
    s = st.load_session(LAP)
    assert s.get("prompt_claimed") and s["prompt_file"] == laptop["rel"]
    m = meta(laptop["repo"], laptop["rel"])
    assert (m["session_id"], m["host"]) == (LAP, "laptop")


def test_hook_run_on_the_laptop_unreachable(laptop, monkeypatch):
    monkeypatch.setenv("CC_STUB_DOWN", "1")
    path = str(Path(laptop["repo"]) / laptop["rel"])
    notice = st.track("UserPromptSubmit", {"session_id": LAP, "cwd": "/elsewhere", "prompt": f"run {path}"})
    s = st.load_session(LAP)
    assert not s.get("prompt_claimed")
    assert "server unreachable: claim not made" in (s.get("claim_notice") or notice or "")
    assert meta(laptop["repo"], laptop["rel"])["status"] == "pending"


def test_a_read_from_a_laptop_session_sends_its_heartbeat_first(laptop, capfd):
    """The gateway takes a --session only from the newest heartbeat, so a session's first call (a read) sends one."""
    assert cc.main(["inbox", "--mine"]) == 0
    assert [c[-1] for c in ssh_calls(laptop)] == ["heartbeat", f"cc --session {LAP} inbox --mine"]


def test_a_bad_host_marker_is_one_line_not_a_traceback(srv, capsys, monkeypatch):
    bad = srv["tmp"] / "bad-host"
    bad.write_text("desktop\n")
    monkeypatch.setenv("NEUROGEN_HOST_FILE", str(bad))
    assert run("view") == 2
    assert "host role must be 'server' or 'laptop'" in capsys.readouterr().err
