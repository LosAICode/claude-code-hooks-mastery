"""CC112: the laptop follows the server's live ``main`` in both repos and copies the five sandbox inputs
(``scripts/laptop_sync.py``), through the CC111 gateway (``git-upload-pack`` and the new read-only ``fetch-input``).

Pure: temp "server" repos and inputs, temp laptop clones, tracker and config. ``ssh`` is a Python stub
(``CC_SSH_BIN``) that runs the real ``cc_remote.py`` with the server's environment and passes stdin/stdout through, so
``git fetch`` speaks the real pack protocol to the real gateway. No real claude (CC_CLAUDE_BIN names a stub)."""
import base64
import fcntl
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
SYNC = SCRIPTS / "laptop_sync.py"
REMOTE = SCRIPTS / "cc_remote.py"
AXE = b"/* fake axe-core 4.12.0 */\n"
OLD = 1_700_000_000  # the server inputs' mtime

STUB = '''import json, os, subprocess, sys
with open(os.environ["CC_STUB_ARGV"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("CC_STUB_DOWN"):
    sys.stderr.write("ssh: connect to host srv port 22: Connection refused\\n")
    sys.exit(255)
env = {**os.environ, **json.loads(os.environ["CC_STUB_SERVER_ENV"]), "SSH_ORIGINAL_COMMAND": sys.argv[-1]}
sys.exit(subprocess.run([sys.executable, os.environ["CC_STUB_REMOTE"]], env=env).returncode)
'''


def b64sha(data):
    return base64.b64encode(hashlib.sha512(data).digest()).decode()


def git(d, *args):
    return subprocess.run(["git", "-C", str(d), *args], capture_output=True, text=True, check=True).stdout.strip()


def commit(d, name="f.txt"):
    p = Path(d) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{name} {os.urandom(4).hex()}\n")
    git(d, "add", name)
    git(d, "commit", "-qm", f"edit {name}")
    return git(d, "rev-parse", "HEAD")


def put(root, rel, data, mtime=OLD):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    os.utime(p, (mtime, mtime))
    return p


@pytest.fixture
def box(tmp_path, monkeypatch):
    """Server repos + inputs, laptop clones + tracker + config; ssh = the stub that runs the gateway."""
    monkeypatch.setenv("CC_CLAUDE_BIN", str(tmp_path / "claude-stub-never-runs"))
    (tmp_path / "gitconfig").write_text("")
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@neurogen.invalid", "GIT_COMMITTER_NAME": "t",
                 "GIT_COMMITTER_EMAIL": "t@neurogen.invalid", "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"),
                 "GIT_CONFIG_NOSYSTEM": "1"}.items():
        monkeypatch.setenv(k, v)
    srv = {"ng": tmp_path / "server" / "neurogenserver", "hooks": tmp_path / "server" / "hooks"}
    lap = {"ng": tmp_path / "laptop" / "neurogenserver", "hooks": tmp_path / "laptop" / "hooks"}
    for k, d in srv.items():
        d.mkdir(parents=True)
        git(d, "init", "-q", "-b", "main")
        if k == "ng":
            put(d, "tests/browser/ux_walk.py", f"AXE_CACHE = 'x'\nAXE_SHA512 = '{b64sha(AXE)}'\n".encode())
            git(d, "add", "tests")
        commit(d, "README")
        subprocess.run(["git", "clone", "-q", str(d), str(lap[k])], check=True, capture_output=True)
    inputs = tmp_path / "server-inputs"
    for rel, data in {"schema.sql": b"CREATE TABLE t ();\n", "refdata.sql": b"INSERT INTO t VALUES (1);\n",
                      "cache/axe-4.12.0.min.js": AXE, "tiktoken-cache/9b5ad71b": b"tok tok\n",
                      "cdn-mirror/index.json": b"{}\n", "cdn-mirror/blobs/b1": b"blob one\n",
                      "cdn-mirror/.lock": b""}.items():
        put(inputs, rel, data)
    (tmp_path / "laptop-host").write_text("laptop\n")
    stub = tmp_path / "ssh_stub.py"
    stub.write_text(STUB)
    server_env = {"CC_REMOTE_REPOS": f"{srv['ng']}:{srv['hooks']}", "CC_REMOTE_INPUTS": str(inputs),
                  "CC_REMOTE_LOG": str(tmp_path / "cc-remote.log"), "NEUROGEN_HOST_FILE": str(tmp_path / "no-host"),
                  "SESSION_TRACKER_DIR": str(tmp_path / "srv-tracker"),
                  "SESSION_TRACKER_CONFIG": str(tmp_path / "srv-config.json")}
    lap_inputs = tmp_path / "laptop-inputs"
    cfg = {"host": {"server_ssh": "srv", "sync": {"clones": {str(srv[k]): str(lap[k]) for k in srv},
                                                  "inputs_dir": str(lap_inputs)}}}
    (tmp_path / "lap-config.json").write_text(json.dumps(cfg))
    for k, v in {**server_env, "NEUROGEN_HOST_FILE": str(tmp_path / "laptop-host"),
                 "SESSION_TRACKER_DIR": str(tmp_path / "lap-tracker"),
                 "SESSION_TRACKER_CONFIG": str(tmp_path / "lap-config.json"),
                 "CC_SSH_BIN": f"{sys.executable} {stub}", "CC_STUB_ARGV": str(tmp_path / "ssh-argv.jsonl"),
                 "CC_STUB_SERVER_ENV": json.dumps(server_env), "CC_STUB_REMOTE": str(REMOTE)}.items():
        monkeypatch.setenv(k, v)
    return {"tmp": tmp_path, "srv": srv, "lap": lap, "inputs": inputs, "lap_inputs": lap_inputs,
            "tracker": tmp_path / "lap-tracker"}


