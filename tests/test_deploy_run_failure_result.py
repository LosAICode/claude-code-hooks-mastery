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
from test_deploy_windows_cc28 import CFG, Fake, ready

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


LOW = {"name": "memory", "ok": False, "detail": "1000 MB available, needs 1500"}
HIGH = {"name": "memory", "ok": True, "detail": "4000 MB available"}


def low_after_web(monkeypatch, tmp_path, reads_low):
    """CC144: deploy-ready's and the before-step-1 reads are fine; once web restarted, ``reads_low`` reads are low
    (None = every one), then fine again. Keyed on what restarted, not on how many reads came before."""
    left = {"n": reads_low}

    def memory(min_mb, meminfo=None):
        if restarted(tmp_path) and (left["n"] is None or left["n"] > 0):
            if left["n"] is not None:
                left["n"] -= 1
            return dict(LOW)
        return dict(HIGH)
    monkeypatch.setattr(pr, "memory", memory)


def fake_sleep(monkeypatch):
    slept = []
    monkeypatch.setattr(cc, "_floor_sleep", slept.append, raising=False)
    return slept


def test_a_failed_step_writes_failure_in_the_record_and_one_failed_line(qbox, held, tmp_path, capsys,  # noqa: F811
                                                                         monkeypatch):
    # CC144: the low read comes at a later step (a read before step 1 restarts nothing and writes no record)
    low_after_web(monkeypatch, tmp_path, None)
    fake_sleep(monkeypatch)
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    out = capsys.readouterr().out
    [f] = failed_lines(out)
    assert f["step"] == 2 and f["of"] >= 2 and f["unit"] == "app-celery" and f["class"] == "memory"
    assert "memory below the floor" in f["reason"] and f["live"] == ["web"] and f["not_live"][0] == f["unit"]
    assert f["continue"] == prun.continue_command("memory")
    assert set(f) == {"step", "of", "unit", "class", "reason", "live", "not_live", "continue"}, "no owner quote"
    rec = prun.last_deploy_record()
    assert rec["failure"]["unit"] == f["unit"] and rec["failure"]["class"] == "memory"


# --- CC144: the floor before step 1 restarts nothing; a later step waits for memory --------------------------


def test_memory_low_before_step_1_restarts_nothing_opens_no_window_and_writes_no_record(qbox, held, tmp_path,  # noqa: F811
                                                                                        capsys, monkeypatch):
    reads = {"n": 0}

    def memory(min_mb, meminfo=None):  # deploy-ready's own check passes; the read before step 1 is low
        reads["n"] += 1
        return dict(HIGH) if reads["n"] == 1 else dict(LOW)
    monkeypatch.setattr(pr, "memory", memory)
    slept = fake_sleep(monkeypatch)
    opened, dropped = [], []
    monkeypatch.setattr(cc, "open_window", lambda *a, **kw: opened.append(a) or "/nowhere")
    real_drop = cc._drop_window
    monkeypatch.setattr(cc, "_drop_window", lambda path, prior: (dropped.append((path, prior)), real_drop(path, prior)))
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    out = capsys.readouterr().out
    assert restarted(tmp_path) == []
    assert "Nothing restarted: memory below the floor before web: 1000 MB available, needs 1500" in out
    assert "STOPPED at" not in out
    [f] = failed_lines(out)
    assert f["class"] == "memory" and f["live"] == [] and "unit" not in f
    assert f["reason"].startswith("memory below the floor before web: 1000 MB available, needs 1500")
    assert f["not_live"] and f["continue"] == prun.continue_command("memory")
    assert opened == [] and len(dropped) == 1, "no restart window opened; the held one dropped"
    assert prun.last_deploy_record() is None, "no deploy record written"
    assert slept == [], "before step 1 nothing waits: the window retries"


def test_a_later_step_waits_for_memory_and_goes_on_when_it_is_back(qbox, held, tmp_path, capsys,  # noqa: F811
                                                                   monkeypatch):
    low_after_web(monkeypatch, tmp_path, 2)
    slept = fake_sleep(monkeypatch)
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 0
    out = capsys.readouterr().out
    assert "app-celery" in restarted(tmp_path) and "app" in restarted(tmp_path), "every unit restarted"
    assert "memory below the floor before app-celery: 1000 MB available, needs 1500; waiting 30 s (1 of 10)" in out
    assert "(2 of 10)" in out and "(3 of 10)" not in out
    assert "memory back above the floor before app-celery: 4000 MB available" in out
    assert slept == [30, 30]
    assert "STOPPED at" not in out and failed_lines(out) == []


