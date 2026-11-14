# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC19: the HTML command center at parity with /cc (one section builder), refreshed by itself."""
import html
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

import command_center as cc
import session_tracker as st
from test_command_center_cc18 import add, out_of, owner_items, section, tracker, view_json  # noqa: F401
from test_prompt_join import NOW
from test_prompt_status_folders import ROOT, run, tree  # noqa: F401  (tree: fixture)
from test_session_tracker import _run_hook

REPO = Path(__file__).resolve().parent.parent


def config_path():
    return Path(os.environ["SESSION_TRACKER_CONFIG"])


def set_html(path):
    """Point ``prompts.html`` of the fixture's tracker config at ``path``."""
    c = json.loads(config_path().read_text())
    c["prompts"]["html"] = str(path)
    config_path().write_text(json.dumps(c))
    return path


def page(capsys):
    """Force a write with ``--html`` and return the page it printed the path of."""
    out = out_of(capsys, "--html")
    return Path(out.strip().splitlines()[-1]).read_text()


def needs_you_of_page(text):
    """(ref, action) per Needs you item of the page, in page order."""
    card = text.split("<section class='card needs", 1)[1].split("</section>", 1)[0]
    items = re.findall(r"<li[^>]*data-ref='([^']*)'.*?<code class=act>(.*?)</code>", card, re.S)
    return [(html.unescape(r), html.unescape(a)) for r, a in items]


def needs_you_of_terminal(out, n):
    block = section(out, f"Needs you ({n})")
    refs = re.findall(r"^ +\d+  .{15} (\(no prompt\)|\S+)", block, re.M)
    actions = re.findall(r"→ (.*)$", block, re.M)
    return list(zip(refs, actions))


# --- 1. one section builder -----------------------------------------------------------------------------------------


def test_view_sections_holds_every_section_once(owner_items):
    view = cc.View(json.loads(config_path().read_text()), NOW.timestamp())
    s = cc.view_sections(view)
    assert {"header", "needs_you", "sessions", "work_queue", "modules"} <= set(s)
    assert [i["ref"] for i in s["needs_you"]][:2] == ["zeta/K", "(no prompt)"]
    assert {"stalled", "top", "next", "parked", "proofs_owed", "disk"} <= set(s["work_queue"])
    assert {"open", "finished"} <= set(s["modules"])


def test_all_three_renderers_read_view_sections(owner_items, capsys, monkeypatch):
    real, calls = cc.view_sections, []

    def spy(view):
        calls.append(1)
        s = real(view)
        s["needs_you"][0]["id"] = "SENTINEL-ID"  # CC39: rows are data; each renderer words the action
        return s

    monkeypatch.setattr(cc, "view_sections", spy)
    assert "SENTINEL-ID" in out_of(capsys)
    assert view_json(capsys)["needs_you"][0]["action"] == "deploy-ready --answer SENTINEL-ID"
    assert "deploy-ready --answer SENTINEL-ID" in page(capsys)
    assert calls == [1, 1, 1], "each renderer builds the sections once"


# --- 2. the page ----------------------------------------------------------------------------------------------------


def test_the_page_holds_the_same_needs_you_items_in_order_as_the_terminal(owner_items, capsys):
    term = needs_you_of_terminal(out_of(capsys, "--full"), 5)  # CC39: each row's action is --full's
    assert len(term) == 5
    assert needs_you_of_page(page(capsys)) == term
    assert term[0] == ("zeta/K", f"deploy-ready --answer {owner_items['id']}")


def test_the_page_caps_decisions_like_the_terminal(tree, capsys):
    for n in range(cc.DECISIONS_SHOWN + 2):
        add(tree, "Zeta", f"D{n}", needs_owner=f'"which way {n}?"')
    text = page(capsys)
    assert len(needs_you_of_page(text)) == cc.DECISIONS_SHOWN
    assert "+ 2 more decisions" in text and "inbox" in text


def test_the_header_chips_say_what_the_header_lines_say(owner_items, capsys):
    lines = out_of(capsys).splitlines()
    text = html.unescape(page(capsys))
    chips = text.split("<div class=chips>", 1)[1].split("</div>", 1)[0]
    for line in ("Needs you: " + lines[0].split("Needs you: ", 1)[1], lines[1]):  # CC39: Needs you / Sessions + Queue
        assert line in chips, line
    assert "1 deploy request · 1 waiting · 1 held · 1 blocked · 1 decision" in chips


def test_the_page_has_the_work_queue_with_actions_and_modules_last(tree, capsys):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    text = html.unescape(page(capsys))
    for heading in ("Work queue", "Stalled (1)", "Top 5", "Next up", "Proofs owed", "Sessions"):
        assert heading in text, heading
    assert "<code class=act>set zeta/R pending</code>" in text
    order = [text.index(f"<h2>{h}") for h in ("Needs you", "Sessions", "Work queue", "zeta", "Finished")]
    assert order == sorted(order), "Needs you, Sessions, Work queue, then the modules"
    assert text.rindex("class='card mod") > text.index("Work queue")


def test_the_page_says_its_age_refreshes_and_needs_nothing_from_outside(owner_items, capsys):
    text = page(capsys)
    assert "<meta http-equiv=refresh content=120>" in text
    assert "2026-10-30 16:00" in text.split("<p class=sub>", 1)[1].split("</p>", 1)[0]
    assert "<script src" not in text and "<link" not in text and "http://" not in text and "https://" not in text
    assert "width=device-width" in text and "@media(max-width:520px)" in text
    assert "prefers-color-scheme:dark" in text and "s-blocked" in text


