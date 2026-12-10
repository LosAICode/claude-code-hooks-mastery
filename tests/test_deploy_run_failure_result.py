"""CC137 (2026-12-09, #1828): a failed deploy window explains itself. deploy-run writes a structured result for a
failed run (step, unit, reason class, live / not live, the continue command) as one ``FAILED: {json}`` line in its
log and as ``failure`` in its record; the window puts step, reason and the continue command on the day's report line;
the board's ``last_deploy`` and the Needs-you deploy row carry the same. Fakes only: the cc9 box (fake systemctl and
scripts, tmp tracker), fake logs under tmp_path; nothing restarts, the host role guard stays on."""
import json

import pytest

import command_center as cc
import deploy_windows as dw
import prompt_ready as pr
import prompt_run as prun
from test_command_center_cc36 import held, qbox  # noqa: F401
from test_command_center_cc9 import box, fakebin, restarted, run  # noqa: F401
from test_deploy_windows_cc28 import Fake, ready

MEM = "memory below the floor before neurogenserver-celery: 1402 MB available, needs 1500"
FAILURE = {"step": 2, "of": 3, "unit": "neurogenserver-celery", "class": "memory", "reason": MEM,
           "live": ["web"], "not_live": ["neurogenserver-celery", "neurogenserver-celery-beat"],
           "continue": prun.continue_command("memory")}


@pytest.fixture(autouse=True)
def no_next_cache(monkeypatch):
    monkeypatch.setattr(dw, "refresh_next", lambda: None)


# --- the reason class ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("reason,cls", [
    (MEM, "memory"),
    ("flock /run/lock/x scripts/restart_web.sh exited 1", "command"),
    ("proof failed: curl -s localhost:5025/api/health → (nothing)", "proof"),
    ("something new", "other"),
])
def test_failure_class(reason, cls):
    assert prun.failure_class(reason) == cls


def test_the_continue_command_is_the_owners_deploy_and_says_what_comes_first():
    assert "/deploy" in prun.continue_command("proof") and "not yet live" in prun.continue_command("proof")
    assert prun.continue_command("memory").startswith("free memory")
    assert "by hand" in prun.continue_command("migrations")


# --- deploy-run: the record and the FAILED line --------------------------------------------------------------


def failed_lines(out):
    return [json.loads(ln[len(prun.FAILED_PREFIX):]) for ln in out.splitlines() if ln.startswith(prun.FAILED_PREFIX)]


def test_a_failed_step_writes_failure_in_the_record_and_one_failed_line(qbox, held, tmp_path, capsys,  # noqa: F811
                                                                         monkeypatch):
    mem = tmp_path / "meminfo"
    mem.write_text("MemTotal:       16000000 kB\nMemAvailable:    1000000 kB\n")
    calls = {"n": 0}
    real = pr.memory

    def memory(min_mb, meminfo=None):
        calls["n"] += 1
        return pr._check("memory", True, "ok") if calls["n"] == 1 else real(min_mb, meminfo)
    monkeypatch.setattr(pr, "memory", memory)
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    out = capsys.readouterr().out
    assert restarted(tmp_path) == []
    [f] = failed_lines(out)
    assert f["step"] == 1 and f["of"] >= 1 and f["unit"] and f["class"] == "memory"
    assert "memory below the floor" in f["reason"] and f["live"] == [] and f["not_live"][0] == f["unit"]
    assert f["continue"] == prun.continue_command("memory")
    assert set(f) == {"step", "of", "unit", "class", "reason", "live", "not_live", "continue"}, "no owner quote"
    rec = prun.last_deploy_record()
    assert rec["failure"]["unit"] == f["unit"] and rec["failure"]["class"] == "memory"


def test_a_failed_command_is_class_command(box, tmp_path, capsys):  # noqa: F811
    from test_command_center_cc9 import fake_of
    (fake_of(tmp_path) / "restart_web.sh").write_text("#!/bin/sh\nexit 1\n")
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") != 0
    [f] = failed_lines(capsys.readouterr().out)
    assert f["class"] == "command" and "exited 1" in f["reason"]
    assert f["continue"] == prun.continue_command("command")


def test_checks_not_ok_is_a_not_ready_failure_with_nothing_restarted(box, tmp_path, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pr, "verdict", lambda checks: (False, ["memory: 900 MB available, needs 1500"]))
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    [f] = failed_lines(capsys.readouterr().out)
    assert f["class"] == "not-ready" and "900 MB" in f["reason"] and f["live"] == [] and "unit" not in f
    assert restarted(tmp_path) == []


