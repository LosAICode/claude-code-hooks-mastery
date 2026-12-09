import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".claude" / "hooks" / "utils"))
sys.path.insert(0, str(ROOT / "scripts"))


# Every test runs in one known zone: the one the run was started with (``TZ=America/New_York pytest …``), else UTC
# (CC11: at 01:02 EST, the repeated DST hour, three deploy-run tests failed on an unchanged main). Set at import, so
# the test modules' own module-level times (``NOW_DT``) are read in it too.
os.environ["TZ"] = os.environ.get("TZ") or "UTC"
time.tzset()
PINNED_TZ = os.environ["TZ"]


@pytest.fixture(autouse=True)
def no_auto_comment(monkeypatch):
    """CC29 Do 7: ``set`` posts an issue comment on on-main/deployed/done; no test posts to GitHub unless it asks."""
    monkeypatch.setenv("CC_AUTO_COMMENT", "0")


@pytest.fixture(autouse=True)
def no_real_claude(monkeypatch):
    """CC72: a conductor session's env names the real ``claude`` (``CC_CLAUDE_BIN``, from the cron line), and
    ``conduct`` prefers it over PATH; no test launches the real one, so the tests' fake ``claude`` on PATH wins.
    CC65: the session also inherits ``CC_CONDUCTOR``/``CC_CONDUCTOR_PROMPT`` (``cc ask`` reads them) and adopt's
    ``CC_SS_BIN``; no test sees them unless it sets them."""
    for k in ("CC_CLAUDE_BIN", "CC_CONDUCTOR", "CC_CONDUCTOR_PROMPT", "CC_SS_BIN", "CLAUDE_JOB_DIR"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture(autouse=True)
def host_is_server(monkeypatch, tmp_path):
    """CC110: no test reads the box's real ``/etc/neurogen-host`` (on a laptop every production-only command would
    refuse); a missing marker = server, as on production. A test that wants a laptop writes its own marker."""
    monkeypatch.setenv("NEUROGEN_HOST_FILE", str(tmp_path / "no-neurogen-host"))


@pytest.fixture(autouse=True)
def no_next_cache(monkeypatch):
    """CC56: commands rewrite next.json and push owner changes; no test does unless it asks (CC_NEXT_CACHE=1)."""
    monkeypatch.setenv("CC_NEXT_CACHE", "0")


@pytest.fixture(autouse=True)
def no_real_transcripts(tmp_path_factory, monkeypatch):
    """CC42: owner quotes are checked against the calling session's transcript. A test run from inside a Claude
    session would otherwise read that session's real transcript (its pid is an ancestor); no test does unless it
    points CLAUDE_PROJECTS_DIR at its own."""
    monkeypatch.setenv("CLAUDE_PROJECTS_DIR", str(tmp_path_factory.mktemp("no-projects")))



@pytest.fixture(autouse=True)
def no_real_handoffs(tmp_path_factory, monkeypatch):
    """CC50: SessionEnd/PreCompact write a handoff draft; a test that runs those hooks writes it to a tmp dir, never
    to the repo's reports/handoffs/ (the suite left abcd1234.md there)."""
    monkeypatch.setenv("HANDOFF_DIR", str(tmp_path_factory.mktemp("handoffs")))


@pytest.fixture(autouse=True)
def no_live_watch_dir(tmp_path_factory, monkeypatch):
    """CC138: the PostToolUse/Stop hooks write a session feed; no test writes the live desk's watch/ folder."""
    monkeypatch.setenv("CC_WATCH_DIR", str(tmp_path_factory.mktemp("watch")))


@pytest.fixture(autouse=True)
def no_landing_cache(monkeypatch):
    """CC32: no test reads or writes the real landing cache; test_command_center_cc32 points it at a tmp file."""
    import prompt_deploy as pd
    monkeypatch.setenv("CC_LANDING_CACHE", "off")
    pd._CACHES.clear()
    yield
    pd._CACHES.clear()


@pytest.fixture(autouse=True)
def pinned_tz():
    """Back to the pinned zone after a test that switched it (``use_tz``)."""
    old = PINNED_TZ
    yield
    os.environ["TZ"] = old
    time.tzset()


def use_tz(monkeypatch, name: str) -> None:
    """Switch this test (and the processes it starts) to ``name``; the pin restores the zone after it."""
    monkeypatch.setenv("TZ", name)
    time.tzset()


@pytest.fixture
def tracker_env(tmp_path, monkeypatch):
    """A private tracker dir + config for one test."""
    d = tmp_path / "tracker"
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(d))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "config.json"))
    return d


