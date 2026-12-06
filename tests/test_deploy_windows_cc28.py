"""CC28 (2026-11-10, #961): deploy windows by day. Pure: deploy-ready, the launcher, the run's log, locks, sleep and
the clock are fakes; nothing here reads prod, takes a lock or restarts a unit."""
import json
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import deploy_windows as dw

QUOTE = "Owner 2026-11-10: standing OK for scheduled deploy windows; migrations and holds still need me."
CFG = {**dw.DEFAULTS, "enabled": True, "standing_ok": {"quote": QUOTE, "date": "2026-11-10"}}


def ready(checks=(), steps=("neurogenserver",), untested=(), migrations=(), prompts=({"module": "ops", "id": "X1"},)):
    return {"verdict": "OK", "checks": list(checks),
            "plan": {"prompts": list(prompts), "steps": [{"unit": u} for u in steps], "untested": list(untested),
                     "migrations": list(migrations), "migrate": "the §4 command"}}


def ok(name):
    return {"name": name, "ok": True, "detail": ""}


def wait(name, detail="x"):
    return {"name": name, "ok": False, "detail": detail}


class Fake(dw.Window):
    def __init__(self, reads, cfg=CFG, dry_run=False, held=(), exit_code=0, launch_rc=None, done=True,
                 push=("pushed", "abc..def  main -> main")):
        super().__init__(cfg, "11:00", dry_run=dry_run)
        self.reads = list(reads)
        self.now = 0.0
        self.launched = []
        self.said = []
        self.ready = lambda: (0, self.reads.pop(0) if len(self.reads) > 1 else self.reads[0], "")
        self.lock_held = lambda path: path in held
        self.sleep = self._sleep
        self.clock = lambda: self.now
        self.launch_rc = launch_rc
        self.launch = self._launch
        self.read_exit = lambda log: exit_code
        self.deploy_done = lambda log: done  # CC120: never the real log, never the real git push
        self.pushed = []
        self.push = lambda: (self.pushed.append(1), push)[1]
        self.dry_plan = lambda quote: f"PLAN for {quote}"
        self.say = self.said.append

    def _launch(self, quote, actor):
        self.launched.append((quote, actor))
        return (None, "/var/tmp/x.log") if self.launch_rc is None else (self.launch_rc, "busy")

    def _sleep(self, s):
        self.now += s


def test_ok_ships_once_with_the_standing_quote_and_the_window_as_actor():
    w = Fake([ready([ok("memory"), ok("verify")])])
    rec = w.run()
    assert rec["result"] == "shipped"
    assert w.launched == [(f"{QUOTE} (window 11:00)", "window 11:00")]


def test_nothing_to_restart_is_quiet_even_under_a_wait():
    w = Fake([ready([wait("verify")], steps=())])
    assert w.run()["result"] == "nothing" and not w.launched


def test_retryable_wait_reads_again_then_ships():
    w = Fake([ready([wait("no NeuroGen AI build running", "reads '1'")]), ready([ok("no NeuroGen AI build running")])])
    rec = w.run()
    assert rec["result"] == "shipped" and w.tries == 2 and w.now == 600


def test_retryable_wait_gives_up_at_fifty_minutes():
    w = Fake([ready([wait("memory", "900 MB")])])
    rec = w.run()
    assert rec["result"] == "wait" and not w.launched
    assert w.now <= 50 * 60 and w.tries == 5 + 1  # reads at 0,10,20,30,40,50 min
    assert "next window" in rec["why"]


@pytest.mark.parametrize("r", [
    ready([wait("verify", "modules/ changed since the last /verify")]),
    ready([wait('ops/X1 held by the owner ("not yet")')]),
    ready([wait("no deploy freeze")]),
    ready([ok("memory")], untested=[{"module": "ops", "id": "X1", "why": "no tests: line"}]),
    ready([ok("memory")], migrations=[{"file": "abc.py", "applied_at_boot": False, "in_prod": False}]),
    ready([wait("memory"), wait("verify")]),  # one terminal WAIT stops the window even beside a retryable one
])
def test_terminal_wait_never_launches_and_never_retries(r):
    w = Fake([r])
    rec = w.run()
    assert rec["result"] == "wait" and rec["needs"] == "session or owner"
    assert not w.launched and w.tries == 1 and w.now == 0


def test_migration_wait_names_what_the_owner_runs():
    rec = Fake([ready(migrations=[{"file": "abc.py", "applied_at_boot": False, "in_prod": False}])]).run()
    assert "abc.py" in rec["why"] and "the §4 command" in rec["why"]


def test_applied_migration_and_none_verdict_pass():
    plan = ready(migrations=[{"file": "abc.py", "applied_at_boot": False, "in_prod": True}])["plan"]
    assert dw.window_checks(plan) == []  # `none: <why>` is never in plan["untested"] (prompt_plan.untested_why)