def test_the_page_escapes_what_prompts_say(tree, capsys):
    add(tree, "Zeta", "X", needs_owner='"<b>bold</b> & which?"')
    text = page(capsys)
    assert "<b>bold</b>" not in text and "&lt;b&gt;bold&lt;/b&gt; &amp; which?" in text


# --- 3. it refreshes itself -----------------------------------------------------------------------------------------


def test_a_set_rewrites_the_page_when_prompts_html_is_set(tree, tmp_path, capsys):
    out = set_html(tmp_path / "out" / "cc.html")
    add(tree, "Zeta", "S")
    assert not out.exists()
    out_of(capsys, "set", "zeta/S", "on-branch")
    assert out.exists() and "zeta" in out.read_text()
    before = out.read_text()
    out_of(capsys, "set", "zeta/S", "blocked", "--needs-owner", "which colour?")
    after = out.read_text()
    assert after != before and "which colour?" in html.unescape(after)


def test_no_prompts_html_key_means_no_page_written(tree, capsys):
    add(tree, "Zeta", "S")
    out_of(capsys, "set", "zeta/S", "on-branch")
    assert not (tracker() / "command-center.html").exists()


def test_a_request_and_a_hold_rewrite_the_page(tree, tmp_path, capsys):
    out = set_html(tmp_path / "cc.html")
    add(tree, "Zeta", "Q", "on-main")
    out_of(capsys, "request", "zeta/Q", "--verify", "none", "--proof-cost", "0", "--note", "web x3")
    assert "zeta/Q" in html.unescape(out.read_text())
    out.unlink()
    out_of(capsys, "hold", "zeta/Q", "--owner", "not today")
    assert "not today" in html.unescape(out.read_text())


def test_a_refresh_error_never_changes_the_commands_exit_code(tree, tmp_path, capsys, monkeypatch):
    set_html(tmp_path / "cc.html")
    add(tree, "Zeta", "S")

    def boom(view):
        raise RuntimeError("render failed")

    monkeypatch.setattr(cc, "render_html", boom)
    capsys.readouterr()
    assert run("set", "zeta/S", "on-branch") == 0
    assert "render failed" in capsys.readouterr().err


def test_html_still_forces_a_write_and_prints_the_path(tree, tmp_path, capsys):
    out = set_html(tmp_path / "cc.html")
    assert out_of(capsys, "--html").strip().splitlines()[-1] == str(out)
    assert out.exists()


# --- 3. the Stop hook path: at most once per 60 s, never waits ------------------------------------------------------


class Spawns(list):
    def __call__(self, argv, **kw):
        self.append((argv, kw))
        return None


@pytest.fixture
def spawns(monkeypatch):
    s = Spawns()
    monkeypatch.setattr(subprocess, "Popen", s)
    return s


def test_stop_skips_a_page_younger_than_60_s(tmp_path, spawns):
    out = tmp_path / "cc.html"
    out.write_text("x")
    os.utime(out, (time.time() - 30, time.time() - 30))
    assert st.refresh_html_soon({"prompts": {"html": str(out)}}) is False
    assert spawns == []


def test_stop_starts_one_detached_rewrite_of_an_older_page_and_bumps_its_mtime(tmp_path, spawns):
    out = tmp_path / "cc.html"
    out.write_text("x")
    old = time.time() - 90
    os.utime(out, (old, old))
    assert st.refresh_html_soon({"prompts": {"html": str(out)}}) is True
    assert len(spawns) == 1
    argv, kw = spawns[0]
    assert argv[-2].endswith("scripts/command_center.py") and argv[-1] == "--html"
    assert kw.get("start_new_session") is True and kw.get("stdout") == subprocess.DEVNULL
    assert out.stat().st_mtime > old + 60
    assert st.refresh_html_soon({"prompts": {"html": str(out)}}) is False, "a second Stop right after waits"
    assert len(spawns) == 1


def test_stop_writes_a_missing_page_and_does_nothing_without_the_key(tmp_path, spawns):
    assert st.refresh_html_soon({"prompts": {}}) is False and st.refresh_html_soon({}) is False
    assert spawns == []
    assert st.refresh_html_soon({"prompts": {"html": str(tmp_path / "new" / "cc.html")}}) is True
    assert len(spawns) == 1


def test_stop_never_raises(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("no fork")

    monkeypatch.setattr(subprocess, "Popen", boom)
    assert st.refresh_html_soon({"prompts": {"html": str(tmp_path / "cc.html")}}) is False


def test_the_stop_hook_rewrites_an_old_page_on_its_own(tree, tmp_path):
    """Through stop.py itself (CC5 lesson: tests on st.* alone hid a hook-path gap)."""
    out = set_html(tmp_path / "cc.html")
    out.write_text("old page")
    os.utime(out, (time.time() - 600, time.time() - 600))
    env = {**os.environ}
    r = _run_hook("stop.py", {"session_id": "stop0000-1111", "cwd": str(tmp_path), "stop_hook_active": False},
                  env, tmp_path)
    assert r.returncode == 0, r.stderr
    deadline = time.time() + 30
    while time.time() < deadline and out.read_text() == "old page":
        time.sleep(0.2)
    assert out.read_text().startswith("<!doctype html>") and "Needs you" in out.read_text()
