# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC47 (owner 2026-11-16): proofs as code. ``set --proof-cmd`` refuses a command outside the allowlist; deploy-run
runs each deployed prompt's ``proof_cmd`` after the window ends; a pass (exit 0, no usage row on a probe account) sets
done and closes the issue; a failure is noted, stays owed, and its inbox gets the log's last 20 lines; a timeout kills
the probe; a running build skips it; a failed unit runs none. Fake probe, fake usage reader: nothing touches prod."""
import json
import os
import sys
from datetime import datetime

import pytest

import command_center as cc
import prompt_center as pc
import prompt_proof as pf
from test_command_center_cc9 import LIVE_SID, NOW, box, fakebin, git, run, write_prompt  # noqa: F401

GONE = "eeee5555-0000-0000-0000-000000000005"
P1 = "docs/Prompts/files/Files-FP13-X.md"

OK_PROBE = "import sys\nprint('checks ok')\nsys.exit(0)\n"
CHROME_OK = "import ux_walk\nsb = ux_walk.load_sandboxed_browser()  # sandboxed_browser drops to neurogen-render\n" \
            "from playwright.sync_api import sync_playwright\n"

# CC54: a probe that imports build_app writes its own rows, so it needs the vault's DATABASE_URL; it prints the
# eventlet switch the runner gives it. One that only names build_app in its docstring talks HTTP and stays out.
DB_PROBE = "import os\nprint('skip=' + str(os.environ.get('NEUROGEN_SKIP_EVENTLET_MONKEYPATCH')))\n\n\n" \
           "def main():\n    from channel_listeners_server import build_app\n    return build_app()\n"
DOC_PROBE = '"""Rows come from build_app() in the minter (build_app, never the factory)."""\n' + OK_PROBE


NOW_TS = datetime.fromisoformat(NOW).timestamp()


def view():
    return cc.View(cc.load_config(), datetime.fromisoformat(NOW).timestamp())


def meta_of(box, rel):
    return pc.parse_frontmatter((box / rel).read_text())[0]


class Usage:
    """A fake ai_usage_logs: ``max_id`` before, then the rows the probe 'added'."""

    def __init__(self, before=100, rows=()):
        self.before, self.rows, self.calls = before, list(rows), []

    def max_id(self):
        self.calls.append("max")
        return self.before

    def rows_after(self, after):
        self.calls.append(("after", after))
        return list(self.rows)


class Spawn:
    """A fake probe: writes ``lines`` to the log and exits ``code``."""

    def __init__(self, code=0, lines=("checks ok",), timed_out=False):
        self.code, self.lines, self.timed_out, self.calls = code, lines, timed_out, []

    def __call__(self, argv, accounts, repo, opt, log, timeout):
        self.calls.append({"argv": argv, "accounts": accounts, "repo": repo})
        with open(log, "a") as f:
            f.write("\n".join(self.lines) + "\n")
        return {"code": None if self.timed_out else self.code, "timed_out": self.timed_out}


@pytest.fixture
def probes(box, tmp_path, monkeypatch):
    """Probe scripts in the box's tests/browser/; the runner's paths (log root, locks, python) under tmp."""
    b = box / "tests" / "browser"
    b.mkdir(parents=True)
    (b / "ok_probe.py").write_text(OK_PROBE)
    (b / "chrome_probe.py").write_text(CHROME_OK)
    (b / "ux_mint.py").write_text("print('NGCOOKIE')\n")
    (b / "raw_chrome_probe.py").write_text("from playwright.sync_api import sync_playwright\n")
    (b / "boot_probe.py").write_text("from app import create_app\n")
    (box / "scripts" / "evil.py").write_text(OK_PROBE)
    (b / "link_probe.py").symlink_to(box / "scripts" / "evil.py")
    live = box / "tests" / "live_probes"
    live.mkdir(parents=True)
    (live / "db_probe.py").write_text(DB_PROBE)
    (b / "doc_probe.py").write_text(DOC_PROBE)
    cfg = json.loads(open(os.environ["SESSION_TRACKER_CONFIG"]).read())
    cfg["prompts"]["proof_cmd"] = {"log_root": str(tmp_path / "proof-logs"), "lock": str(tmp_path / "proof.lock"),
                                   "walk_lock": str(tmp_path / "walk.lock"), "python": sys.executable,
                                   "timeout_s": 300}
    open(os.environ["SESSION_TRACKER_CONFIG"], "w").write(json.dumps(cfg))
    sent, comments = [], []
    monkeypatch.setattr(cc, "notify", lambda sid, kind, text, ref=None: sent.append((sid, kind, text, ref)) or bool(sid))
    monkeypatch.setattr(cc, "post_comment", lambda v, n, body, close=False: comments.append((n, close)) or True)
    return {"sent": sent, "comments": comments, "opt": pf.options(cfg["prompts"])}


def deployed(box, rel=P1, sid=GONE, **meta):
    m = {"id": "FP13", "status": "deployed", "session_id": sid, "issue": "\"1056\"", "proof": "\"fp3 probe as 322\"",
         "proof_owed": "\"2026-10-30T12:00:00\"", "proof_cmd": "\"tests/browser/ok_probe.py {out}\"",
         "proof_account": "\"322\"", **meta}
    write_prompt(box, rel.split("docs/Prompts/", 1)[1], {k: v for k, v in m.items() if v is not None})
    return rel


# --- CC54: a DB-writing probe runs under the vault -------------------------------------------------------------------


def test_validate_runs_a_probe_that_imports_build_app_under_the_vault(box, probes):
    got = pf.validate("tests/live_probes/db_probe.py --owner 321", "", box, probes["opt"])
    assert got["argv"] == [probes["opt"]["vault"], sys.executable, "tests/live_probes/db_probe.py", "--owner", "321"]
    assert got["vault"] is True


@pytest.mark.parametrize("script", ["tests/browser/ok_probe.py", "tests/browser/doc_probe.py"])
def test_validate_keeps_an_http_probe_out_of_the_vault(box, probes, script):
    got = pf.validate(script, "", box, probes["opt"])
    assert got["argv"] == [sys.executable, script] and got["vault"] is False


def test_run_proofs_spawns_a_db_probe_under_the_vault(box, probes):
    rel = deployed(box, proof_cmd="\"tests/live_probes/db_probe.py --owner 321\"", proof_account=None)
    spawn = Spawn()
    assert cc.run_proofs(view(), [rel], True, umap={}, usage=Usage(), spawn_fn=spawn) == 0
    assert spawn.calls[0]["argv"][:3] == [probes["opt"]["vault"], sys.executable, "tests/live_probes/db_probe.py"]


def test_the_real_spawn_gives_only_the_vault_probe_the_eventlet_switch(box, probes, fakebin, monkeypatch):
    monkeypatch.delenv("NEUROGEN_SKIP_EVENTLET_MONKEYPATCH", raising=False)
    vault = fakebin / "vault_exec.sh"  # /dev/shm: /tmp is noexec
    vault.write_text("#!/bin/sh\necho vault-ran\nexec \"$@\"\n")
    vault.chmod(0o755)
    (box / "tests/browser/env_probe.py").write_text(DB_PROBE.split("\n\n\n")[0] + "\n")
    opt = {**probes["opt"], "vault": str(vault)}
    logs = {}
    for name, cmd in (("db", "tests/live_probes/db_probe.py"), ("http", "tests/browser/env_probe.py")):
        got = pf.run_one(cmd, None, module="ops", ident=f"CC54-{name}", repo=str(box), opt=opt, now=NOW_TS,
                         usage=Usage(), guards=lambda: [])
        assert got["verdict"] == "pass", got
        logs[name] = open(got["log"]).read()
    assert "vault-ran" in logs["db"] and "skip=1" in logs["db"]
    assert "vault-ran" not in logs["http"] and "skip=None" in logs["http"]


# --- Do 1: the allowlist ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cmd,acct,why", [
    ("scripts/evil.py", "", "outside the allowlist"),
    ("tests/browser/../../scripts/evil.py", "", "outside the allowlist"),
    ("tests/browser/link_probe.py", "", "outside the allowlist"),  # a symlink out of the dir is resolved
    ("tests/browser/ok_probe.py | tee /tmp/x", "", "shell characters"),
    ("tests/browser/ok_probe.py; rm -rf /", "", "shell characters"),
    ("tests/browser/ok_probe.py $HOME", "", "shell characters"),
    ("tests/browser/ux_mint.py 322", "", "cookie minter"),
    ("tests/browser/ok_probe.py", "1", "not a probe account"),
    ("tests/browser/boot_probe.py", "", "boots the app"),
    ("tests/browser/raw_chrome_probe.py", "", "without sandboxed_browser"),
    ("tests/browser/missing_probe.py", "", "does not exist"),
])
def test_validate_refuses(box, probes, cmd, acct, why):
    with pytest.raises(ValueError, match=why):
        pf.validate(cmd, acct, box, probes["opt"])


def test_validate_accepts_a_probe_with_its_out_dir_and_accounts(box, probes):
    got = pf.validate(f"venv/bin/python tests/browser/ok_probe.py {pf.OUT} --files 3", "318, 322", box, probes["opt"])
    assert got["argv"] == [sys.executable, "tests/browser/ok_probe.py", pf.OUT, "--files", "3"]
    assert got["accounts"] == [318, 322] and got["chrome"] is False
    assert pf.validate("tests/browser/chrome_probe.py", "321", box, probes["opt"])["chrome"] is True


def test_set_refuses_a_proof_cmd_outside_the_allowlist_and_writes_nothing(box, probes, capsys):
    rel = deployed(box, proof_cmd="\"tests/browser/ok_probe.py\"")
    before = (box / rel).read_text()
    assert run("set", "FP13", "deployed", "--proof-cmd", "scripts/evil.py", "--no-commit") == 2
    assert "outside the allowlist" in capsys.readouterr().err and (box / rel).read_text() == before
    assert run("set", "FP13", "deployed", "--proof-account", "7", "--no-commit") == 2
    assert (box / rel).read_text() == before


def test_set_writes_a_checked_proof_cmd(box, probes):
    rel = deployed(box, proof_cmd=None, proof_account=None)
    assert run("set", "FP13", "deployed", "--proof-cmd", "tests/browser/ok_probe.py {out}", "--proof-account", "322",
               "--no-commit") == 0
    m = meta_of(box, rel)
    assert m["proof_cmd"] == "tests/browser/ok_probe.py {out}" and str(m["proof_account"]) == "322"


# --- Do 2/3: the runner and the verdict --------------------------------------------------------------------------


def test_a_pass_sets_done_with_the_proof_and_closes_the_issue(box, probes, capsys):
    rel = deployed(box)
    spawn, usage = Spawn(), Usage(before=4242)
    assert cc.run_proofs(view(), [rel], True, umap={}, usage=usage, spawn_fn=spawn) == 0
    p = next(x for x in view().prompts if x.id == "FP13")
    m = pc.parse_frontmatter(p.path.read_text())[0]
    assert p.status == "done" and "proof_owed" not in m
    assert m["proof"].startswith("tests/browser/ok_probe.py {out} exit 0 · ai_usage_logs max 4242 unchanged · ")
    assert m["proof"].endswith("/files-FP13.log")
    assert probes["comments"] == [("1056", True)]
    assert spawn.calls[0]["accounts"] == [322] and spawn.calls[0]["argv"][-1].endswith("/files-FP13")
    assert "checks ok" not in capsys.readouterr().out  # the probe's output is never printed


def test_new_rows_on_other_accounts_still_pass(box, probes):
    deployed(box)
    usage = Usage(before=10, rows=[{"id": 11, "user_id": 77, "credits": 3, "cost_usd": 0.02}])
    assert cc.run_proofs(view(), None, True, umap={}, usage=usage, spawn_fn=Spawn()) == 0
    p = next(x for x in view().prompts if x.id == "FP13")
    assert p.status == "done" and "1 new rows, none on a probe account" in p.meta["proof"]


def test_a_usage_row_on_a_probe_account_is_a_fail_with_its_cost(box, probes, capsys):
    rel = deployed(box)
    usage = Usage(before=10, rows=[{"id": 11, "user_id": 322, "credits": 1.03, "cost_usd": 0.0079},
                                   {"id": 12, "user_id": 77, "credits": 2, "cost_usd": 0.01}])
    assert cc.run_proofs(view(), [rel], True, umap={}, usage=usage, spawn_fn=Spawn()) == 1
    out = capsys.readouterr().out
    assert "FAIL (usage: 1 rows on probe account 322, 1.03 cr ($0.0079))" in out
    m = meta_of(box, rel)
    assert m["status"] == "deployed" and m["proof_owed"] and "proof_cmd FAIL: usage: 1 rows" in m["notes"]
    assert probes["comments"] == []


def test_a_failure_is_noted_stays_owed_and_its_inbox_gets_the_last_20_lines(box, probes, capsys):
    rel = deployed(box, notes="\"2026-10-30: landed\"")
    lines = [f"line {i}" for i in range(1, 31)]
    assert cc.run_proofs(view(), [rel], True, umap={}, usage=Usage(), spawn_fn=Spawn(code=3, lines=lines)) == 1
    out = capsys.readouterr().out
    assert "files/FP13: FAIL (exit 3)" in out and "line 30" not in out
    m = meta_of(box, rel)
    assert m["status"] == "deployed" and m["proof_owed"]
    assert m["notes"].startswith("2026-10-30: landed; ") and "proof_cmd FAIL: exit 3" in m["notes"]
    assert len((box / rel).read_text().split("---", 2)[1].encode()) < pc.HEAD_BYTES
    [(sid, kind, text, ref)] = probes["sent"]
    assert sid == GONE and kind == "proof" and ref == "files/FP13"
    body = text.split("Last 20 lines of the log:\n", 1)[1].splitlines()
    assert body == lines[-20:]


def test_a_second_failure_replaces_the_first_note(box, probes):
    rel = deployed(box, notes="\"2026-10-30: landed\"")
    for code in (3, 4):
        assert cc.run_proofs(view(), [rel], True, umap={}, usage=Usage(), spawn_fn=Spawn(code=code)) == 1
    notes = meta_of(box, rel)["notes"]
    assert notes.startswith("2026-10-30: landed; ") and notes.count("proof_cmd FAIL") == 1 and "exit 4" in notes


def test_a_probe_past_its_limit_is_killed_and_fails(box, probes, monkeypatch):
    (box / "tests/browser/slow_probe.py").write_text("import time\nprint('started', flush=True)\ntime.sleep(60)\n")
    rel = deployed(box, proof_cmd="\"tests/browser/slow_probe.py\"", proof_account=None)
    cfg = json.loads(open(os.environ["SESSION_TRACKER_CONFIG"]).read())
    cfg["prompts"]["proof_cmd"]["timeout_s"] = 1
    open(os.environ["SESSION_TRACKER_CONFIG"], "w").write(json.dumps(cfg))
    t0 = datetime.now().timestamp()
    assert cc.run_proofs(view(), [rel], True, umap={}, usage=Usage()) == 1  # the REAL spawn
    assert datetime.now().timestamp() - t0 < 20
    m = meta_of(box, rel)
    assert m["status"] == "deployed" and "timed out after 1 s" in m["notes"]
    assert "started" in probes["sent"][0][2]


def test_the_real_spawn_runs_a_passing_probe_from_the_repo(box, probes):
    rel = deployed(box, proof_account=None)
    assert cc.run_proofs(view(), [rel], True, umap={}, usage=Usage()) == 0
    assert next(x for x in view().prompts if x.id == "FP13").status == "done"


def test_a_running_build_skips_the_probe(box, probes, tmp_path, capsys):
    rel = deployed(box)
    (tmp_path / "state" / "builds").write_text("1\n")
    umap = {"deploy": {"guards": [{"name": "no build running", "command": "psql -tAc x", "expect": "0"}]}}
    spawn, usage = Spawn(), Usage()
    assert cc.run_proofs(view(), [rel], True, umap=umap, usage=usage, spawn_fn=spawn) == 0
    assert spawn.calls == [] and usage.calls == []
    assert "SKIPPED (no build running" in capsys.readouterr().out and meta_of(box, rel)["status"] == "deployed"


def test_a_held_runner_lock_runs_nothing(box, probes, tmp_path):
    rel = deployed(box)
    held = pf.take_lock(str(tmp_path / "proof.lock"))
    spawn = Spawn()
    try:
        assert cc.run_proofs(view(), [rel], True, umap={}, usage=Usage(), spawn_fn=spawn) == 0
    finally:
        held.close()
    assert spawn.calls == [] and meta_of(box, rel)["status"] == "deployed"


def test_a_live_holder_is_told_and_its_prompt_is_not_set(box, probes, capsys):
    rel = deployed(box, sid=LIVE_SID)  # the box's tracker has LIVE_SID live
    assert cc.run_proofs(view(), [rel], True, umap={}, usage=Usage(), spawn_fn=Spawn()) == 0
    assert meta_of(box, rel)["status"] == "deployed"
    [(sid, kind, text, _)] = probes["sent"]
    assert sid == LIVE_SID and "proof_cmd passed" in text


def test_a_hand_edited_proof_cmd_outside_the_allowlist_never_runs(box, probes):
    rel = deployed(box, proof_cmd="\"scripts/evil.py\"")
    spawn = Spawn()
    assert cc.run_proofs(view(), [rel], True, umap={}, usage=Usage(), spawn_fn=spawn) == 1
    assert spawn.calls == [] and "refused: proof_cmd script" in meta_of(box, rel)["notes"]


# --- deploy-run: after the window, never after a failed unit -----------------------------------------------------


def _with_proof_cmd(box):
    rel = "docs/Prompts/agents/Agents-A2-X.md"
    text = (box / rel).read_text().replace("---\n", "---\nproof_cmd: \"tests/browser/ok_probe.py\"\n", 1)
    text = text.replace("id: A2", "id: A2\nissue: \"55\"", 1)
    (box / rel).write_text(text)
    git(box, "add", "-A")
    git(box, "commit", "-q", "-m", "a2 proof_cmd")
    return rel


def test_deploy_run_runs_the_proof_cmd_of_what_it_deployed(box, probes, monkeypatch, capsys):
    rel = _with_proof_cmd(box)
    spawn, usage = Spawn(), Usage()
    monkeypatch.setattr(pf, "spawn", spawn)
    monkeypatch.setattr(pf, "PsqlUsage", lambda opt: usage)
    assert run("deploy-run", "--owner-ok", "owner: ship A1 and A2", "--no-commit") == 0, capsys.readouterr()
    out = capsys.readouterr().out
    assert len(spawn.calls) == 1 and "agents/A2: PASS" in out
    assert meta_of(box, rel)["status"] == "done" and probes["comments"][-1] == ("55", True)


def test_deploy_run_with_a_failed_unit_runs_no_proof(box, probes, tmp_path, monkeypatch, capsys):
    rel = _with_proof_cmd(box)
    (tmp_path / "state" / "health").write_text("502")
    spawn = Spawn()
    monkeypatch.setattr(pf, "spawn", spawn)
    monkeypatch.setattr(pf, "PsqlUsage", lambda opt: Usage())
    assert run("deploy-run", "--owner-ok", "go", "--no-commit") == 1
    assert spawn.calls == [] and meta_of(box, rel)["status"] == "on-main"


# --- Do 4: proofs --run ---------------------------------------------------------------------------------------------


def test_proofs_run_runs_one_owed_proof_cmd(box, probes, monkeypatch, capsys):
    deployed(box)
    spawn = Spawn()
    monkeypatch.setattr(pf, "spawn", spawn)
    monkeypatch.setattr(pf, "PsqlUsage", lambda opt: Usage())
    assert run("proofs", "--run", "FP13", "--no-commit") == 0
    assert len(spawn.calls) == 1 and next(x for x in view().prompts if x.id == "FP13").status == "done"


def test_proofs_run_refuses_a_prompt_with_no_proof_cmd(box, probes, capsys):
    deployed(box, proof_cmd=None)
    assert run("proofs", "--run", "FP13", "--no-commit") == 2
    assert "no proof_cmd" in capsys.readouterr().err


def test_proofs_lists_an_auto_proof(box, probes, capsys):
    deployed(box)
    assert run("proofs") == 0
    assert "auto: proof_cmd runs at deploy" in capsys.readouterr().out