@pytest.mark.parametrize("cfg,held,why", [
    ({**CFG, "enabled": False}, (), "off"),
    ({**CFG, "standing_ok": {"quote": ""}}, (), "no standing OK"),
    (CFG, (dw.NIGHT_LOCK,), "night"),
    (CFG, (dw.DEPLOY_LOCK,), "another deploy-run"),
])
def test_skips(cfg, held, why):
    w = Fake([ready()], cfg=cfg, held=held)
    rec = w.run()
    assert rec["result"] == "skipped" and why in rec["why"] and not w.launched and w.tries == 0


def test_dry_run_never_launches_even_when_off_and_prints_the_plan():
    w = Fake([ready()], cfg={**CFG, "enabled": False}, dry_run=True)
    rec = w.run()
    assert rec["result"] == "would ship" and not w.launched
    assert any(s.startswith("PLAN for " + QUOTE) for s in w.said)


def test_dry_run_does_not_wait_out_a_retryable_wait():
    w = Fake([ready([wait("locks")])], dry_run=True)
    assert w.run()["result"] == "wait" and w.now == 0


@pytest.mark.parametrize("code,launch_rc", [(1, None), (3, None), (None, None), (0, 2)])
def test_failed_run_is_reported_for_the_owner_and_not_rerun(code, launch_rc):
    w = Fake([ready()], exit_code=code, launch_rc=launch_rc)
    rec = w.run()
    assert rec["result"] == "failed" and rec["needs"] == "owner" and w.tries == 1


@pytest.fixture(autouse=True)
def no_next_cache(monkeypatch):
    """CC56: no test runs the real ``command_center.py next-cache`` (it reads the live tracker); calls are counted."""
    calls = []
    monkeypatch.setattr(dw, "refresh_next", lambda: calls.append(1))
    return calls


def test_main_writes_the_record_and_exits_zero_on_skip(monkeypatch, tmp_path, no_next_cache):
    monkeypatch.setattr(dw, "load_config", lambda: {**CFG, "enabled": False})
    monkeypatch.setattr(dw, "RECORD_DIR", tmp_path / "rec")
    monkeypatch.setattr(dw, "REPORT_DIR", tmp_path / "rep")
    monkeypatch.setattr(dw, "run_ready", lambda: pytest.fail("a window that is off read deploy-ready"))
    monkeypatch.setattr(dw, "launch", lambda q, a: pytest.fail("a window that is off launched"))
    assert dw.main(["run", "--time", "15:00"]) == 0
    assert "window 15:00: **skipped**" in next((tmp_path / "rep").glob("*.md")).read_text()
    assert json.loads(next((tmp_path / "rec").glob("*.json")).read_text())["result"] == "skipped"
    assert no_next_cache == [1]  # CC56: the record is written, then next.json


def test_main_dry_run_writes_nothing(monkeypatch, tmp_path, no_next_cache):
    monkeypatch.setattr(dw, "load_config", lambda: {**CFG, "enabled": False})
    monkeypatch.setattr(dw, "write_record", lambda rec: pytest.fail("a dry run wrote a record"))
    monkeypatch.setattr(dw, "lock_held", lambda path: True)  # skip before deploy-ready is read
    assert dw.main(["run", "--dry-run", "--time", "11:00"]) == 0
    assert no_next_cache == []


def test_write_record_appends_one_line_per_window(tmp_path):
    for t in ("11:00", "15:00"):
        dw.write_record({"window": t, "start": f"2026-11-10T{t}:01", "result": "nothing", "why": "w"},
                        tmp_path / "rec", tmp_path / "rep")
    lines = (tmp_path / "rep" / "2026-11-10.md").read_text().splitlines()
    assert lines[0] == "# Deploy windows 2026-11-10" and len([x for x in lines if x.startswith("- ")]) == 2
    assert len(list((tmp_path / "rec").glob("*.json"))) == 2


@pytest.mark.parametrize("now,want", [("2026-11-10T10:59", "11:00"), ("2026-11-10T15:00", "15:00"),
                                      ("2026-11-10T19:40", "19:00")])
def test_nearest_window(now, want):
    assert dw.nearest_window(datetime.fromisoformat(now), CFG["times"]) == want


def test_config_defaults_are_off_and_merge(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"prompts": {"deploy_windows": {"enabled": True}}}))
    got = dw.load_config(p)
    assert got["enabled"] is True and got["times"] == ["11:00", "15:00", "19:00"]
    assert dw.load_config(tmp_path / "missing.json")["enabled"] is False


def test_read_exit_waits_for_the_line(tmp_path):
    log = tmp_path / "r.log"
    log.write_text("ready\n")
    t = [0.0]

    def sleep(s):
        t[0] += s
        if t[0] >= 30:
            log.write_text("ready\nEXIT=0\n")

    assert dw.read_exit(str(log), sleep=sleep, clock=lambda: t[0], limit_s=600) == 0
    assert dw.read_exit(str(tmp_path / "none.log"), sleep=sleep, clock=lambda: t[0], limit_s=0) is None


