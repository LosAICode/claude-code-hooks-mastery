"""CC39: the bare /cc landing fits one screen (45 lines, 100 columns when not a TTY); session work moves to
``work``; ``--full`` keeps every old section."""
import json
import os
import re
from datetime import datetime, timedelta

import pytest

import command_center as cc
import prompt_deploy as pd
import prompt_morning as pm
import prompt_requests as pq
from conftest import commit_file, git

NOW_DT = datetime(2026, 11, 14, 11, 0)
NOW = NOW_DT.isoformat(timespec="seconds")
ROOT = "docs/Prompts"
UNIT_MAP = {
    "groups": {"web": ["ngs", "ngs-web@5027", "ngs-web@5028"]},
    "rules": [{"paths": ["modules/**"], "units": ["web", "ngs-celery"]}],
    "deploy": {"order": ["web", "ngs-celery"],
               "restart": {"web": "scripts/restart_web.sh", "*": "systemctl restart {unit}"},
               "guards": [{"name": "no build running", "command": "true", "expect": ""}]},
}


def iso(**ago):
    return (NOW_DT - timedelta(**ago)).astimezone().isoformat(timespec="seconds")


def ts(dt):
    return dt.timestamp()


def prompt(folder, ident, status, title=None, **meta):
    lines = [f"id: {ident}", f"status: {status}", *(f"{k}: {json.dumps(v) if isinstance(v, list) else v}"
                                                   for k, v in meta.items())]
    return (f"{ROOT}/{folder}/Pending/{folder}-{ident}-Item.md",
            "---\n" + "\n".join(lines) + f"\n---\n# {ident}: {title or 'item ' + ident}\n")


def live_session(sid, rel=None, waiting=False, tool="Bash: Commit the analysis update"):
    return {"session_id": sid, "state": "waiting_on_owner" if waiting else "working",
            "last_seen": iso(minutes=2), "task": None, "branch": "main", "prompt_file": rel,
            "last_tool": tool, "waiting_reason": cc.GENERIC_WAIT if waiting else None}


@pytest.fixture
def big(tmp_path, monkeypatch):
    """80 Needs-you items (1 restart plan with 12 proofs, 8 waiting, 7 blocked, 64 decisions), 10 live sessions,
    30 stalled, 60 proofs owed (15 near-identical NF rows), 11 parked."""
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit_file(r, "README.md", "x", "init", when="2026-11-01T08:00:00")
    commit_file(r, "scripts/deploy_units.json", json.dumps(UNIT_MAP), "map", when="2026-11-01T08:00:01")
    files, sessions, refs = {}, [], set()

    def put(folder, ident, status, **meta):
        rel, text = prompt(folder, ident, status, **meta)
        files[rel] = text
        refs.add(f"{folder.lower()}/{ident}")
        return rel

    for n in range(12):  # 12 on-main prompts, each with its own commit, each requested: one restart plan
        sha = commit_file(r, f"modules/m{n}.py", str(n), f"m{n}", when=f"2026-11-10T0{n % 10}:00:00")[:9]
        put("Ship", f"S{n}", "on-main", commits=[sha], proof=f'"probe S{n} as 321; 0 credits"')
    for n in range(8):  # 8 WAITING sessions, 4 of them on a running prompt
        sid = f"wait000{n}-aaaa-bbbb"
        rel = put("Run", f"W{n}", "running", session_id=sid) if n < 4 else None
        sessions.append(live_session(sid, rel, waiting=True))
    for n in range(2):  # 2 more live sessions, working
        sid = f"work000{n}-aaaa-bbbb"
        sessions.append(live_session(sid, put("Run", f"K{n}", "running", session_id=sid)))
    for n in range(7):
        put("Gate", f"B{n}", "blocked", needs_owner=f'"an owner-approved build number {n}"')
    for n in range(64):  # 64 decisions: 20 past 7 days (⏰), 44 newer
        put("Choice", f"D{n}", "pending", needs_owner=f'"which way for D{n}?"',
            updated=iso(days=10 + n) if n < 20 else iso(hours=n))
    for n in range(30):  # 30 stalled: running, its session gone
        put("Stuck", f"T{n}", "running", session_id=f"gone{n:04d}-cccc")
    letters = [chr(97 + i) for i in range(15)]
    for n, x in enumerate(letters):  # 15 near-identical night-fix proofs
        put("Night", f"NF20261110{x}", "deployed", proof_owed=iso(days=1),
            proof=f'"tests/test_case_{x}.py passes on main (run_tests.py or the sandbox)"')
    for n in range(45):
        put("Proof", f"P{n}", "deployed", proof_owed=iso(days=n % 5), proof=f'"live probe number {n}; 0 credits"')
    for n in range(11):  # parked: on-branch, no session, unmoved 24 h to 3 days
        put("Park", f"R{n}", "on-branch", commits=[f"abc{n:04d}"], updated=iso(hours=30 + n))
    for rel, text in files.items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_text(text)
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "prompts", env={"GIT_AUTHOR_DATE": "2026-11-12T00:00:00",
                                                  "GIT_COMMITTER_DATE": "2026-11-12T00:00:00"})
    monkeypatch.setattr(pd, "unit_started", lambda u: int(ts(datetime(2026, 11, 1))))
    tracker = tmp_path / "tracker"
    tracker.mkdir()
    for s in sessions:
        (tracker / f"{s['session_id']}.json").write_text(json.dumps(s))
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tracker))
    (tmp_path / "config.json").write_text(json.dumps(
        {"prompts": {"repo": str(r), "root": ROOT, "unit_map": "scripts/deploy_units.json"}}))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("CC_MORNING_DIR", str(tmp_path / "morning"))
    monkeypatch.delenv("NO_COLOR", raising=False)
    for n in range(12):
        pq.add(f"ship/S{n}", f"note {n}", f"req0000{n % 10}-dddd", ts(NOW_DT) - 3600 + n, verify="PASS", proof_cost=0)
    return {"repo": r, "refs": refs, "sids": [s["session_id"][:8] for s in sessions], "tmp": tmp_path}


