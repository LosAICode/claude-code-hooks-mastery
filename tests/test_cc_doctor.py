"""CC57 (#1410): ``command_center.py doctor`` and ``where``, ported from Control Tower (TW1-TW3, v0.4.0 ``8d65e3d``).

One line per check, PASS/WARN/FAIL/OFF, every WARN or FAIL with the fix; exit 0 with no FAIL, 1 with any; read-only.
Control Tower's tests build their fixture with ``install.sh``; the command center has no installer, so the fixture
is a temp copy of this repo with a hand-made HOME, tracker config and project (never the live config). The CC57
adaptations (no ``VERSION`` = not a Control Tower install, key files under HOME, ``work_queue.counts``, cron lines,
the pytest probe outside the project tree) have their own tests below.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import cc_doctor as cd  # noqa: E402

SKIP = shutil.ignore_patterns(".git", "venv", ".venv", "reports", "__pycache__", "tests", "logs", "parked", "settings.local.json",
                              "*.log", "*.jsonl")


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def copy_clone(src, dst):
    """The fixture's copy of this clone. Its own CLAUDE.md imports the live project: the fixture writes its own."""
    def ignore(d, names):
        return set(SKIP(d, names)) | ({"CLAUDE.md"} if Path(d) == Path(src) else set())

    shutil.copytree(src, dst, ignore=ignore)


def test_copy_skips_a_venv_symlink(tmp_path):
    """CC80: a worktree's ``venv`` symlink was followed and copied (7.1 GB per fixture use, /var/tmp 99% 11-29)."""
    env = tmp_path / "env"
    env.mkdir()
    (env / "big.bin").write_bytes(b"\0" * (60 * 1024 * 1024))
    src = tmp_path / "clone"
    (src / "scripts").mkdir(parents=True)
    (src / "scripts" / "x.py").write_text("x = 1\n")
    (src / "venv").symlink_to(env)
    (src / ".venv").symlink_to(env)
    copy_clone(src, tmp_path / "ct")
    size = sum(f.stat().st_size for f in (tmp_path / "ct").rglob("*") if f.is_file())
    assert size < 50 * 1024 * 1024
    assert (tmp_path / "ct" / "scripts" / "x.py").exists()


@pytest.fixture
def setup(tmp_path):
    ct = tmp_path / "ct"
    copy_clone(ROOT, ct)
    proj = tmp_path / "proj"
    (proj / "Documentation" / "Prompts" / "Ops" / "Pending").mkdir(parents=True)
    _git(tmp_path, "init", "-q", "-b", "main", str(proj))
    (proj / "CLAUDE.md").write_text("# Project\n\nRun `make test`.\n")
    (proj / "Documentation" / "Prompts" / "README.md").write_text("# Prompts\n")
    (proj / "deploy.json").write_text(json.dumps({"rules": [{"paths": ["web/**"], "units": ["web"]}]}))
    (ct / "CLAUDE.md").write_text(f"# Sessions here work on the project\n@{proj}/CLAUDE.md\n")
    (ct / ".claude" / "settings.local.json").write_text(json.dumps({"permissions": {"additionalDirectories": [str(proj)]}}))
    home = tmp_path / "home"
    tracker = home / ".claude" / "session-tracker"
    tracker.mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(json.dumps({"autoCompactWindow": 400000, "cleanupPeriodDays": 99}))
    (tracker / "config.json").write_text(json.dumps({
        "session_log": {"dest": str(proj / "Session-Log.md")},
        "prompts": {"repo": str(proj), "root": "Documentation/Prompts", "unit_map": "deploy.json"}}))
    # the user-level key files of the command center's box (CC57): /verify and the planning skill
    for rel in (".claude/commands/verify.md", ".claude/skills/fable-plans-opus-codes/SKILL.md"):
        (ct / rel).unlink(missing_ok=True)
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("# user level\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_TRACKER", "CLAUDE"))}
    env.update(HOME=str(home), CC_NEXT_CACHE="0", CC_AUTO_COMMENT="0", CC_LANDING_CACHE="off")
    return {"ct": ct, "proj": proj, "home": home, "env": env, "tracker": tracker}


def doctor(s, *flags):
    got = subprocess.run([sys.executable, str(s["ct"] / "scripts" / "command_center.py"), "doctor", *flags],
                         capture_output=True, text=True, env=s["env"], cwd=str(s["ct"]), timeout=300)
    return got.returncode, got.stdout + got.stderr


def checks(s):
    rc, out = doctor(s, "--json")
    return rc, json.loads(out)["checks"]


def by_name(rows, name):
    hit = [r for r in rows if r["name"] == name]
    assert hit, f"no check named {name!r}: " + ", ".join(r["name"] for r in rows)
    return hit[0]