def sync():
    r = subprocess.run([sys.executable, str(SYNC)], capture_output=True, text=True, env=dict(os.environ), timeout=120)
    return r.returncode, r.stdout, r.stderr


def state(box):
    return json.loads((box["tracker"] / "sync-state.json").read_text())


def head(d, ref="main"):
    return git(d, "rev-parse", ref)


# --- repos ----------------------------------------------------------------------------------------------------------


def test_fast_forwards_both_clones_after_a_server_commit(box):
    old = {k: head(box["lap"][k]) for k in ("ng", "hooks")}
    new = {k: commit(box["srv"][k], "change.txt") for k in ("ng", "hooks")}
    rc, out, err = sync()
    assert rc == 0, (out, err)
    for k in ("ng", "hooks"):
        assert head(box["lap"][k]) == new[k]
        assert f"sync: {box['lap'][k]}: main {old[k][:7]} → {new[k][:7]} (1 commits)" in out.splitlines()
        assert git(box["lap"][k], "remote", "get-url", "server") == f"srv:{box['srv'][k]}"
    log = (box["tmp"] / "cc-remote.log").read_text()
    assert f"ALLOW \"git-upload-pack '{box['srv']['ng']}'\"" in log and "ALLOW 'fetch-input --stat schema.sql'" in log


def test_an_existing_server_remote_is_never_changed(box):
    git(box["lap"]["hooks"], "remote", "add", "server", f"srv:{box['srv']['hooks']}/")
    new = commit(box["srv"]["hooks"])
    assert sync()[0] == 0
    assert git(box["lap"]["hooks"], "remote", "get-url", "server") == f"srv:{box['srv']['hooks']}/"
    assert head(box["lap"]["hooks"]) == new


def test_second_run_prints_up_to_date(box):
    assert sync()[0] == 0
    rc, out, err = sync()
    assert (rc, out) == (0, "sync: up to date\n"), err


def test_local_commits_are_refused_and_nothing_changes(box):
    mine = commit(box["lap"]["ng"], "laptop.txt")
    commit(box["srv"]["ng"])
    new_hooks = commit(box["srv"]["hooks"])
    rc, out, _ = sync()
    assert rc == 1
    assert f"sync: {box['lap']['ng']}: local main has 1 commits not on the server" in out.splitlines()
    assert head(box["lap"]["ng"]) == mine
    assert head(box["lap"]["hooks"]) == new_hooks  # the other clone still syncs
    item = state(box)["items"][f"repo:{box['lap']['ng']}"]
    assert item["ok"] is False and "local main has 1 commits" in item["detail"]


