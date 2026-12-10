"""CC36 (2026-11-13): deploys stop waiting on the sandbox lock. Owner 11-13 ("Take it if free"): the wave lock is a
queue lock, not a WAIT. deploy-ready shows who holds it and how many runs queue. deploy-run takes it if it is free
(no new sandbox starts during the restart); if it is held, deploy-run restarts anyway with the memory floor checked
before every step. `--only` keeps the restart window open while plan steps remain. Proof costs count once per prompt,
and a cost over 5 credits is flagged as needing its own owner OK. Fakes only: tmp lock files, fake systemctl."""
import fcntl
import json
import subprocess
from types import SimpleNamespace

import pytest

import command_center as cc
import prompt_ready as pr
from test_command_center_cc9 import NOW, box, fakebin, restarted, run, set_map  # noqa: F401
from test_prompt_join import session, write_sessions

OTHER = "dddd4444-0000-0000-0000-000000000004"
HOLDER_SID = "eeee5555-0000-0000-0000-000000000005"


def queue_map(tmp_path):
    def edit(umap):
        rc = umap["deploy"]["ready_checks"]
        rc["locks"] = []
        rc["queue_locks"] = [str(tmp_path / "sandbox.lock")]
    return edit


@pytest.fixture
def qbox(box, tmp_path):
    set_map(box, tmp_path, queue_map(tmp_path))
    return box


@pytest.fixture
def held(tmp_path):
    """Another process holds the sandbox lock (a real flock, as a sandbox run would)."""
    lock = tmp_path / "sandbox.lock"
    lock.touch()
    p = subprocess.Popen(["flock", str(lock), "sleep", "30"])
    for _ in range(100):
        if subprocess.run(["flock", "-n", str(lock), "true"]).returncode != 0:
            break
        subprocess.run(["sleep", "0.05"])
    yield p
    p.kill()
    p.wait()


@pytest.fixture
def window(box, tmp_path):
    path = tmp_path / "restart-window"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["restart_window"] = str(path)
    (tmp_path / "config.json").write_text(json.dumps(c))
    return path


def sessions(box, *rows):
    write_sessions(box.parent / "tracker", list(rows))


# --- Do 2: who holds the lock and who waits -----------------------------------------------------------------

LSLOCKS = """\
 3369747 3137366 WRITE* /run/lock/wave.lock
 3336507 3137366 WRITE* /run/lock/wave.lock
 3137366         WRITE  /run/lock/wave.lock
 4000000         WRITE  /run/lock/other.lock
"""
CMDLINES = {
    3137366: "flock -w 10800 /run/lock/wave.lock scripts/run_sandboxed_tests.sh --root=/var/tmp/sbx-security-L28-3 tests/a.py",
    3336507: "flock /run/lock/wave.lock scripts/run_sandboxed_tests.sh --root=/var/tmp/sbx-crm-CRM2-1 tests/b.py",
    3369747: "flock -w 34180 /run/lock/wave.lock scripts/run_sandboxed_tests.sh --root=/var/tmp/sbx-nightly-2026-11-13-1",
}


def fake_lslocks(cmd, **kw):
    assert cmd[0] == "lslocks"
    return SimpleNamespace(returncode=0, stdout=LSLOCKS, stderr="")


def test_lock_queue_names_the_holder_its_prompt_and_session_and_the_waiters():
    q = pr.lock_queue("/run/lock/wave.lock", run=fake_lslocks, cmdline=CMDLINES.get,
                      session_of=lambda pid: HOLDER_SID if pid == 3137366 else None)
    assert q["holder"] == {"pid": 3137366, "prompt": "security-L28", "session": HOLDER_SID[:8]}
    assert [w["prompt"] for w in q["waiters"]] == ["nightly-2026-11-13", "crm-CRM2"]
    assert all(w["pid"] != 4000000 for w in q["waiters"])