def assert_fails(s, name, fix_bit):
    rc, out = doctor(s)
    assert rc == 1, out
    lines = out.splitlines()
    i = next((n for n, line in enumerate(lines) if line.startswith("FAIL") and name in line), None)
    assert i is not None, out
    assert i + 1 < len(lines) and "fix:" in lines[i + 1] and fix_bit in lines[i + 1], out


# Control Tower's (TW1) ---------------------------------------------------------------------------------------------

def test_fresh_copy_has_no_fail_and_hooks_warn(setup):
    rc, out = doctor(setup)
    assert rc == 0, out
    assert out.startswith(f"Command Center doctor: {setup['ct']}"), out
    assert not [line for line in out.splitlines() if line.startswith("FAIL")], out
    hooks = [line for line in out.splitlines() if "session record" in line]
    assert hooks and hooks[0].startswith("WARN"), out
    assert f"start `claude` from {setup['ct']}" in out


def test_every_warn_and_fail_carries_a_fix(setup):
    _rc, rows = checks(setup)
    for r in rows:
        if r["status"] in ("WARN", "FAIL"):
            assert r["fix"], r


def test_a_session_record_makes_hooks_pass(setup):
    (setup["tracker"] / "abc123.json").write_text(json.dumps({
        "session_id": "abc123", "state": "ended", "cwd": str(setup["ct"]), "started": "2026-11-27T10:00:00Z",
        "last_seen": "2026-11-27T10:00:05Z"}))
    rc, rows = checks(setup)
    hooks = by_name(rows, "hooks: session record")
    assert hooks["status"] == "PASS" and "newest 2026-11-27T10:00:05Z" in hooks["text"]
    assert rc == 0


def test_json_form(setup):
    rc, out = doctor(setup, "--json")
    data = json.loads(out)
    assert rc == 0 and data["ok"] is True
    for r in data["checks"]:
        assert set(r) >= {"section", "name", "status", "text", "fix"}
        assert r["status"] in ("PASS", "WARN", "FAIL", "OFF")


def test_missing_project_claude_md_fails(setup):
    (setup["proj"] / "CLAUDE.md").unlink()
    assert_fails(setup, "CLAUDE.md import", "checkout -- CLAUDE.md")


def test_no_import_line_names_the_line_to_add_and_no_installer(setup):
    (setup["ct"] / "CLAUDE.md").write_text("# nothing imported\n")
    assert_fails(setup, "CLAUDE.md import", f"`@{setup['proj']}/CLAUDE.md`")
    _rc, out = doctor(setup)
    assert not [line for line in out.splitlines() if "fix:" in line and "install.sh" in line], out


def test_config_placeholder_fails(setup):
    path = setup["tracker"] / "config.json"
    cfg = json.loads(path.read_text())
    cfg["session_log"]["dest"] = "/path/to/your/project/docs/Session-Log.md"
    path.write_text(json.dumps(cfg))
    assert_fails(setup, "config placeholders", "session_log.dest")


def test_hook_pointing_at_a_missing_file_fails(setup):
    path = setup["ct"] / ".claude" / "settings.json"
    path.write_text(path.read_text().replace(".claude/hooks/stop.py", ".claude/hooks/gone.py"))
    assert_fails(setup, "hook files", "gone.py")


def test_broken_unit_map_fails(setup):
    (setup["proj"] / "deploy.json").write_text("{ not json")
    assert_fails(setup, "unit map", "deploy.json")


def test_doctor_writes_nothing(setup):
    def snapshot():
        out = {}
        for base in (setup["ct"], setup["proj"], setup["home"]):
            for p in base.rglob("*"):
                # gh keeps its own state (device-id) under HOME when `gh auth status` runs: not doctor's write
                if p.is_file() and not {"__pycache__", ".git", "gh"} & set(p.parts):
                    out[str(p)] = p.stat().st_mtime_ns
        return out

    before = snapshot()
    doctor(setup)
    assert snapshot() == before


def test_a_missing_key_file_fails(setup):
    (setup["ct"] / ".claude" / "commands" / "new-prompt.md").unlink()
    assert_fails(setup, "key files", "new-prompt.md")


# TW2: version and .ct-new on a Control Tower install (a clone with VERSION) ---------------------------------------