def out_of(capsys, *args):
    capsys.readouterr()
    assert cc.main(["--now", NOW, *args]) == 0
    return capsys.readouterr().out


def landing(capsys):
    return out_of(capsys).rstrip("\n").split("\n")


def screen(lines):
    """CC45 (owner 11-15): Needs you and the run lines may pass one screen; what is left must still fit 45 lines."""
    lines = [x for x in lines if not x.startswith("      → run ")]
    head = next((i for i, x in enumerate(lines) if x.startswith("Needs you (")), None)
    if head is None:
        return lines
    end = next((i for i, x in enumerate(lines) if i > head and x.startswith("Sessions")), len(lines))
    return lines[:head] + lines[end:]


# --- the five tests the prompt names (red on main) ------------------------------------------------------------------


def test_the_bare_landing_is_at_most_45_lines_and_100_columns(big, capsys):
    lines = [x for x in landing(capsys) if not x.startswith("      → run ")]  # CC45: a path is never cut
    assert len(screen(lines)) <= 45, "\n".join(lines)
    wide = [x for x in lines if cc.cols(x) > 100]
    assert not wide, wide


def test_needs_you_numbers_are_contiguous_from_1(big, capsys):
    nums = [int(m.group(1)) for x in landing(capsys) if (m := re.match(r"\s{0,3}(\d+)\s", x))]
    assert nums and nums == list(range(1, len(nums) + 1)), nums


def test_no_prompt_ref_or_session_id_shows_twice(big, capsys):
    lines = [x for x in landing(capsys) if not re.search(r"\b\d+ requests? \(", x)]  # the restart count line
    for ref in big["refs"]:
        hits = [x for x in lines if re.search(rf"(?<![\w/]){re.escape(ref)}(?![\w])", x)]
        assert len(hits) <= 1, (ref, hits)
    for sid in big["sids"]:
        hits = [x for x in lines if sid in x]
        assert len(hits) <= 1, (sid, hits)


def test_full_keeps_every_old_section(big, capsys):
    out = out_of(capsys, "--full")
    for title in ("\nNeeds you (", "\nSessions", "\nWork queue", "Stalled (", "Top 5 of", "Next up (", "Parked (on-branch",
                  "Proofs owed:", "\nModules", "\nFinished"):
        assert title in out, title
    assert out.count("proof: ship/S") == 12  # each proof paragraph
    assert "→ answer in session wait0000" in out  # per-row actions, as before