def test_dirty_checkout_is_refused(box):
    before = head(box["lap"]["ng"])
    (box["lap"]["ng"] / "README").write_text("edited on the laptop\n")
    (box["lap"]["ng"] / "untracked.txt").write_text("not counted\n")
    commit(box["srv"]["ng"])
    rc, out, _ = sync()
    assert rc == 1
    assert f"sync: {box['lap']['ng']}: checkout of main is dirty (1 files): left alone" in out.splitlines()
    assert head(box["lap"]["ng"]) == before
    assert (box["lap"]["ng"] / "README").read_text() == "edited on the laptop\n"


def test_checkout_not_on_main_is_refused(box):
    before = head(box["lap"]["ng"])
    git(box["lap"]["ng"], "checkout", "-q", "-b", "laptop/x")
    commit(box["srv"]["ng"])
    rc, out, _ = sync()
    assert rc == 1
    assert f"sync: {box['lap']['ng']}: checkout is on laptop/x, not main: left alone" in out.splitlines()
    assert head(box["lap"]["ng"]) == before


# --- inputs ---------------------------------------------------------------------------------------------------------


def test_inputs_copied_with_the_servers_mtime_and_dirs_without_dotfiles(box):
    rc, out, err = sync()
    assert rc == 0, (out, err)
    li = box["lap_inputs"]
    for rel in ("schema.sql", "refdata.sql", "cache/axe-4.12.0.min.js", "tiktoken-cache/9b5ad71b",
                "cdn-mirror/index.json", "cdn-mirror/blobs/b1"):
        assert (li / rel).read_bytes() == (box["inputs"] / rel).read_bytes(), rel
    assert int((li / "schema.sql").stat().st_mtime) == OLD
    assert not (li / "cdn-mirror" / ".lock").exists()
    for name in ("schema.sql", "refdata.sql", "axe", "tiktoken-cache", "cdn-mirror"):
        assert any(line.startswith(f"sync: input {name}: copied") for line in out.splitlines()), name


def test_input_untouched_when_same_and_copied_when_newer(box):
    assert sync()[0] == 0
    target = box["lap_inputs"] / "schema.sql"
    ino = target.stat().st_ino
    rc, out, _ = sync()
    assert (rc, out) == (0, "sync: up to date\n")
    assert target.stat().st_ino == ino
    put(box["inputs"], "schema.sql", b"CREATE TABLE t2 ();\n", OLD + 3600)
    rc, out, _ = sync()
    assert rc == 0
    assert out.startswith("sync: input schema.sql: copied (")
    assert target.read_bytes() == b"CREATE TABLE t2 ();\n" and int(target.stat().st_mtime) == OLD + 3600


def test_a_deleted_local_copy_is_fetched_again(box):
    assert sync()[0] == 0
    (box["lap_inputs"] / "refdata.sql").unlink()
    rc, out, _ = sync()
    assert rc == 0 and "sync: input refdata.sql: copied" in out
    assert (box["lap_inputs"] / "refdata.sql").exists()


def test_corrupted_axe_keeps_the_old_copy(box):
    assert sync()[0] == 0
    put(box["inputs"], "cache/axe-4.12.0.min.js", b"/* tampered */\n", OLD + 60)
    rc, out, _ = sync()
    assert rc == 1
    assert "sync: input axe: SHA-512 mismatch: kept the old copy" in out.splitlines()
    assert (box["lap_inputs"] / "cache" / "axe-4.12.0.min.js").read_bytes() == AXE
    assert state(box)["items"]["input:axe"]["ok"] is False
    rc, out, _ = sync()  # still refused next time: the server copy is not recorded as synced
    assert rc == 1 and "SHA-512 mismatch" in out


def test_unsafe_tar_member_is_refused(tmp_path):
    import laptop_sync

    for name, kind in (("../evil", tarfile.REGTYPE), ("/abs", tarfile.REGTYPE), ("link", tarfile.SYMTYPE)):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            t.addfile(tarfile.TarInfo("ok.txt"), io.BytesIO(b""))
            info = tarfile.TarInfo(name)
            info.type = kind
            info.linkname = "/etc/passwd" if kind == tarfile.SYMTYPE else ""
            t.addfile(info, io.BytesIO(b""))
        dest = tmp_path / "out" / "d"
        with pytest.raises(ValueError, match="unsafe tar member"):
            laptop_sync.unpack(buf.getvalue(), dest)
        assert not (tmp_path / "out" / "evil").exists() and not (dest / "link").exists()
        assert not (dest / "ok.txt").exists()  # checked before anything is written


