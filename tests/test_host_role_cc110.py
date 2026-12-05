"""CC110 (2026-12-05): one marker file tells the server from the laptop. Missing = server, so production behaves as
before; on a laptop every production-only entry point exits 4 with the host line and does nothing else. Slot and
memory limits come from the tracker config's ``host`` block, today's constants as defaults. Pure: temp files only."""
import importlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
LINE = "host: laptop: {} runs on the server only"


@pytest.fixture
def marker(tmp_path, monkeypatch):
    def write(text):
        p = tmp_path / "neurogen-host"
        p.write_text(text)
        monkeypatch.setenv("NEUROGEN_HOST_FILE", str(p))
        return p
    return write


@pytest.fixture
def laptop(marker):
    return marker("laptop\n")


# host_role -----------------------------------------------------------------------------------------------------------

def test_missing_marker_is_server():
    import host_role

    assert not Path(os.environ["NEUROGEN_HOST_FILE"]).exists()  # conftest: no test reads the real /etc/neurogen-host
    assert host_role.host_role() == "server"
    assert host_role.refusal("deploy-run") is None


@pytest.mark.parametrize("text,role", [("server", "server"), ("server\n", "server"), (" laptop \n", "laptop")])
def test_marker_roles(marker, text, role):
    import host_role

    marker(text)
    assert host_role.host_role() == role


def test_garbage_marker_raises_with_the_file_name(marker):
    import host_role

    p = marker("desktop")
    with pytest.raises(ValueError, match=str(p)):
        host_role.host_role()


def test_require_server_exits_4_on_laptop(laptop, capsys):
    import host_role

    with pytest.raises(SystemExit) as e:
        host_role.require_server("deploy-run")
    assert e.value.code == 4
    assert LINE.format("deploy-run") in capsys.readouterr().err


def test_require_server_passes_on_server(marker):
    import host_role

    marker("server")
    host_role.require_server("deploy-run")  # no exit


def _cli(*args, env_file):
    env = {**os.environ, "NEUROGEN_HOST_FILE": str(env_file)}
    return subprocess.run([sys.executable, str(SCRIPTS / "host_role.py"), *args], capture_output=True, text=True,
                          env=env, timeout=30)


def test_cli(tmp_path):
    p = tmp_path / "h"
    assert _cli(env_file=p).stdout.strip() == "server"
    assert _cli("require", "x", env_file=p).returncode == 0
    p.write_text("laptop")
    r = _cli("require", "night_launch.sh", env_file=p)
    assert (r.returncode, r.stderr.strip()) == (4, LINE.format("night_launch.sh"))
    p.write_text("garbage")
    r = _cli("require", "x", env_file=p)
    assert r.returncode == 2 and str(p) in r.stderr


# entry points --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("argv,what", [
    (["deploy-run", "--dry-run"], "deploy-run"),
    (["deploy-ready"], "deploy-ready"),
    (["deploy-check"], "deploy-check"),
    (["next-cache"], "next-cache"),
    (["hold", "CC1", "--owner", "x"], "hold"),
    (["unhold", "CC1", "--owner", "x"], "unhold"),
    (["proofs", "--run"], "proofs --run"),
    (["proofs", "--run", "ops/CC1"], "proofs --run"),
])
def test_command_center_refuses_on_laptop(laptop, tmp_path, monkeypatch, capsys, argv, what):
    import command_center as cc

    # No config: without the refusal each would answer 2 ("No prompts config"); 4 = refused before reading anything.
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "none.json"))
    assert cc.main(argv) == 4
    assert LINE.format(what) in capsys.readouterr().err


def test_command_center_proofs_without_run_is_not_refused(laptop, tmp_path, monkeypatch):
    import command_center as cc

    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "none.json"))
    assert cc.main(["proofs"]) == 2  # reached the config read


def test_command_center_server_unchanged(tmp_path, monkeypatch):
    import command_center as cc

    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "none.json"))
    assert cc.main(["deploy-ready"]) == 2


@pytest.mark.parametrize("mod,argv,what", [
    ("deploy_windows", ["run", "--dry-run"], "deploy_windows.py run"),
    ("nightly", ["test", "--dry-run"], "nightly.py"),
    ("morning_run", [], "morning_run.py"),
])
def test_python_entry_points_refuse_on_laptop(laptop, capsys, monkeypatch, mod, argv, what):
    m = importlib.import_module(mod)
    for name in ("load_config", "Window", "Night", "take_lock", "morning"):  # would be work: must not be reached
        if hasattr(m, name):
            monkeypatch.setattr(m, name, lambda *a, **k: pytest.fail(f"{mod}.{name} reached on a laptop"))
    with pytest.raises(SystemExit) as e:
        m.main(argv)
    assert e.value.code == 4
    assert LINE.format(what) in capsys.readouterr().err