@pytest.fixture
def clones(tmp_path):
    """An origin at VERSION 0.4.0 (one commit after 0.3.0) and a clone of it."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    for k, v in (("user.name", "t"), ("user.email", "t@example.invalid"), ("commit.gpgsign", "false")):
        _git(origin, "config", k, v)
    for v in ("0.3.0", "0.4.0"):
        (origin / "VERSION").write_text(v + "\n")
        _git(origin, "add", "VERSION")
        _git(origin, "commit", "-q", "-m", v)
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    return origin, clone


def test_version_up_to_date_passes(clones):
    (c,) = cd.check_version(clones[1], online=False)
    assert c.status == "PASS" and "0.4.0" in c.text


def test_version_behind_origin_warns_with_the_update_fix(clones):
    _git(clones[1], "reset", "-q", "--hard", "HEAD~1")
    (c,) = cd.check_version(clones[1], online=False)
    assert c.status == "WARN" and "0.3.0" in c.text and "0.4.0" in c.text
    assert "git pull && ./install.sh --diff" in c.fix


def test_version_online_fetches_first(clones):
    origin, clone = clones
    (origin / "VERSION").write_text("0.5.0\n")
    _git(origin, "commit", "-q", "-am", "0.5.0")
    assert cd.check_version(clone, online=False)[0].status == "PASS"  # origin/main not fetched yet
    (c,) = cd.check_version(clone, online=True)
    assert c.status == "WARN" and "0.5.0" in c.text


def test_a_ct_new_file_in_the_project_warns_on_a_control_tower_install(tmp_path):
    clone, proj = tmp_path / "ct", tmp_path / "proj"
    (clone / "templates" / "project").mkdir(parents=True)
    (clone / "templates" / "project" / "deploy.json").write_text("{}")
    (clone / "VERSION").write_text("0.4.0\n")
    proj.mkdir()
    (proj / "deploy.json.ct-new").write_text("{}")
    (c,) = cd.check_ct_new(clone, str(proj))
    assert c.status == "WARN" and "deploy.json.ct-new" in c.text and "deploy.json" in c.fix


# CC57: the command center is not a Control Tower install ----------------------------------------------------------

def test_no_version_turns_the_install_only_checks_off(setup):
    rc, rows = checks(setup)
    for name in ("version", "unmerged updates", "project CLAUDE.md filled in"):
        r = by_name(rows, name)
        assert r["status"] == "OFF" and "no VERSION" in r["text"], r
    assert rc == 0


def test_project_claude_md_holes_do_not_warn_here(setup):
    (setup["proj"] / "CLAUDE.md").write_text("# Project\n\nSet `<module>/<ID>` and <first 4 chars of the id>.\n")
    _rc, rows = checks(setup)
    assert by_name(rows, "project CLAUDE.md filled in")["status"] == "OFF"


def test_key_files_found_under_home_pass(setup):
    _rc, rows = checks(setup)
    r = by_name(rows, "key files")
    assert r["status"] == "PASS" and "2 of them under" in r["text"], r


def test_a_user_level_key_file_missing_everywhere_fails(setup):
    (setup["home"] / ".claude" / "commands" / "verify.md").unlink()
    assert_fails(setup, "key files", "verify.md")


def test_install_update_is_a_key_file_only_on_a_control_tower_install(tmp_path):
    clone = tmp_path / "ct"
    for rel in cd.KEY_FILES:
        (clone / rel).parent.mkdir(parents=True, exist_ok=True)
        (clone / rel).write_text("x")
    assert cd.check_key_files(clone)[0].status == "PASS"
    (clone / "VERSION").write_text("0.4.0\n")
    (c,) = cd.check_key_files(clone)
    assert c.status == "FAIL" and "install_update.py" in c.text


def test_the_grant_is_read_from_user_settings_too(setup):
    (setup["ct"] / ".claude" / "settings.local.json").write_text("{}")
    user = setup["home"] / ".claude" / "settings.json"
    data = json.loads(user.read_text())
    data["permissions"] = {"additionalDirectories": [str(setup["proj"])]}
    user.write_text(json.dumps(data))
    _rc, rows = checks(setup)
    r = by_name(rows, "project folder grant")
    assert r["status"] == "PASS" and str(user) in r["text"], r


def test_no_grant_warns_here_and_fails_on_a_control_tower_install(setup):
    (setup["ct"] / ".claude" / "settings.local.json").write_text("{}")
    rows = cd.check_settings(setup["ct"], setup["home"], str(setup["proj"]))
    r = next(c for c in rows if c.name == "project folder grant")
    assert r.status == "WARN" and "additionalDirectories" in r.fix
    (setup["ct"] / "VERSION").write_text("0.4.0\n")
    rows = cd.check_settings(setup["ct"], setup["home"], str(setup["proj"]))
    assert next(c for c in rows if c.name == "project folder grant").status == "FAIL"


@pytest.mark.parametrize("queue, want", [
    ({"counts": {"stalled": 3, "stale_claims": 2}, "stalled": [{"a": 1}]}, (3, 2)),  # the command center's shape
    ({"stalled": 4, "stale_claims": 1}, (4, 1)),  # flat ints
    ({"stalled": [{"a": 1}, {"b": 2}]}, (2, 0)),  # a bare list
    ({}, (0, 0)),
])
def test_queue_counts_reads_the_work_queue_shapes(queue, want):
    assert cd.queue_counts(queue) == want


def test_stalled_prompts_uses_the_counts_block():
    queue = {"counts": {"stalled": 2, "stale_claims": 1}, "stalled": [{"x": 1}, {"y": 2}]}

    def run(cmd, cwd=None, timeout=60):
        if "--json" in cmd:
            return 0, json.dumps({"work_queue": queue}), ""
        return 0, "", ""

    got = {c.name: c for c in cd.check_command_center(Path("/x"), False, run=run)}
    assert got["stalled prompts"].status == "WARN" and got["stalled prompts"].text == "2 stalled, 1 stale claim(s)"


def test_a_slow_audit_warns_and_gets_the_long_timeout():
    seen = {}

    def run(cmd, cwd=None, timeout=60):
        if "audit" in cmd:
            seen["timeout"] = timeout
            return 124, "", f"did not finish in {timeout} s"
        return 0, json.dumps({"work_queue": {}}) if "--json" in cmd else "", ""

    got = {c.name: c for c in cd.check_command_center(Path("/x"), False, run=run)}
    assert seen["timeout"] == cd.AUDIT_TIMEOUT_S >= 300
    assert got["audit"].status == "WARN" and "did not finish" in got["audit"].text and got["audit"].fix


def test_run_reports_a_timeout_as_124():
    rc, _o, err = cd._run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.5)
    assert rc == 124 and "did not finish" in err


def test_the_pytest_probe_never_runs_in_the_project_tree(tmp_path):
    calls = []

    def run(cmd, cwd=None, timeout=60):
        calls.append((cmd, cwd))
        return 0, "pytest 9.0.0\n", ""

    repo = tmp_path / "proj"
    (repo / "venv" / "bin").mkdir(parents=True)
    (repo / "venv" / "bin" / "python").write_text("")
    got = {c.name: c for c in cd.check_optional({"repo": str(repo)}, {}, tmp_path / "c.json", run=run,
                                                clone=tmp_path / "ct")}
    assert got["test runner"].status == "PASS"
    probe = [(cmd, cwd) for cmd, cwd in calls if "pytest" in " ".join(cmd)]
    assert probe and all(cwd == "/" for _cmd, cwd in probe), probe
    assert probe[0][0][0] == str(repo / "venv" / "bin" / "python")
    assert not any("-m" in cmd and "pytest" in cmd for cmd, _cwd in probe)


def _cron(lines):
    return lambda cmd, cwd=None, timeout=30: (0, "".join(f"{x}\n" for x in lines), "")


def test_nightly_passes_on_this_clones_night_launch_cron_line(tmp_path):
    clone = tmp_path / "ct"
    line = f"0 21 * * * {clone}/scripts/night_launch.sh --cron >/dev/null 2>&1"
    got = {c.name: c for c in cd.check_optional({"repo": str(tmp_path)}, {}, tmp_path / "c.json",
                                                run=_cron([line]), clone=clone)}
    assert got["nightly"].status == "PASS" and "0 21 * * *" in got["nightly"].text


def test_nightly_is_off_for_another_clones_or_a_commented_line(tmp_path):
    clone = tmp_path / "ct"
    lines = ["0 21 * * * /elsewhere/scripts/night_launch.sh --cron", f"# 0 21 * * * {clone}/scripts/night_launch.sh"]
    got = {c.name: c for c in cd.check_optional({"repo": str(tmp_path)}, {}, tmp_path / "c.json",
                                                run=_cron(lines), clone=clone)}
    assert got["nightly"].status == "OFF"


# CC56: the live next view ----------------------------------------------------------------------------------------

def test_next_json_is_off_without_the_cron_line_and_names_the_cc56_line(tmp_path):
    other = "*/10 * * * * python3 /elsewhere/scripts/command_center.py next-cache"  # another clone's line
    clone = tmp_path / "ct"
    got = cd.check_next(clone, tmp_path / "tracker", 1e9, run=_cron([other]))
    assert [(c.name, c.status) for c in got] == [("next.json", "OFF")]
    assert f"{clone}/scripts/command_center.py next-cache" in got[0].fix and "crontab -e" in got[0].fix


def test_next_json_off_fix_on_a_control_tower_install(tmp_path):
    clone = tmp_path / "ct"
    clone.mkdir()
    (clone / "VERSION").write_text("0.4.0\n")
    got = cd.check_next(clone, tmp_path / "tracker", 1e9, run=_cron([]))
    assert "install_schedule.py --apply" in got[0].fix


@pytest.mark.parametrize("age_min, status", [(None, "WARN"), (5, "PASS"), (31, "WARN")])
def test_next_json_freshness_with_the_cron_installed(tmp_path, age_min, status):
    clone, tracker, now = tmp_path / "ct", tmp_path / "tracker", 2e9
    tracker.mkdir()
    if age_min is not None:
        (tracker / "next.json").write_text("{}")
        os.utime(tracker / "next.json", (now - age_min * 60, now - age_min * 60))
    line = f"*/10 * * * * nice -n 10 /usr/bin/python3 {clone}/scripts/command_center.py next-cache >/dev/null 2>&1"
    got = cd.check_next(clone, tracker, now, run=_cron([line]))
    assert got[0].status == status
    assert status == "PASS" or "next-cache" in got[0].fix


def test_doctor_shows_the_next_json_line(setup):
    _rc, rows = checks(setup)
    assert by_name(rows, "next.json")["status"] in ("OFF", "PASS", "WARN")


# CC57: where, and the two planning commands ----------------------------------------------------------------------

def test_where_prints_the_config_and_its_paths(setup):
    got = subprocess.run([sys.executable, str(setup["ct"] / "scripts" / "command_center.py"), "where"],
                         capture_output=True, text=True, env=setup["env"], cwd=str(setup["ct"]), timeout=120)
    assert got.returncode == 0, got.stderr
    lines = dict(line.split(": ", 1) for line in got.stdout.splitlines())
    prompts = setup["proj"] / "Documentation" / "Prompts"
    assert lines == {"config": str(setup["tracker"] / "config.json"), "repo": str(setup["proj"]),
                     "prompts": str(prompts), "readme": str(prompts / "README.md"),
                     "project_guide": str(setup["proj"] / "CLAUDE.md")}


@pytest.mark.parametrize("name", ["new-prompt.md", "new-project.md"])
def test_the_planning_commands_follow_the_prompt_rules(name):
    text = (ROOT / ".claude" / "commands" / name).read_text()
    head = text.split("---", 2)[1]
    assert "model: fable" in head and "description:" in head
    for bit in ("`cc where`", "Paste:", "run /full/path", "issue:", "gh issue list", "gh issue create",
                "cc --board", "-- <files>", "audit --module", "depends_on", "needs_owner"):
        assert bit in text, (name, bit)
    assert "${CLAUDE_PROJECT_DIR}" not in text  # the command center's absolute path, from any session


def test_cc_command_lists_doctor_and_where():
    head = (ROOT / ".claude" / "commands" / "cc.md").read_text().split("---", 2)[1]
    assert "doctor" in head and "where" in head


# CC62 (#1424): the Coordinator checks, ported from Control Tower TW5 (``5f3b5d3``) ------------------------------

def _coord(tmp_path, conduct, cron=(), trusted=()):
    clone, home = tmp_path / "ct", tmp_path / "home"
    (clone / ".claude").mkdir(parents=True)
    (clone / ".claude" / "conductor-settings.json").write_text(json.dumps({"permissions": {"deny": ["x"]}}))
    home.mkdir()
    (home / ".claude.json").write_text(json.dumps(
        {"projects": {str(t): {"hasTrustDialogAccepted": True} for t in trusted}}))
    claude = Path(tempfile.mkdtemp(prefix="cc-claude-", dir="/dev/shm")) / "claude"  # /tmp is noexec
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    lines = [ln.format(clone=clone) for ln in cron]
    got = cd.check_coordinator({"conduct": conduct}, clone, home, run=_cron(lines), which=lambda n: str(claude))
    return {c.name: c for c in got}, clone, home


def test_coordinator_is_off_by_default_and_says_how_to_turn_it_on(tmp_path):
    got, clone, _ = _coord(tmp_path, {})
    assert got["conduct cron"].status == "OFF" and "docs/command-center.md" in got["conduct cron"].text
    assert "conduct on" in got["conduct cron"].text and "install_schedule" not in got["conduct cron"].text
    assert got["claude_bin"].status == "PASS" and got["conductor settings"].status == "PASS"
    assert got["approval page"].status == "OFF" and "cc-approvals.html" in got["approval page"].text
    assert "sync folder" not in got and "trusted folder" not in got
    assert all(c.status != "FAIL" for c in got.values())


def test_coordinator_cron_line_of_this_clone_passes_and_another_clone_does_not(tmp_path):
    mine = "*/2 * * * * env CC_CLAUDE_BIN=/c {clone}/../py {clone}/scripts/command_center.py conduct >> x 2>&1"
    got, clone, _ = _coord(tmp_path, {"enabled": True}, cron=[mine], trusted=[tmp_path])
    assert got["conduct cron"].status == "PASS" and "conduct is on" in got["conduct cron"].text
    assert got["trusted folder"].status == "WARN"  # a trusted parent does not count (live: "Workspace not trusted")
    got, clone, _ = _coord(tmp_path / "t", {}, cron=[mine], trusted=[tmp_path / "t" / "ct"])
    assert got["trusted folder"].status == "PASS"
    other = "*/2 * * * * python3 /elsewhere/scripts/command_center.py conduct"
    got, _, _ = _coord(tmp_path / "b", {}, cron=[other, "# " + mine])
    assert got["conduct cron"].status == "OFF"


def test_coordinator_passes_the_command_centers_own_flock_line(tmp_path):
    """The live line (docs/command-center.md, CC61): ``cd <clone> && … flock … scripts/command_center.py conduct``."""
    line = ("*/2 * * * * cd {clone} && CC_CLAUDE_BIN=/root/.local/bin/claude flock -n /run/lock/cc-conduct.lock "
            "/usr/bin/python3 scripts/command_center.py conduct >> /var/log/cc-conduct.log 2>&1")
    got, _, _ = _coord(tmp_path, {"enabled": True}, cron=[line])
    assert got["conduct cron"].status == "PASS"


def test_coordinator_missing_claude_or_settings_fail_once_the_cron_runs(tmp_path):
    line = "*/2 * * * * python3 {clone}/scripts/command_center.py conduct"
    got, clone, _ = _coord(tmp_path, {"claude_bin": str(tmp_path / "nope"), "settings": str(tmp_path / "gone.json")},
                           cron=[line])
    assert got["claude_bin"].status == "FAIL" and "command -v claude" in got["claude_bin"].fix
    assert got["conductor settings"].status == "FAIL" and "missing" in got["conductor settings"].text
    assert got["trusted folder"].status == "WARN" and f"cd {clone} && claude" in got["trusted folder"].fix
    got, _, _ = _coord(tmp_path / "b", {"claude_bin": str(tmp_path / "nope")})
    assert got["claude_bin"].status == "WARN"


def test_sync_folder_must_be_outside_dot_claude_and_writable(tmp_path):
    url = "https://claude.ai/artifact/abc"
    got, _, home = _coord(tmp_path, {"sync": {"enabled": True, "page_url": url, "dir": str(tmp_path / "s")}})
    assert got["approval page"].status == "PASS" and got["sync folder"].status == "PASS"
    assert got["trusted folder"].status == "WARN"
    got, _, home = _coord(tmp_path / "b", {"sync": {"page_url": url, "dir": str(tmp_path / "b/home/.claude/sync")}})
    assert got["sync folder"].status == "FAIL" and "inside ~/.claude" in got["sync folder"].text
    assert "sync is off" in got["approval page"].text
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        got, _, _ = _coord(tmp_path / "c", {"sync": {"page_url": url, "dir": str(ro / "x")}})
        assert got["sync folder"].status == ("PASS" if os.geteuid() == 0 else "FAIL")  # root writes anywhere
    finally:
        ro.chmod(0o700)
    got, _, _ = _coord(tmp_path / "d", {"sync": {"enabled": True}})
    assert got["approval page"].status == "WARN"
    got, _, _ = _coord(tmp_path / "e", {"sync": {"page_url": "http://x/y"}})
    assert got["approval page"].status == "WARN"


# CC76 (#1450): the desk (/master-admin/cc) is the only desk; the Artifact sync is off on purpose ---------------------

def _desk(tmp_path, board_age=None, files=()):
    """A desk folder: ``board.json`` ``board_age`` seconds old (None = none), ``files`` = ((name, age seconds), ...)."""
    d = tmp_path / "desk"
    (d / "inbox").mkdir(parents=True)
    now = time.time()
    if board_age is not None:
        (d / "board.json").write_text("{}")
        os.utime(d / "board.json", (now - board_age, now - board_age))
    for name, age in files:
        (d / "inbox" / name).write_text("{}")
        os.utime(d / "inbox" / name, (now - age, now - age))
    return {"desk": {"enabled": True, "dir": str(d)}}


def test_desk_board_age_fresh_passes_old_or_missing_fails(tmp_path):
    got, _, _ = _coord(tmp_path / "a", _desk(tmp_path / "a", board_age=60))
    assert got["desk board"].status == "PASS"
    got, _, _ = _coord(tmp_path / "b", _desk(tmp_path / "b", board_age=6 * 60))
    assert got["desk board"].status == "FAIL" and "6 min" in got["desk board"].text and got["desk board"].fix
    got, _, _ = _coord(tmp_path / "c", _desk(tmp_path / "c"))
    assert got["desk board"].status == "FAIL" and "no board.json" in got["desk board"].text


def test_desk_is_not_checked_when_off(tmp_path):
    got, _, _ = _coord(tmp_path, {})
    assert not any(n.startswith("desk ") for n in got)


def test_desk_inbox_file_older_than_10_minutes_warns_and_names_it(tmp_path):
    old = (("a1.json", 11 * 60), ("a2.done", 3600), ("a3.json.tmp", 3600), ("a4.json", 60))
    got, _, _ = _coord(tmp_path, _desk(tmp_path, board_age=10, files=old))
    c = got["desk inbox"]
    assert c.status == "WARN" and "a1.json" in c.text and "a4.json" not in c.text and "a2" not in c.text and c.fix
    got, _, _ = _coord(tmp_path / "b", _desk(tmp_path / "b", board_age=10, files=(("a4.json", 60),)))
    assert got["desk inbox"].status == "PASS"


def test_desk_inbox_missing_warns(tmp_path):
    conduct = _desk(tmp_path, board_age=10)
    (tmp_path / "desk" / "inbox").rmdir()
    got, _, _ = _coord(tmp_path, conduct)
    assert got["desk inbox"].status == "WARN" and "no inbox" in got["desk inbox"].text


def test_desk_bad_file_from_the_last_24_hours_warns(tmp_path):
    got, _, _ = _coord(tmp_path, _desk(tmp_path, board_age=10, files=(("b1.bad", 3600), ("b2.bad", 25 * 3600))))
    c = got["desk bad presses"]
    assert c.status == "WARN" and "b1.bad" in c.text and "b2.bad" not in c.text and c.fix
    got, _, _ = _coord(tmp_path / "b", _desk(tmp_path / "b", board_age=10, files=(("b2.bad", 25 * 3600),)))
    assert got["desk bad presses"].status == "PASS"


def test_sync_off_on_purpose_passes_with_its_date(tmp_path):
    sync = {"enabled": False, "off_since": "2026-12-04", "page_url": "https://claude.ai/artifact/abc",
            "dir": str(tmp_path / "s")}
    got, _, _ = _coord(tmp_path, {"sync": sync})
    c = got["approval page"]
    assert c.status == "PASS" and "off on purpose since 2026-12-04" in c.text and "enabled" in c.text
    assert "sync folder" not in got
    got, _, _ = _coord(tmp_path / "b", {"sync": {k: v for k, v in sync.items() if k != "page_url"}})
    assert got["approval page"].status == "PASS" and "off on purpose" in got["approval page"].text


# CC65: hand sessions outside tmux (a fake process tree: {pid: (ppid, comm)})
TREE = {1: (0, "systemd"), 1173: (1, "sshd"), 10: (1173, "sshd-session"), 11: (10, "sshd-session"), 12: (11, "bash"),
        13: (12, "claude"), 20: (1, "tmux: server"), 21: (20, "bash"), 22: (21, "claude"), 30: (1, "claude"),
        31: (30, "2.1.332"), 32: (31, "2.1.332")}


def test_a_hand_session_over_ssh_outside_tmux_warns_with_the_tmux_fix():
    (c,) = cd.check_hand_sessions(TREE, which=lambda n: "/usr/bin/tmux")
    assert (c.section, c.name, c.status) == ("Sessions", "hand session pid 13", "WARN")  # not 22 (tmux), 30, 32 (bg)
    assert c.fix == ("start hand sessions in tmux: `tmux new -s <name>`, then `claude`; after a disconnect, "
                     "`tmux attach -t <name>`")
    (c,) = cd.check_hand_sessions(TREE, which=lambda n: None)
    assert c.fix.startswith("install tmux first (`dnf install -y tmux`), then start hand sessions in tmux")


def test_no_hand_session_outside_tmux_passes():
    tree = {k: v for k, v in TREE.items() if k != 13}
    (c,) = cd.check_hand_sessions(tree, which=lambda n: None)
    assert (c.status, c.name) == ("PASS", "hand sessions")


# CC98 (#1507): earlyoom, the server's last line against running out of memory
@pytest.mark.parametrize("which, active, status, fix", [
    ("/usr/bin/earlyoom", (0, "active\n", ""), "PASS", ""),
    ("/usr/bin/earlyoom", (3, "inactive\n", ""), "WARN", "systemctl enable --now earlyoom"),
    ("/usr/bin/earlyoom", (127, "", "systemctl: not found"), "WARN", "systemctl enable --now earlyoom"),
    (None, (4, "inactive\n", ""), "OFF", ""),
])
def test_earlyoom_line(which, active, status, fix):
    (c,) = cd.check_earlyoom(which=lambda n: which, run=lambda cmd, **k: active)
    assert (c.section, c.name, c.status, c.fix) == ("Server", "earlyoom", status, fix)


# CC94 (#1503): the conductor sessions' hooks run ---------------------------------------------------------------------

T0 = 1796262361.0  # the session's last start (the conductor's `stage_at`)
SID = "7c4c40c4-0000-4000-8000-000000000001"
TRANSCRIPTS, TRACKED = "hooks: conductor transcripts", "hooks: conductor tracker files"


def _hook_row(code, after=5.0, stderr="Failed with non-blocking status code: /bin/sh: line 1: uv: command not found"):
    at = datetime.fromtimestamp(T0 + after, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"type": "attachment", "timestamp": at,
            "attachment": {"type": "hook_non_blocking_error", "exitCode": code, "stderr": stderr}}


def _transcript(tmp_path, folder, sid, rows):
    path = tmp_path / "home" / ".claude" / "projects" / folder / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _hooks(tmp_path, rows, tracked=True, agent=None, rc=0, sessions=None):
    """The checks by name, for conductor session ``SID`` with ``rows`` as its transcript; no ``claude`` runs."""
    _transcript(tmp_path, "-opt-x", SID, rows)
    tracker = tmp_path / "tracker"
    tracker.mkdir()
    if sessions is None:
        sessions = {"ops/CC93": {"sid": SID, "stage_at": T0}}
    (tracker / "conductor.json").write_text(json.dumps({"sessions": sessions}))
    if tracked:
        (tracker / f"{SID}.json").write_text(json.dumps({"session_id": SID}))
    agents = [{"sessionId": SID, "pid": 5, "startedAt": T0 * 1000, **(agent or {})}]
    calls = []

    def run(cmd, cwd=None, timeout=60):
        calls.append(cmd)
        return (0, json.dumps(agents), "") if rc == 0 else (rc, "", "boom")

    got = cd.check_conductor_hooks({}, tmp_path / "home", tracker, T0 + 3600, run=run, which=lambda n: "/x/claude")
    return {c.name: c for c in got}, calls


def test_a_conductor_transcript_with_exit_127_fails_and_names_the_program(tmp_path):
    got, _ = _hooks(tmp_path, [_hook_row(127), _hook_row(127, after=6)])
    c = got[TRANSCRIPTS]
    assert (c.section, c.status) == ("Hooks", "FAIL")
    assert "ops/CC93 7c4c40c4: 2 hook run(s) exited 127, `uv` was not found" in c.text
    assert "Retry" in c.fix and "never stop the daemon" in c.fix


def test_a_clean_conductor_transcript_passes_and_names_the_session(tmp_path):
    got, _ = _hooks(tmp_path, [{"type": "user", "message": {"content": "uv: command not found"}}, _hook_row(1)])
    assert got[TRANSCRIPTS].status == "PASS" and "ops/CC93 7c4c40c4" in got[TRANSCRIPTS].text
    assert got[TRACKED].status == "PASS"


def test_conductor_resumed_copys_old_127_rows_do_not_count(tmp_path):
    got, _ = _hooks(tmp_path, [_hook_row(127, after=-600)])
    assert got[TRANSCRIPTS].status == "PASS"


def test_conductor_transcript_in_two_project_folders_is_read_whole(tmp_path):
    """EnterWorktree moves a session's transcript to its worktree's project folder."""
    _transcript(tmp_path, "-a-first", SID, [])
    _transcript(tmp_path, "-z-last", SID, [])
    got, _ = _hooks(tmp_path, [_hook_row(127)])
    assert got[TRANSCRIPTS].status == "FAIL"


def test_a_failing_conductor_session_does_not_hide_the_clean_ones(tmp_path):
    ok = "305fbb1e-0000-4000-8000-000000000002"
    _transcript(tmp_path, "-ok", ok, [{}])
    got, _ = _hooks(tmp_path, [_hook_row(127)], sessions={"ops/CC93": {"sid": SID, "stage_at": T0},
                                                          "ops/CC95": {"sid": ok, "stage_at": T0}})
    assert got[TRANSCRIPTS].status == "FAIL" and "clean: ops/CC95 305fbb1e" in got[TRANSCRIPTS].text


def test_a_live_conductor_session_without_a_tracker_file_fails(tmp_path):
    got, _ = _hooks(tmp_path, [], tracked=False)
    assert got[TRACKED].status == "FAIL" and "ops/CC93 7c4c40c4" in got[TRACKED].text and got[TRACKED].fix


@pytest.mark.parametrize("agent", [{"pid": None, "state": "blocked"}, {"startedAt": (T0 + 3590) * 1000}])
def test_an_ended_or_just_started_conductor_session_needs_no_tracker_file(tmp_path, agent):
    got, _ = _hooks(tmp_path, [], tracked=False, agent=agent)
    assert got[TRACKED].status == "PASS"


def test_conductor_hooks_warn_when_the_agents_list_cannot_be_read(tmp_path):
    got, _ = _hooks(tmp_path, [], rc=1)
    assert got[TRACKED].status == "WARN" and "boom" in got[TRACKED].text and got[TRACKED].fix


def test_no_conductor_session_is_off_and_runs_no_claude(tmp_path):
    got, calls = _hooks(tmp_path, [], sessions={})
    assert [c.status for c in got.values()] == ["OFF"] and not calls


def test_no_conductor_transcript_at_all_warns_instead_of_passing(tmp_path):
    got, _ = _hooks(tmp_path, [], sessions={"ops/X1": {"sid": "ffffffff-0000-4000-8000-000000000003", "stage_at": T0}})
    assert got[TRANSCRIPTS].status == "WARN" and got[TRANSCRIPTS].fix


def test_doctor_shows_the_conductor_hooks_line_under_one_hooks_header(setup):
    _rc, out = doctor(setup)
    assert f"OFF   {TRANSCRIPTS}" in out and out.count("== Hooks") == 1, out