# --- state, role, lock, unreachable ---------------------------------------------------------------------------------


def test_state_file_and_last_good(box):
    assert sync()[0] == 0
    s = state(box)
    assert s["last_good"] == s["last_run"]
    assert set(s["items"]) == {f"repo:{box['lap']['ng']}", f"repo:{box['lap']['hooks']}", "input:schema.sql",
                               "input:refdata.sql", "input:axe", "input:tiktoken-cache", "input:cdn-mirror"}
    assert all(i["ok"] for i in s["items"].values())
    assert s["items"][f"repo:{box['lap']['ng']}"]["head"] == head(box["lap"]["ng"])
    srv = s["items"]["input:cdn-mirror"]["server"]
    assert (srv["kind"], srv["files"], srv["size"]) == ("dir", 2, len(b"{}\n") + len(b"blob one\n"))
    good = s["last_good"]
    commit(box["lap"]["ng"], "laptop.txt")
    commit(box["srv"]["ng"])
    assert sync()[0] == 1
    s2 = state(box)
    assert s2["last_good"] == good and s2["last_run"] >= good


def test_server_role_exits_4(box, monkeypatch):
    monkeypatch.setenv("NEUROGEN_HOST_FILE", str(box["tmp"] / "no-such-marker"))
    rc, _, err = sync()
    assert rc == 4 and err.strip() == "host: server: laptop_sync runs on the laptop only"
    assert not (box["tmp"] / "ssh-argv.jsonl").exists()


def test_bad_marker_is_one_line(box):
    (box["tmp"] / "laptop-host").write_text("desktop\n")
    rc, _, err = sync()
    assert rc == 2 and err.strip().startswith("host: ") and len(err.strip().splitlines()) == 1


def test_another_sync_running(box):
    box["tracker"].mkdir(parents=True, exist_ok=True)
    with open(box["tracker"] / "sync.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc, out, _ = sync()
    assert (rc, out) == (0, "sync: another sync is running\n")
    assert not (box["tmp"] / "ssh-argv.jsonl").exists()


def test_unreachable_exits_3_and_keeps_last_good(box, monkeypatch):
    assert sync()[0] == 0
    good = state(box)["last_good"]
    before = head(box["lap"]["ng"])
    commit(box["srv"]["ng"])
    monkeypatch.setenv("CC_STUB_DOWN", "1")
    rc, _, err = sync()
    assert rc == 3
    assert "server unreachable: nothing synced (srv: " in err
    assert head(box["lap"]["ng"]) == before
    assert state(box)["last_good"] == good


def test_gateway_fetch_input_missing_server_file(box):
    os.remove(box["inputs"] / "schema.sql")
    env = {**os.environ, **json.loads(os.environ["CC_STUB_SERVER_ENV"]),
           "SSH_ORIGINAL_COMMAND": "fetch-input schema.sql"}
    r = subprocess.run([sys.executable, str(REMOTE)], capture_output=True, env=env, timeout=60)
    assert r.returncode == 1 and r.stdout == b""
    assert len(r.stderr.decode().strip().splitlines()) == 1


# --- doctor ---------------------------------------------------------------------------------------------------------


def _state_at(tracker, minutes):
    tracker.mkdir(parents=True, exist_ok=True)
    when = (datetime.now().astimezone() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    (tracker / "sync-state.json").write_text(json.dumps({"last_run": when, "last_good": when, "items": {}}))


def test_doctor_sync_check(tmp_path, monkeypatch):
    import time

    import cc_doctor as cd

    tracker = tmp_path / "tracker"
    now = time.time()
    assert cd.check_sync(tracker, now) == []  # the server prints no line
    (tmp_path / "laptop-host").write_text("laptop\n")
    monkeypatch.setenv("NEUROGEN_HOST_FILE", str(tmp_path / "laptop-host"))
    (c,) = cd.check_sync(tracker, now)
    assert (c.section, c.status) == ("Host", "WARN") and c.fix.endswith("scripts/laptop_sync.py")
    _state_at(tracker, 31)
    (c,) = cd.check_sync(tracker, now)
    assert c.status == "WARN" and "31 min" in c.text and c.fix.startswith("python3 ")
    _state_at(tracker, 5)
    (c,) = cd.check_sync(tracker, now)
    assert (c.status, c.text) == ("PASS", "last good sync 5 min ago")
