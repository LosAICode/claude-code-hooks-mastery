"""CC80 (#1456): the test-scratch janitor removes only finished test scratch under /var/tmp (/tmp is the same disk).

On 2026-11-29 /var/tmp (12 GB) hit 99% and every sandbox run died in initdb. These tests run in tmp roots with fake
ages, fake live holders (``busy``) and fake prompt statuses; nothing touches the real /var/tmp.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import test_scratch_janitor as tj  # noqa: E402

NOW = time.time()
DAY = 86400


def mk(root, rel, age_days, size=10):
    p = root / rel
    p.mkdir(parents=True)
    (p / "f").write_bytes(b"x" * size)
    t = NOW - age_days * DAY
    os.utime(p, (t, t))
    return p


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "vt"
    r.mkdir()
    monkeypatch.setattr(tj, "ROOTS", (str(r),))
    return r


def plan(root, busy=(), prompts=(), wave_held=False):
    return {Path(r["path"]).name: r for r in tj.plan(str(root), NOW, set(busy), list(prompts), wave_held)}


def test_a_passed_run_dir_goes_and_a_failed_one_stays_inside_its_2_days(root):
    """run_tests.py removes a PASS file's ngrt-* at once; what is left is a failure, kept 2 days as evidence."""
    old = mk(root, "ngrt-old", 3)
    young = mk(root, "ngrt-young", 1)
    rows = plan(root)
    assert rows["ngrt-old"]["action"] == "remove"
    assert rows["ngrt-young"]["action"] == "keep"
    tj.apply(list(rows.values()), say=lambda m: None)
    assert not old.exists() and young.exists()


def test_pytest_basetemps_go_unless_current_in_use_or_fresh(root):
    mk(root, "pytest-of-root/pytest-1", 3)
    mk(root, "pytest-of-root/pytest-2", 0.5)
    mk(root, "pytest-of-root/pytest-3", 0.5)
    mk(root, "pytest-of-root/pytest-4", 0.01)  # under an hour: a run may be starting in it
    cur = mk(root, "pytest-of-root/pytest-5", 0.5)
    (root / "pytest-of-root" / "pytest-current").symlink_to(cur)
    rows = plan(root, busy={str(root / "pytest-of-root" / "pytest-3" / "f")})
    assert rows["pytest-1"]["action"] == "remove"
    assert rows["pytest-2"]["action"] == "remove"
    assert rows["pytest-3"]["action"] == "keep" and "open in it" in rows["pytest-3"]["why"]
    assert rows["pytest-4"]["action"] == "keep"
    assert rows["pytest-5"]["action"] == "keep" and "current" in rows["pytest-5"]["why"]
    assert "pytest-current" not in rows


def test_a_dir_in_use_is_kept_even_when_old(root):
    mk(root, "ngrt-old", 5)
    assert plan(root, busy={str(root / "ngrt-old")})["ngrt-old"]["action"] == "keep"


def test_sbx_copy_of_a_done_prompt_goes_even_when_named_and_young(root):
    mk(root, "sbx-ops-CC9-1", 0.2)
    prompts = [("Ops", "CC9", "done", f"--keep-root {root}/sbx-ops-CC9-1")]
    assert plan(root, prompts=prompts)["sbx-ops-CC9-1"]["action"] == "remove"


def test_sbx_keep_root_copy_an_open_prompt_names_is_kept_when_old(root):
    mk(root, "sbx-ops-CC9-1", 9)
    mk(root, "sbx-ops-CC9-2", 9)
    prompts = [("Ops", "CC9", "on-main", f"rerun with --keep-root {root}/sbx-ops-CC9-1 tomorrow")]
    rows = plan(root, prompts=prompts)
    assert rows["sbx-ops-CC9-1"]["action"] == "keep" and "ops/CC9" in rows["sbx-ops-CC9-1"]["why"]
    assert rows["sbx-ops-CC9-2"]["action"] == "remove"


def test_sbx_copy_while_a_sandbox_runs_or_in_use_or_young_is_kept(root):
    mk(root, "sbx-ops-CC9-1", 0.5)
    mk(root, "sbx-ops-CC9-2", 5)
    mk(root, "sbx-ops-CC9-3", 5)
    prompts = [("Ops", "CC9", "running", "")]
    rows = plan(root, prompts=prompts, busy={str(root / "sbx-ops-CC9-3" / "f")})
    assert rows["sbx-ops-CC9-1"]["action"] == "keep"
    assert rows["sbx-ops-CC9-2"]["action"] == "remove"
    assert rows["sbx-ops-CC9-3"]["action"] == "keep"
    held = plan(root, prompts=prompts, wave_held=True)
    assert held["sbx-ops-CC9-2"]["action"] == "keep" and "lock" in held["sbx-ops-CC9-2"]["why"]