def test_queue_check_never_waits_and_says_how_many_runs_queue(monkeypatch):
    monkeypatch.setattr(pr, "_held", lambda f, run: True)
    c = pr.queue_check(["/run/lock/wave.lock"], run=fake_lslocks, cmdline=CMDLINES.get, session_of=lambda pid: None)
    assert c["ok"] and c["name"] == "sandbox lock"
    assert "held by security-L28 (pid 3137366)" in c["detail"] and "2 sandbox runs queued" in c["detail"]
    monkeypatch.setattr(pr, "_held", lambda f, run: False)
    assert pr.queue_check(["/run/lock/wave.lock"], run=fake_lslocks)["detail"] == "free"


def test_deploy_ready_is_ok_while_a_sandbox_holds_the_queue_lock(qbox, held, capsys):
    code, checks, data = _checks(capsys)
    assert code == 0 and data["verdict"] == "OK" and checks["locks"]["ok"]
    assert checks["sandbox lock"]["ok"] and "held by" in checks["sandbox lock"]["detail"]
    assert "0 sandbox runs queued" in checks["sandbox lock"]["detail"]
    assert run("deploy-ready") == 0
    assert "OK  sandbox lock (held by" in capsys.readouterr().out


def test_a_lock_under_locks_still_waits(box, tmp_path, capsys):
    with open(tmp_path / "sandbox.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, checks, _ = _checks(capsys)
    assert code == 1 and not checks["locks"]["ok"]


def test_cc_deploy_line_shows_the_queue(qbox, held, capsys):
    line = cc.deploy_line(cc.View(cc.load_config(), 0))
    assert line.startswith("Deploy: OK · sandbox lock held by") and "0 queued" in line


def _checks(capsys):
    code = run("deploy-ready", "--json")
    data = json.loads(capsys.readouterr().out)
    return code, {c["name"]: c for c in data["checks"]}, data


# --- Do 3: deploy-run takes the lock if free, else restarts with the memory floor per step -------------------


def test_deploy_run_takes_a_free_sandbox_lock_for_the_restart(qbox, tmp_path, capsys, monkeypatch):
    seen = []

    def fake_execute(plan, umap, repo, owner_ok, before_step=None, **kw):
        seen.append(subprocess.run(["flock", "-n", str(tmp_path / "sandbox.lock"), "true"]).returncode)
        return 1, None
    import prompt_run as prun
    monkeypatch.setattr(prun, "execute", fake_execute)
    run("deploy-run", "--owner-ok", "go", "--no-commit")
    out = capsys.readouterr().out
    assert seen == [1], "the lock is held by deploy-run while the steps run"
    assert "sandbox lock taken" in out
    assert subprocess.run(["flock", "-n", str(tmp_path / "sandbox.lock"), "true"]).returncode == 0, "released after"


def test_deploy_run_restarts_while_a_sandbox_holds_the_lock(qbox, held, tmp_path, capsys):
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 0
    out = capsys.readouterr().out
    assert "sandbox lock held by" in out and "memory floor checked before each step" in out
    assert restarted(tmp_path)


def test_memory_below_the_floor_before_a_step_stops_it(qbox, held, tmp_path, capsys, monkeypatch):
    mem = tmp_path / "meminfo"
    mem.write_text("MemTotal:       16000000 kB\nMemAvailable:    1000000 kB\n")
    # deploy-ready's own memory check would WAIT first: let it pass, then the floor read before step 1 is low
    calls = {"n": 0}
    real = pr.memory

    def memory(min_mb, meminfo=None):
        calls["n"] += 1
        return pr._check("memory", True, "ok") if calls["n"] == 1 else real(min_mb, meminfo)
    monkeypatch.setattr(pr, "memory", memory)
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    out = capsys.readouterr().out
    # CC144: low before the first step restarts nothing (no STOPPED: no step started); the window retries it
    assert "Nothing restarted: memory below the floor before" in out and "STOPPED at" not in out
    assert restarted(tmp_path) == []


def test_dry_run_takes_no_lock_and_names_it(qbox, held, tmp_path, capsys):
    assert run("deploy-run", "--owner-ok", "go", "--dry-run") == 0
    out = capsys.readouterr().out
    assert f"would take the sandbox lock {tmp_path / 'sandbox.lock'} if free (now held by" in out


# --- Do 4: --only keeps the window open while steps remain -----------------------------------------------


def test_only_keeps_the_window_open_while_steps_remain_and_the_last_closes_it(box, window, tmp_path, capsys):
    sessions(box, session(OTHER, name="assistants", seen=1))
    assert run("deploy-run", "--owner-ok", "go", "--only", "app-celery", "--no-commit") == 0
    out = capsys.readouterr().out
    assert window.exists(), "web still to restart: the window stays open"
    assert "window stays open until" in out and "1 step remains (web)" in out and "· deploy done" not in out
    assert run("deploy-run", "--owner-ok", "go", "--only", "web", "--no-commit") == 0
    out = capsys.readouterr().out
    assert not window.exists() and "Tell: assistants · deploy done" in out


def test_a_failed_step_keeps_the_window_and_the_hint_says_rerun_without_only(box, window, tmp_path, capsys):
    from test_command_center_cc9 import fake_of
    (fake_of(tmp_path) / "restart_web.sh").write_text("#!/bin/sh\nexit 1\n")
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") != 0
    out = capsys.readouterr().out
    assert window.exists() and "--close-window" in out and "--only <step>" not in out
    assert "runs only the steps not yet live" in out


def test_close_window_closes_it_and_tells_sessions(box, window, tmp_path, capsys):
    sessions(box, session(OTHER, name="assistants", seen=1))
    window.write_text(json.dumps({"owner_ok": "go", "units": ["app"], "expires": "2099-01-01T00:00:00+00:00"}))
    assert run("deploy-run", "--close-window") == 0
    out = capsys.readouterr().out
    assert not window.exists() and "Tell: assistants · " in out and "commits to main are open again" in out


# --- Do 6: proof cost ------------------------------------------------------------------------------------


def test_proof_total_counts_prompts_once_and_flags_big_costs():
    rows = [{"id": "20261113T151657-da32", "prompt": "ops/HF6", "proof_cost": 0},
            {"id": "20261113T175058-0341", "prompt": "ops/HF6", "proof_cost": 0},
            {"id": "20261113T081015-b498", "prompt": "academic-search/A25", "proof_cost": 51},
            {"id": "20261113T090000-aaaa", "prompt": "ops/HF14", "proof_cost": 0.5}]
    assert cc.proof_total(rows) == ("proofs: 3, 0.5 credits in all; academic-search/A25 51 cr: needs its own owner OK")
    assert cc.request_facts({"verify": "PASS", "proof_cost": 51}) == "verify PASS · proof 51 cr (over 5 cr: needs its own owner OK)"
    assert cc.request_facts({"verify": "PASS", "proof_cost": 5}) == "verify PASS · proof 5 cr"


def test_proof_cost_help_says_this_deploys_proof(capsys):
    with pytest.raises(SystemExit):
        cc.main(["request", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "this deploy's live proof, in credits" in out


# --- Do 5: a lock timeout from affected_tests is not a pass for `set --tests` --------------------------------


def test_a_lock_timeout_results_file_is_no_pass(tmp_path):
    import prompt_plan as pp
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": [], "tally": {"LOCK-TIMEOUT": 2}}))
    summary, why = pp.read_verdict(f)
    assert summary is None and "NOT RUN (not a test result)" in why
    f.write_text(json.dumps({"results": [{"file": "x"}], "tally": {"PASS": 1}}))
    assert pp.read_verdict(f)[0].endswith("| OK")


def test_close_window_prints_deploy_done_with_no_session_to_tell(tmp_path, capsys, monkeypatch):
    """CC120: the deploy windows push main only after this line, so it is printed even when no session is live."""
    monkeypatch.setattr(cc, "_live_others", lambda view: [])
    win = tmp_path / "window.json"
    win.write_text("{}")
    cc.close_window(None, str(win), done=True)
    out = capsys.readouterr().out
    assert "deploy done: commits to main are open again" in out and "Tell:" not in out and not win.exists()
    win.write_text("{}")
    cc.close_window(None, str(win), done=False)
    out = capsys.readouterr().out
    assert "deploy stopped" in out and "deploy done" not in out