def test_a_later_step_low_for_the_whole_wait_stops_with_class_memory(qbox, held, tmp_path, capsys,  # noqa: F811
                                                                     monkeypatch):
    low_after_web(monkeypatch, tmp_path, None)
    slept = fake_sleep(monkeypatch)
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    out = capsys.readouterr().out
    assert "STOPPED at app-celery" in out and "app-celery" not in restarted(tmp_path)
    assert slept == [30] * 10
    [f] = failed_lines(out)
    assert f["class"] == "memory" and f["unit"] == "app-celery" and f["live"] == ["web"]
    assert f["reason"].startswith("memory below the floor before app-celery: 1000 MB available, needs 1500")
    assert "(waited 5 min)" in f["reason"]
    assert prun.failure_class(f["reason"]) == "memory"


def test_floor_wait_options_come_from_the_map_and_zero_means_no_wait(qbox, held, tmp_path, capsys,  # noqa: F811
                                                                    monkeypatch):
    from test_command_center_cc9 import set_map
    from test_command_center_cc36 import queue_map

    def edit(umap):
        queue_map(tmp_path)(umap)
        umap["deploy"]["ready_checks"]["floor_wait_for_s"] = 0
    set_map(qbox, tmp_path, edit)
    assert pr.DEFAULTS["floor_wait_every_s"] == 30 and pr.DEFAULTS["floor_wait_for_s"] == 300
    low_after_web(monkeypatch, tmp_path, None)
    slept = fake_sleep(monkeypatch)
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    out = capsys.readouterr().out
    assert slept == [] and "STOPPED at app-celery" in out
    [f] = failed_lines(out)
    assert f["reason"] == "memory below the floor before app-celery: 1000 MB available, needs 1500"


def test_a_deploy_ready_wait_on_memory_only_is_class_memory(box, tmp_path, capsys):  # noqa: F811
    (tmp_path / "meminfo").write_text("MemAvailable:     900000 kB\n")
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    [f] = failed_lines(capsys.readouterr().out)
    assert f["class"] == "memory" and "878 MB" in f["reason"] and f["live"] == [] and "unit" not in f
    assert restarted(tmp_path) == []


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


NOTHING_LIVE = {"class": "memory", "reason": "memory below the floor before neurogenserver: 1002 MB available, "
                "needs 1500", "live": [], "not_live": ["neurogenserver"], "continue": prun.continue_command("memory")}


def test_a_memory_failure_with_nothing_live_is_launched_again_and_ships():
    w = Fake([ready()])
    codes = [1, 0]
    w.read_exit = lambda log: codes.pop(0)
    w.read_failure = lambda log: dict(NOTHING_LIVE)
    rec = w.run()
    assert rec["result"] == "shipped" and len(w.launched) == 2 and "failure" not in rec
    assert w.now == CFG["retry_every_min"] * 60
    assert any("WAIT" in s and "1002 MB" in s and f"reading again in {CFG['retry_every_min']} min" in s
               for s in w.said)


def test_a_memory_failure_with_nothing_live_past_the_retry_budget_waits_for_the_next_window():
    w = Fake([ready()], exit_code=1)
    w.read_failure = lambda log: dict(NOTHING_LIVE)
    rec = w.run()
    assert rec["result"] == "wait" and "needs" not in rec
    assert "next window" in rec["why"] and "1002 MB" in rec["why"]
    assert "never rerun without the owner" not in rec["why"]
    assert len(w.launched) == CFG["retry_for_min"] // CFG["retry_every_min"] + 1


def test_a_memory_failure_with_a_unit_live_is_failed_and_never_rerun():
    w = Fake([ready(steps=("web", "neurogenserver-celery"))], exit_code=1)
    w.read_failure = lambda log: dict(FAILURE)
    rec = w.run()
    assert rec["result"] == "failed" and rec["needs"] == "owner" and len(w.launched) == 1
    assert "never rerun without the owner" in rec["why"]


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