@pytest.mark.parametrize("script", ["night_launch.sh", "deploy_launch.sh"])
def test_launch_scripts_refuse_on_laptop(laptop, tmp_path, script):
    # Never the live launcher: a COPY whose every real path points into tmp_path, beside host_role.py and nothing else,
    # so a missing refusal starts no night and no deploy-run (2026-12-05: the first red run of this test did both).
    root = tmp_path / "hooks"
    (root / "scripts").mkdir(parents=True)
    text = (SCRIPTS / script).read_text()
    text = text.replace("/opt/claude-code-hooks-mastery", str(root))
    for real in ("/run/lock", "/var/lib/neurogen-test", "/var/log/neurogenserver", "/var/tmp"):
        text = text.replace(real, str(tmp_path / real.strip("/").replace("/", "_")))
    assert not any(p in text for p in ("/opt/", "/run/", "/var/")), "the copy still names a real path"
    (root / "scripts" / script).write_text(text)
    (root / "scripts" / "host_role.py").write_text((SCRIPTS / "host_role.py").read_text())
    r = subprocess.run(["bash", str(root / "scripts" / script), "--cron" if script == "night_launch.sh" else "OK"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 4
    assert LINE.format(script) in r.stderr
    assert "log:" not in r.stdout  # nothing started


# slots ---------------------------------------------------------------------------------------------------------------

def _slots_with(tmp_path, monkeypatch, cfg):
    p = tmp_path / "config.json"
    if cfg is not None:
        p.write_text(json.dumps(cfg))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(p))
    import slots

    return importlib.reload(slots)


def test_slots_defaults_without_a_host_block(tmp_path, monkeypatch):
    for cfg in (None, {}, {"prompts": {}}):
        s = _slots_with(tmp_path, monkeypatch, cfg)
        assert s.CLASSES == {"test": 2, "sandbox": 1, "build": 1}
        assert s.MEMORY_MAX == {"test": "2G", "sandbox": "3G", "build": "2G"}
        assert s.MIN_AVAILABLE_KB == int(1.5 * 1024 * 1024)
        assert s.MAX_PSI_AVG10 == 20.0


def test_slots_reads_the_host_block(tmp_path, monkeypatch):
    s = _slots_with(tmp_path, monkeypatch, {"host": {"slots": {"test": 4}, "memory_max": {"sandbox": "6G"},
                                                      "min_available_gb": 3, "psi_limit": 40}})
    assert s.CLASSES == {"test": 4, "sandbox": 1, "build": 1}
    assert s.MEMORY_MAX == {"test": "2G", "sandbox": "6G", "build": "2G"}
    assert s.MIN_AVAILABLE_KB == 3 * 1024 * 1024
    assert s.MAX_PSI_AVG10 == 40.0
    assert len(s.lock_paths("test")) == 4


def test_slots_bad_values_keep_defaults(tmp_path, monkeypatch):
    s = _slots_with(tmp_path, monkeypatch, {"host": {"slots": {"test": 0, "sandbox": "x", "nope": 3},
                                                      "memory_max": {"test": 5}, "min_available_gb": -1,
                                                      "psi_limit": "high"}})
    assert s.CLASSES == {"test": 2, "sandbox": 1, "build": 1}
    assert s.MEMORY_MAX["test"] == "2G"
    assert s.MIN_AVAILABLE_KB == int(1.5 * 1024 * 1024)
    assert s.MAX_PSI_AVG10 == 20.0


def test_slots_guard_message_names_the_configured_floor(tmp_path, monkeypatch):
    s = _slots_with(tmp_path, monkeypatch, {"host": {"min_available_gb": 3}})
    mem = tmp_path / "meminfo"
    mem.write_text("MemAvailable: 2097152 kB\n")
    monkeypatch.setenv("NEUROGEN_SLOT_MEMINFO", str(mem))
    monkeypatch.setenv("NEUROGEN_SLOT_PSI", str(tmp_path / "nopsi"))
    assert s.guard_reason() == "MemAvailable 2.00 GB < 3 GB"


@pytest.fixture(autouse=True)
def _restore_slots(monkeypatch):
    yield
    if "slots" in sys.modules:  # later tests in this process see the default module again
        monkeypatch.undo()
        importlib.reload(sys.modules["slots"])


# doctor + status line ------------------------------------------------------------------------------------------------

def test_doctor_host_check(marker, tmp_path):
    import cc_doctor as cd

    vault = tmp_path / "vault.key"
    (c,) = cd.check_host(vault=vault)
    assert (c.section, c.name, c.status, c.text) == ("Host", "host", "PASS", "server")
    marker("laptop")
    (c,) = cd.check_host(vault=vault)
    assert (c.status, c.text) == ("PASS", "laptop")
    vault.write_text("k")
    (c,) = cd.check_host(vault=vault)
    assert c.status == "WARN" and str(vault) in c.text
    vault.unlink()
    p = marker("what")
    (c,) = cd.check_host(vault=vault)
    assert c.status == "FAIL" and str(p) in c.text


def test_doctor_prints_host_first(tmp_path, monkeypatch):
    import cc_doctor as cd

    checks, _ = cd.run(ROOT, tmp_path, tmp_path, tmp_path / "none.json")
    assert (checks[0].section, checks[0].name) == ("Host", "host")
    text = cd.render_text(checks, ROOT).splitlines()
    assert text[1:3] == ["== Host", "PASS  host: server"]


def _status_line():
    spec = importlib.util.spec_from_file_location("status_line_v6_cc110", ROOT / ".claude" / "status_lines" /
                                                  "status_line_v6.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_status_line_shows_laptop_only(marker, monkeypatch):
    sl = _status_line()
    monkeypatch.setattr(sl, "next_segment", lambda now=None: "")
    data = {"model": {"display_name": "M"}, "session_id": "s",
            "context_window": {"context_window_size": 1000, "current_usage": {"input_tokens": 1}}}
    assert "laptop" not in sl.generate_status_line(data)
    marker("server")
    assert "laptop" not in sl.generate_status_line(data)
    marker("laptop")
    assert "laptop" in sl.generate_status_line(data)
    marker("junk")
    assert "laptop" not in sl.generate_status_line(data)  # doctor reports a bad marker; the line never breaks
