# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC32: `/cc` answers in seconds. A disk cache of what can't change (where a landed sha landed, what a rebased sha
became, a commit's files), dropped whole when main is rewritten; never a "not landed" answer; and a view-scoped
restart plan (open requests + on-main prompts) whose Needs-you lines match the full plan's."""
import json

import pytest

import command_center as cc
import prompt_center as pc
import prompt_deploy as pd
import prompt_plan as pp
from conftest import commit_file, git
from test_command_center_cc9 import box, fakebin, write_prompt  # noqa: F401  (box, fakebin: fixtures)


@pytest.fixture
def cache_file(tmp_path, monkeypatch):
    path = tmp_path / "cache" / "landing.json"
    monkeypatch.setenv("CC_LANDING_CACHE", str(path))
    pd._CACHES.clear()
    yield path
    pd._CACHES.clear()


def new_run():
    """What a fresh process sees: flush this one's cache, forget it."""
    for c in list(pd._CACHES.values()):
        c.save()
    pd._CACHES.clear()


def counting(monkeypatch, cls=pd.History):
    calls = []
    real = cls._git

    def spy(self, *args):
        calls.append(args)
        return real(self, *args)
    monkeypatch.setattr(cls, "_git", spy)
    return calls


@pytest.fixture
def line(tmp_path):
    """main: init → a; a branch b merged with --no-ff; an unmerged branch c."""
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit_file(r, "README.md", "x", "init", when="2026-10-30T08:00:00")
    a = commit_file(r, "modules/a.py", "a", "a", when="2026-10-30T09:00:00")
    git(r, "switch", "-q", "-c", "feat")
    b = commit_file(r, "modules/b.py", "b", "b", when="2026-10-30T10:00:00")
    git(r, "switch", "-q", "main")
    git(r, "merge", "-q", "--no-ff", "-m", "merge feat", "feat")
    git(r, "switch", "-q", "-c", "open")
    c = commit_file(r, "modules/c.py", "c", "c", when="2026-10-30T11:00:00")
    git(r, "switch", "-q", "main")
    return r, {"a": a, "b": b, "c": c}


def hist(r):
    return pd.History(str(r), cache=pd.open_cache())


# --- 1. landing --------------------------------------------------------------------------------------------------

def test_a_second_landing_for_the_same_sha_makes_no_git_call(line, cache_file, monkeypatch):
    r, s = line
    first = {k: hist(r).landing(s[k][:9]) for k in ("a", "b")}
    assert all(got is not None for got, _ in first.values())
    new_run()
    assert cache_file.is_file()
    h = hist(r)
    calls = counting(monkeypatch)
    assert {k: h.landing(s[k][:9]) for k in ("a", "b")} == first
    assert calls == []


def test_not_landed_is_never_cached_and_reads_landed_once_merged(line, cache_file):
    r, s = line
    got, why = hist(r).landing(s["c"][:9])
    assert got is None and why.endswith("not on main")
    new_run()
    assert s["c"][:9] not in cache_file.read_text() and s["c"] not in cache_file.read_text()
    git(r, "merge", "-q", "--no-ff", "-m", "merge open", "open")
    got, why = hist(r).landing(s["c"][:9])
    assert why is None and got["sha"] == s["c"]


def test_a_rewritten_main_drops_the_cache(line, cache_file):
    r, s = line
    assert hist(r).landing(s["b"][:9])[0] is not None
    new_run()
    git(r, "reset", "-q", "--hard", s["a"])
    commit_file(r, "modules/d.py", "d", "d", when="2026-10-30T12:00:00")
    got, why = hist(r).landing(s["b"][:9])
    assert got is None and why.endswith("not on main")  # git's answer, not the cached "landed"
    new_run()
    sec = json.loads(cache_file.read_text())["repos"][str(r)]
    assert s["b"][:9] not in sec["landing"]


@pytest.mark.parametrize("text", ["not json{", "[]", json.dumps({"repos": {"x": 1}})])
def test_an_unreadable_cache_is_an_empty_one(line, cache_file, text):
    r, s = line
    cache_file.parent.mkdir(parents=True)
    cache_file.write_text(text)
    got, why = hist(r).landing(s["a"][:9])
    assert why is None and got["sha"] == s["a"]
    new_run()
    assert s["a"][:9] in json.loads(cache_file.read_text())["repos"][str(r)]["landing"]


def test_off_means_no_file(line, tmp_path, monkeypatch):
    monkeypatch.setenv("CC_LANDING_CACHE", "off")
    pd._CACHES.clear()
    r, s = line
    assert pd.open_cache() is None
    assert hist(r).landing(s["a"][:9])[0] is not None


def test_another_repos_hit_is_cached_in_its_own_section(line, tmp_path, cache_file, monkeypatch):
    r, s = line
    o = tmp_path / "hooks"
    o.mkdir()
    git(o, "init", "-q", "-b", "main")
    h1 = commit_file(o, "scripts/x.py", "x", "hooks x", when="2026-10-30T09:30:00")

    def make():
        other = pd.History(str(o), name="hooks", live_at_merge=True, cache=pd.open_cache())
        return pd.History(str(r), others=[other], cache=pd.open_cache())
    got, why = make().landing(h1[:9])
    assert why is None and got["repo"] == "hooks" and got["live_at_merge"] is True
    new_run()
    h = make()
    calls = counting(monkeypatch)
    assert h.landing(h1[:9]) == (got, None)
    assert calls == []  # not even the primary repo's "not in this repo" rev-parse