def write_config(tmp_path: Path, cfg: dict) -> None:
    (tmp_path / "config.json").write_text(json.dumps(cfg))


def git(repo: Path, *args: str, env: dict | None = None) -> str:
    full_env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", **(env or {})}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env=full_env).stdout.strip()


def commit_file(repo: Path, rel: str, text: str, msg: str, when: str | None = None) -> str:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    git(repo, "add", rel)
    env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else None
    git(repo, "commit", "-q", "-m", msg, env=env)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit_file(r, "README.md", "x", "init", when="2020-01-01T00:00:00")
    commit_file(r, "docs/Board.md", "board v1", "board v1", when="2020-01-01T00:00:01")
    return r


@pytest.fixture
def proj(tmp_path):
    """A prompts tree: a root with module folders plus two legacy folders (shared by the prompt tests)."""
    root = tmp_path / "proj"
    for rel, text in {
        "docs/Prompts/funnels/Funnels-00-README.md": "# index\n",
        "docs/Prompts/funnels/Funnels-B12-3-Step-Analytics-CSV.md": "---\nstatus: on-main\norder: 9c\n---\n# B12-3: per-step conversions\n",
        "docs/Prompts/funnels/Funnels-B4-Publish-Wiring-Guarantee-Sent - 10-28.md": "# B4 publish wiring\n",
        "docs/Prompts/history/History-H8b-Paid-Paths-Without-Rows.md": "# H8b\n",
        "docs/Prompts/README.md": "board\n",
        "docs/Prompts/_moved.json": "{}",
        "docs/Prompts/_batches/2026-10-26-00-README.md": "# batch\n",
        "docs/Old-2026-10-26/01-Sock-PDF-Security-Land.md": "# Sock\n",
        "docs/Old-2026-10-27/F3-Planner-Cap.md": "# F3\n",
        "docs/Old-2026-10-27/Comms-3-Dialer-Walk.md": "# Comms 3\n",
        "docs/Old-2026-10-28/Websites-List-Server-Time.md": "# Websites list\n",
        "docs/Old-2026-10-28/Security-Audit-00-README.md": "# sec index\n",
        "docs/Old-2026-10-28/History-H8b-Paid-Paths-Without-Rows.md": "# OLD COPY\n",
        "docs/Old-2026-10-28/Uddd2-05-Booking-Add-Step.md": "# odd\n",
        "docs/Old-2026-10-26/02-Org-Roles-P2-Finish.md": "# org roles\n",
    }.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


def cfg(root):
    """A tracker config whose prompts block points at that tree."""
    return {"prompts": {"repo": str(root), "root": "docs/Prompts", "legacy_globs": ["docs/Old-*"],
                        "module_aliases": {"Sock": "security", "F3": "engine", "Security-Audit": "security", "Org-Roles": "org-roles",
                                           "Uddd2": "misc"}}}


@pytest.fixture(autouse=True)
def private_slot_locks(tmp_path_factory, monkeypatch):
    """CCLOAD: no test takes (or waits on) the box's real slot locks in /run/lock."""
    d = tmp_path_factory.mktemp("slot-locks")
    monkeypatch.setenv("NEUROGEN_SLOT_LOCK_DIR", str(d))
    (d / "meminfo").write_text("MemAvailable: 4194304 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")
    monkeypatch.setenv("NEUROGEN_SLOT_MEMINFO", str(d / "meminfo"))  # the morning swap line reads no real box
    monkeypatch.setenv("NEUROGEN_SLOT_PSI", str(d / "no-psi"))
    monkeypatch.delenv("NEUROGEN_SLOT_HELD", raising=False)