def test_work_has_the_session_sections_each_hint_once_and_groups_repeats(big, capsys):
    out = out_of(capsys, "work")
    for title in ("Stalled", "Next up", "Proofs owed", "Parked"):
        assert re.search(rf"^{title}\b", out, re.M), title
    assert out.count("--session <yours>") == 1
    assert "· no live session ·" not in out  # the per-row text, once 25 times
    assert out.count("land it (merge --no-ff)") <= 1
    assert re.search(r"night/NF20261110… ×15\b", out), out
    for t in range(30):
        assert re.search(rf"stuck/T{t}\b", out)


# --- the rest of the contract ---------------------------------------------------------------------------------------


def test_the_landing_names_every_needs_you_group_and_the_drill_downs(big, capsys):
    out = "\n".join(landing(capsys))
    for word in ("restart plan", "Waiting", "Blocked", "Decisions", "+54 more: inbox", "deploy-run --owner-ok",
                 "/cc work", "proofs", "next"):
        assert word in out, word
    assert "proof: ship/S" not in out  # the proof text stays in deploy-plan


def test_the_header_is_three_lines_and_says_each_number_once(big, capsys):
    head = landing(capsys)[:3]
    assert head[0].startswith("Command center ") and "Needs you" in head[0]
    assert "Sessions" in head[1] and "stalled" in head[1] and "proofs owed" in head[1]
    assert head[2].startswith("Deploy")
    text = " ".join(head)
    assert text.count("60 proofs owed") == 1 and text.count("30 stalled") == 1


def test_no_colour_off_a_tty_and_with_no_color(big, capsys, monkeypatch):
    assert "\x1b[" not in out_of(capsys)
    monkeypatch.setattr(cc.cc_render, "_isatty", lambda: True)
    monkeypatch.setenv("NO_COLOR", "1")
    assert "\x1b[" not in out_of(capsys)
    monkeypatch.delenv("NO_COLOR")
    assert "\x1b[" in out_of(capsys)


def test_width_follows_the_terminal_capped_at_120(monkeypatch):
    import cc_render as cr

    monkeypatch.setattr(cr, "_isatty", lambda: False)
    assert cr.width() == 100
    monkeypatch.setattr(cr, "_isatty", lambda: True)
    monkeypatch.setattr(cr.shutil, "get_terminal_size", lambda fallback=(100, 24): os.terminal_size((200, 50)))
    assert cr.width() == 120
    monkeypatch.setattr(cr.shutil, "get_terminal_size", lambda fallback=(100, 24): os.terminal_size((90, 50)))
    assert cr.width() == 90


def test_the_morning_report_shows_once_a_day_as_a_relative_path(big, capsys, monkeypatch):
    morning = big["tmp"] / "morning"
    morning.mkdir()
    (morning / "2026-11-14.md").write_text("# report\n")
    monkeypatch.setenv("CC_LANDING_CACHE", str(big["tmp"] / "cache" / "landing.json"))
    first = out_of(capsys)
    assert "Morning 2026-11-14 · report " in first and len(screen(first.splitlines())) <= 45
    assert pm.report_rel("2026-11-14", root=big["tmp"]) == "morning/2026-11-14.md"
    assert "Morning 2026-11-14" not in out_of(capsys)
    assert "Morning 2026-11-14" in out_of(capsys, "--full")  # --full always says it


def test_json_keeps_every_key_and_adds_rows(big, capsys):
    data = json.loads(out_of(capsys, "--json"))
    for key in ("now", "modules", "running", "stalled", "blocked", "sessions", "parked", "stale_branches",
                "session_counts", "needs_you", "work_queue"):
        assert key in data, key
    items = data["needs_you"]
    assert items[0]["kind"] == "restart plan" and len(items[0]["proofs"]) == 12
    assert all(isinstance(i["detail"], str) and isinstance(i["action"], str) for i in items)
    assert "needs_you_rows" in data and data["landing"]["lines"] == len(landing(capsys))  # CC45: may pass 45


def test_html_still_renders_from_the_same_sections(big):
    view = cc.View(cc.load_config(), ts(NOW_DT))
    page = cc.render_html(view)
    assert page.startswith("<!doctype html>") and "Needs you" in page and "Stalled (30)" in page