def test_deploy_record_session_falls_back_to_the_window_actor():
    src = (Path(dw.__file__).parent / "prompt_run.py").read_text()
    assert '"session": pr.own_session() or os.environ.get("CC_DEPLOY_ACTOR")' in src


def test_a_hung_deploy_ready_or_launcher_is_a_record_not_a_crash():
    import subprocess

    def hang(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)

    rc, got, err = dw.run_ready(run=hang)
    assert rc == 124 and got is None and "TimeoutExpired" in err
    assert dw.launch("q", "window 11:00", run=hang)[0] == 124
    w = Fake([ready()])
    w.ready = lambda: (124, None, "TimeoutExpired")
    rec = w.run()
    assert rec["result"] == "failed" and rec["needs"] == "owner" and not w.launched


# --- CC120 (owner 12-06): push main to GitHub only after a successful deploy ------------------------------


def test_a_done_window_pushes_main_once_and_says_so():
    w = Fake([ready()])
    rec = w.run()
    assert rec["result"] == "shipped" and rec["push"] == "pushed" and "needs" not in rec and w.pushed == [1]
    assert "main pushed to GitHub: abc..def  main -> main" in rec["why"]


@pytest.mark.parametrize("code,launch_rc", [(1, None), (None, None), (0, 2)])
def test_a_failed_run_never_pushes(code, launch_rc):
    w = Fake([ready()], exit_code=code, launch_rc=launch_rc)
    assert w.run()["result"] == "failed" and w.pushed == []


def test_exit_zero_without_deploy_done_does_not_push_and_asks_the_owner():
    w = Fake([ready()], done=False)
    rec = w.run()
    assert rec["result"] == "shipped" and rec["push"] == "not pushed" and rec["needs"] == "owner" and w.pushed == []
    assert dw.DONE_LINE in rec["why"]


def test_nothing_wait_and_dry_run_never_push():
    for w in (Fake([ready(steps=())]), Fake([ready([wait("verify")])]), Fake([ready()], dry_run=True)):
        w.run()
        assert w.pushed == []


def test_github_ahead_is_reported_for_the_owner():
    w = Fake([ready()], push=("not pushed", "GitHub has commits main lacks (behind 2, ahead 9): ..."))
    rec = w.run()
    assert rec["push"] == "not pushed" and rec["needs"] == "owner" and "behind 2, ahead 9" in rec["why"]


def test_deploy_done_reads_the_closing_line_not_the_window_open_quote(tmp_path):
    log = tmp_path / "run.log"
    opened = "Tell: a · restart window open until 21:31: no code commits to main until 'deploy done' (delivered)\n"
    log.write_text(opened + "EXIT=0\n")
    assert dw.deploy_done(str(log)) is False
    log.write_text(opened + "\ndeploy done: commits to main are open again\nEXIT=0\n")
    assert dw.deploy_done(str(log)) is True
    log.write_text(opened + "\ndeploy stopped (a step failed); window closed: commits to main are open again\nEXIT=1\n")
    assert dw.deploy_done(str(log)) is False
    assert dw.deploy_done(str(tmp_path / "none.log")) is False


class Git:
    """A fake ``subprocess.run`` for git: one (returncode, stdout, stderr) per subcommand; records every call."""

    def __init__(self, **rcs):
        self.rcs, self.calls = rcs, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        rc, out, err = self.rcs.get(cmd[3].replace("-", "_"), (0, "", ""))
        return SimpleNamespace(returncode=rc, stdout=out, stderr=err)


def test_push_main_fast_forward_pushes_without_force(tmp_path):
    git = Git(push=(0, "", "To github.com:x/y.git\n   abc..def  main -> main\n"))
    assert dw.push_main(run=git, repo=tmp_path) == ("pushed", "abc..def  main -> main")
    assert [c[3:] for c in git.calls] == [["fetch", "origin", "main"],
                                         ["merge-base", "--is-ancestor", "origin/main", "main"],
                                         ["push", "origin", "main"]]
    assert all(c[:3] == ["git", "-C", str(tmp_path)] for c in git.calls)
    assert not any("--force" in a or a == "-f" for c in git.calls for a in c)


def test_push_main_github_ahead_does_not_push(tmp_path):
    git = Git(merge_base=(1, "", ""), rev_list=(0, "2\t9\n", ""))
    res, line = dw.push_main(run=git, repo=tmp_path)
    assert res == "not pushed" and "behind 2, ahead 9" in line and "scratch worktree" in line
    assert not any(c[3] == "push" for c in git.calls)


@pytest.mark.parametrize("sub", ["fetch", "merge_base", "push"])
def test_push_main_a_git_error_is_failed(tmp_path, sub):
    git = Git(**{sub: (128, "", "fatal: could not read from remote\n")})
    res, line = dw.push_main(run=git, repo=tmp_path)
    assert res == "failed" and "fatal: could not read from remote" in line


def test_push_main_a_hung_git_is_failed_not_a_crash(tmp_path):
    def hung(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    assert dw.push_main(run=hung, repo=tmp_path)[0] == "failed"