# --- 2. resolve --------------------------------------------------------------------------------------------------

def test_a_found_resolve_is_cached_and_a_none_is_not(line, cache_file, monkeypatch):
    r, s = line
    git(r, "switch", "-q", "-c", "re")
    old = commit_file(r, "modules/e.py", "e", "e", when="2026-10-30T12:00:00")
    lone = commit_file(r, "modules/f.py", "f", "f", when="2026-10-30T12:30:00")
    git(r, "switch", "-q", "main")
    git(r, "cherry-pick", old)
    new = git(r, "rev-parse", "HEAD")
    h = hist(r)
    assert h.resolve(old[:9]) == new
    assert h.resolve(lone[:9]) is None
    new_run()
    h = hist(r)
    calls = counting(monkeypatch)
    assert h.resolve(old[:9]) == new
    assert h.short(old[:9]) == old[:9]
    assert calls == []
    assert h.resolve(lone[:9]) is None
    assert calls  # asked git again


# --- 3. the full plan, cold and warm -----------------------------------------------------------------------------

def plan_of(view):
    umap = pd.load_map(view.spec)
    return pp.deploy_plan(view.prompts, umap, pd.history_for(view.spec), repo=str(view.spec["repo"]))


def test_the_full_plan_is_the_same_cold_and_warm(box, cache_file, monkeypatch):
    view = cc.View(cc.load_config(), 0)
    cold = plan_of(view)
    new_run()
    calls = counting(monkeypatch)
    warm = plan_of(view)
    assert warm == cold and cold["prompts"]
    assert not [c for c in calls if c[0] in ("rev-parse", "diff", "show", "rev-list", "merge-base")]


# --- 4. the view plans only what it shows ------------------------------------------------------------------------

def test_check_only_skips_prompts_outside_the_scope(box, cache_file):
    view = cc.View(cc.load_config(), 0)
    umap = pd.load_map(view.spec)
    a1 = next(p.rel for p in view.prompts if p.id == "A1")
    out = pd.check(view.prompts, umap, pd.history_for(view.spec), only={a1})
    assert [e["rel"] for e in out] == [a1]


def test_the_views_restart_plan_matches_the_full_plan(box, cache_file, monkeypatch):
    r = box
    tpl = git(r, "log", "-1", "--format=%H", "--", "modules/templates/a.html")
    write_prompt(r, "agents/Agents-A3-X.md", {"id": "A3", "status": "deployed", "commit": f"\"{tpl[:9]}\""})
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "a3")
    view = cc.View(cc.load_config(), 0)
    reqs = [{"id": "r1", "prompt": "agents/A1", "ts": "2026-10-30T12:00:00", "session": "s1", "state": "open"}]
    seen = []
    real = pd.check

    def spy(prompts, umap, history, only=None):
        seen.append(only)
        return real(prompts, umap, history, only=only)
    monkeypatch.setattr(pd, "check", spy)
    item = cc.restart_plan_item(view, reqs)
    rels = {p.id: p.rel for p in view.prompts}
    assert seen == [{rels["A1"], rels["A2"]}]  # requested + on-main; the deployed A3 is not planned
    monkeypatch.setattr(pd, "check", real)
    m = pp.merged_plan(reqs, plan_of(view))
    assert item["units"] == m["units"] and item["ref"] == ", ".join(m["prompts"])
    assert len(item["proofs"]) == len(m["proofs"])
    full_detail = " · ".join(x for x in (
        f"1 request → {', '.join(cc.short_unit(u, pd.load_map(view.spec)) for u in m['units']) or 'nothing to restart'}",
        m["also_ships"] and "also ships: " + ", ".join(cc.short_unit(u, pd.load_map(view.spec)) for u in m["also_ships"]),
        m["no_restart"] and "no restart for " + ", ".join(m["no_restart"]),
        *(f"guard first: {g['name']}" for g in m["guards"])) if x)
    assert item["detail"] == full_detail


# --- 5. next: a commit's files once ------------------------------------------------------------------------------

def test_touched_reads_a_commits_files_once(line, cache_file, monkeypatch):
    r, s = line
    root = r / "docs/Prompts/ops"
    root.mkdir(parents=True)
    (root / "Ops-T1-X.md").write_text(f"---\nid: T1\nstatus: on-branch\ncommit: \"{s['b'][:9]}\"\n---\n# x\n")
    cfg = {"prompts": {"repo": str(r), "root": "docs/Prompts"}}
    prompt = next(q for q in pc.scan(cfg) if q.id == "T1")
    calls = []
    real = pp._git

    def spy(repo, *args):
        calls.append(args)
        return real(repo, *args)
    monkeypatch.setattr(pp, "_git", spy)
    assert pp.touched(prompt, [], str(r), "main") == {"modules/b.py"}
    new_run()
    calls.clear()
    assert pp.touched(prompt, [], str(r), "main") == {"modules/b.py"}
    assert [c for c in calls if c[0] == "show"] == []