def test_sbx_name_matches_the_longest_prompt_id(root):
    mk(root, "sbx-engine-EC2-leads-1", 0.2)
    prompts = [("Engine", "EC2", "running", ""), ("Engine", "EC2-leads", "done", "")]
    assert plan(root, prompts=prompts)["sbx-engine-EC2-leads-1"]["action"] == "remove"


def test_preview_archives_go_after_7_days(root):
    mk(root, "a-pv-before.archive", 8)
    mk(root, "a-pv-after.archive", 3)
    rows = plan(root)
    assert rows["a-pv-before.archive"]["action"] == "remove"
    assert rows["a-pv-after.archive"]["action"] == "keep"


def test_anything_else_is_never_touched(root):
    for name in ("cc24", "a14t", "user-upload", "pytest-notes"):
        mk(root, name, 30)
    assert plan(root) == {}


def test_a_symlinked_entry_is_never_followed(root, tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep").write_text("1")
    os.utime(target, (NOW - 9 * DAY, NOW - 9 * DAY))
    (root / "ngrt-link").symlink_to(target)
    assert plan(root) == {}
    assert (target / "keep").exists()


def test_apply_refuses_a_path_outside_the_scratch_roots(root, tmp_path):
    out = mk(tmp_path, "ngrt-outside", 9)
    said = []
    freed = tj.apply([{"path": str(out), "kind": "run temp dir", "action": "remove", "why": "x"}], say=said.append)
    assert freed == 0 and out.exists()
    assert any("REFUSED" in s for s in said)


def test_plan_refuses_a_root_outside_tmp(monkeypatch):
    monkeypatch.setattr(tj, "ROOTS", ("/var/tmp", "/tmp"))
    with pytest.raises(SystemExit):
        tj.plan("/opt", NOW, set(), [], False)


def test_dry_run_is_the_default_and_removes_nothing(root, monkeypatch, capsys):
    old = mk(root, "ngrt-old", 3)
    monkeypatch.setattr(tj, "load_prompts", lambda: [])
    monkeypatch.setattr(tj.pcl, "busy_paths", lambda: set())
    assert tj.main(["--root", str(root)]) == 0
    assert old.exists()
    assert "REMOVE" in capsys.readouterr().out
    assert tj.main(["--root", str(root), "--apply"]) == 0
    assert not old.exists()


def test_a_worktree_sbx_copy_goes_through_git_and_one_with_tracked_edits_stays(root, tmp_path):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@neurogen.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@neurogen.invalid"}
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, env=env)
    (repo / "a.txt").write_text("1")
    subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "a"], check=True, env=env)
    for n in ("1", "2"):
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(root / f"sbx-ops-CC9-{n}")],
                       check=True, env=env)
    (root / "sbx-ops-CC9-2" / "a.txt").write_text("edited")
    rows = list(plan(root, prompts=[("Ops", "CC9", "done", "")]).values())
    tj.apply(rows, say=lambda m: None)
    assert not (root / "sbx-ops-CC9-1").exists()
    assert "sbx-ops-CC9-1" not in subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True,
                                                 text=True).stdout
    assert (root / "sbx-ops-CC9-2" / "a.txt").read_text() == "edited"


def test_day_old_session_feeds_go_on_apply_stay_on_dry_run_and_fresh_ones_stay(root, monkeypatch, capsys):
    """CC138: the janitor prunes session feeds (``cc watch``) not written for a day; dry run only reports them."""
    monkeypatch.setattr(tj, "load_prompts", lambda: [])
    monkeypatch.setattr(tj.pcl, "busy_paths", lambda: set())
    watch = Path(os.environ["CC_WATCH_DIR"])
    old, fresh = watch / "aaaa1111.json", watch / "bbbb2222.json"
    old.write_text("{}")
    fresh.write_text("{}")
    os.utime(old, (NOW - 2 * DAY, NOW - 2 * DAY))
    res = tj.run(False, str(root))
    assert old.exists() and fresh.exists()
    assert [(r["path"], r["action"]) for r in res["rows"] if r["kind"] == "session feed"] == [(str(old), "remove")]
    assert "REMOVE (dry run) session feed" in capsys.readouterr().out
    res = tj.run(True, str(root))
    assert not old.exists() and fresh.exists()
    assert [(r["path"], r["action"]) for r in res["rows"] if r["kind"] == "session feed"] == [(str(old), "remove")]
    assert "REMOVE session feed" in capsys.readouterr().out


def test_a_feed_prune_error_never_fails_the_janitor(root, monkeypatch):
    monkeypatch.setattr(tj, "load_prompts", lambda: [])
    monkeypatch.setattr(tj.pcl, "busy_paths", lambda: set())
    import session_feed

    def boom(**kw):
        raise RuntimeError("feed dir unreadable")
    monkeypatch.setattr(session_feed, "prune", boom)
    assert tj.run(True, str(root))["rows"] == []


def test_disk_use_reports_percent_and_free(root):
    use = tj.disk_use(str(root))
    assert 0 <= use["used_pct"] <= 100 and use["free_gb"] >= 0