def test_a_held_deploy_lock_is_class_locked(box, tmp_path, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(prun, "execute", lambda *a, **kw: (1, None))
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    [f] = failed_lines(capsys.readouterr().out)
    assert f["class"] == "locked"


# --- the window: report line ---------------------------------------------------------------------------------


def test_read_failure_reads_the_last_failed_line_and_never_crashes(tmp_path):
    log = tmp_path / "run.log"
    log.write_text("STOPPED at x\n" + prun.FAILED_PREFIX + json.dumps(FAILURE) + "\nEXIT=1\n")
    assert dw.read_failure(str(log)) == FAILURE
    log.write_text(prun.FAILED_PREFIX + "{not json\nEXIT=1\n")
    assert dw.read_failure(str(log)) is None
    assert dw.read_failure(str(tmp_path / "gone.log")) is None


def test_a_failed_window_names_step_reason_and_continue_on_the_report_line(tmp_path):
    w = Fake([ready(steps=("web", "neurogenserver-celery", "neurogenserver-celery-beat"))], exit_code=1)
    w.read_failure = lambda log: dict(FAILURE)
    rec = w.run()
    assert rec["result"] == "failed" and rec["needs"] == "owner" and w.tries == 1
    assert rec["failure"]["log"] == "/var/tmp/x.log" and rec["failure"]["class"] == "memory"
    why = rec["why"]
    assert "step 2 of 3 (neurogenserver-celery)" in why and "1402 MB" in why and "[memory]" in why
    assert "live: web" in why and "not live: neurogenserver-celery, neurogenserver-celery-beat" in why
    assert f"continue: {FAILURE['continue']}" in why and "never rerun without the owner" in why
    assert "log /var/tmp/x.log" in why
    rec["start"] = "2026-12-09T19:00:30"
    dw.write_record(rec, tmp_path / "rec", tmp_path / "rep")
    line = (tmp_path / "rep" / "2026-12-09.md").read_text().splitlines()[-1]
    assert "step 2 of 3" in line and "continue: free memory" in line and "(needs: owner)" in line


def test_a_failure_before_any_step_says_nothing_restarted(tmp_path):
    w = Fake([ready()], exit_code=3)
    w.read_failure = lambda log: {"class": "migrations", "reason": "1 migration to apply by hand: a.py", "live": [],
                                  "not_live": ["neurogenserver"], "continue": prun.continue_command("migrations")}
    why = w.run()["why"]
    assert "before any restart" in why and "[migrations]" in why and "by hand" in why


def test_a_log_with_no_failed_line_keeps_todays_text():
    w = Fake([ready()], exit_code=1)
    w.read_failure = lambda log: None
    rec = w.run()
    assert rec["why"] == "deploy-run EXIT=1 (log /var/tmp/x.log); never rerun without the owner"
    assert "failure" not in rec


# --- board and desk ------------------------------------------------------------------------------------------


def test_last_deploy_record_passes_failure_through(tmp_path):
    d = tmp_path / "deploys"
    d.mkdir()
    (d / "20261209T190030.json").write_text(json.dumps({
        "id": "20261209T190030", "started": 1, "end": 2, "result": f"failed at neurogenserver-celery: {MEM}",
        "steps": [{"unit": "web"}, {"unit": "neurogenserver-celery"}], "failure": {k: v for k, v in FAILURE.items()
                                                                                   if k != "continue"}}))
    rec = prun.last_deploy_record(d)
    assert rec["failure"]["step"] == 2 and rec["failure"]["class"] == "memory"


def test_board_last_deploy_and_needs_row_carry_step_class_and_continue():
    rec = {"id": "d1", "at": 1, "units": ["web", "neurogenserver-celery", "neurogenserver-celery-beat"],
           "result": f"failed at neurogenserver-celery: {MEM}", "deployed": [],
           "failure": {k: v for k, v in FAILURE.items() if k != "continue"}}
    ld = cc.last_deploy_board(rec)
    assert ld["line"] == "last deploy stopped at celery: memory 1402 MB < 1500"
    assert ld["class"] == "memory" and ld["step"] == "2 of 3"
    assert ld["continue"] == prun.continue_command("memory")
    row = cc.deploy_needs_row(ld)
    assert row["do"] == prun.continue_command("memory") and "stopped at celery" in row["why"]


def test_an_old_record_without_failure_keeps_the_old_board_fields():
    rec = {"id": "d0", "at": 1, "units": ["web", "neurogenserver-celery"],
           "result": f"failed at neurogenserver-celery: {MEM}", "deployed": []}
    ld = cc.last_deploy_board(rec)
    assert "class" not in ld and cc.deploy_needs_row(ld)["do"] == "/cc deploy-ready"

