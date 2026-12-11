"""CC24 (2026-11-08): each live session's context, model and cost today come from the usage refresher (CC23 cache),
never from /cc; the Sessions view shows them with the 300k and Fable-editing flags; claiming warns when plan room
runs ahead of pace, and never refuses."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import cc_render
import command_center as cc
from test_command_center_cc9 import LIVE_SID, NOW, box, fakebin, run, write_prompt  # noqa: F401
from test_command_center_cc23 import NOW_TS, UCFG, cache_of
from test_prompt_join import session, write_sessions

OTHER_SID = "cccc3333-0000-0000-0000-000000000003"
FABLE_SID = "dddd4444-0000-0000-0000-000000000004"


def stamp(minutes_ago):
    t = datetime.fromtimestamp(NOW_TS) - timedelta(minutes=minutes_ago)
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def call(minutes_ago, model="claude-opus-5-5", inp=10, read=0, write=0, out=0, one_h=None, mid=None):
    usage = {"input_tokens": inp, "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
             "output_tokens": out}
    if one_h is not None:
        usage["cache_creation"] = {"ephemeral_5m_input_tokens": write - one_h, "ephemeral_1h_input_tokens": one_h}
    return {"type": "assistant", "timestamp": stamp(minutes_ago), "requestId": f"req-{mid or minutes_ago}-{model}",
            "message": {"id": f"msg-{mid or minutes_ago}-{model}", "model": model, "usage": usage, "content": []}}


def human(minutes_ago, text="go on"):
    return {"type": "user", "timestamp": stamp(minutes_ago), "message": {"role": "user", "content": text}}


def edit(minutes_ago, path, tool="Edit", model="claude-fable-5-1"):
    e = call(minutes_ago, model=model, mid=f"e{minutes_ago}")
    e["message"]["content"] = [{"type": "tool_use", "id": f"t{minutes_ago}", "name": tool,
                                "input": {"file_path": path}}]
    return e


def tool_result(minutes_ago):
    return {"type": "user", "timestamp": stamp(minutes_ago),
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}}


def write_jsonl(path, entries, pad=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "summary", "summary": "x" * pad})] if pad else []
    path.write_text("\n".join(lines + [json.dumps(e) for e in entries]) + "\n")
    return path


# --- Do 1: the transcript facts ----------------------------------------------------------------------------------


def test_context_and_model_come_from_the_last_call(tmp_path):
    import usage_cache as uc

    p = write_jsonl(tmp_path / "s.jsonl", [
        call(50, inp=5, read=100_000, write=2_000),
        human(40),
        call(30, model="claude-opus-5-5", inp=3, read=180_000, write=1_997, out=400),
        {"type": "user", "timestamp": stamp(29), "message": {"role": "user", "content": "<synthetic>"}},
    ], pad=1_000_000)  # a long line never breaks the read
    f = uc.read_transcript(p, (0, NOW_TS + 1), set())
    assert f["last"] == {"ctx": 182_000, "model": "claude-opus-5-5", "effort": ""}


def test_the_last_calls_effort_rides_with_its_model(tmp_path):  # CC133
    import usage_cache as uc

    p = write_jsonl(tmp_path / "s.jsonl", [{**call(50), "effort": "high"}, {**call(30, read=1_000), "effort": "medium"}])
    assert uc.read_transcript(p, (0, NOW_TS + 1), set())["last"] == {
        "ctx": 1_010, "model": "claude-opus-5-5", "effort": "medium"}


def test_units_weigh_reads_writes_and_output_the_same_for_every_model():
    import usage_cache as uc

    u = {"input_tokens": 100, "cache_read_input_tokens": 1_000, "cache_creation_input_tokens": 400,
         "output_tokens": 10, "cache_creation": {"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 200}}
    assert uc.call_units(u) == pytest.approx(100 + 0.1 * 1_000 + 1.25 * 200 + 2 * 200 + 5 * 10)
    assert uc.call_units({"input_tokens": 0, "cache_creation_input_tokens": 400}) == pytest.approx(1.25 * 400)


def test_cost_today_splits_each_models_ccusage_cost_by_units(tmp_path):
    """Two live sessions (one with a subagent) and an ended one share today's $100 of opus and $10 of fable; a call
    from yesterday, and a call repeated in another file, count nothing."""
    import usage_cache as uc

    proj = tmp_path / "projects" / "-opt-x"
    write_jsonl(proj / f"{LIVE_SID}.jsonl", [call(17 * 60, inp=10_000), call(60, inp=300)])  # 17 h ago = yesterday
    write_jsonl(proj / LIVE_SID / "subagents" / "agent-a1.jsonl", [call(55, inp=100), call(54, model="claude-fable-5-1", inp=50)])
    write_jsonl(proj / f"{OTHER_SID}.jsonl", [call(40, inp=400, mid="dup"), call(39, model="claude-fable-5-1", inp=50)])
    write_jsonl(proj / "eeee5555-ended.jsonl", [call(30, inp=200), call(40, inp=400, mid="dup")])  # dup: same call
    out = uc.session_usage(tmp_path / "projects", {LIVE_SID, OTHER_SID},
                           {"claude-opus-5-5": 100.0, "claude-fable-5-1": 10.0}, NOW_TS)
    # opus units today: live 300 + 100 (subagent), other 400, ended 200 = 1000; fable: live 50, other 50
    assert out[LIVE_SID]["cost_today"] == pytest.approx(100 * 400 / 1000 + 10 * 0.5)
    assert out[OTHER_SID]["cost_today"] == pytest.approx(100 * 400 / 1000 + 10 * 0.5)
    assert set(out) == {LIVE_SID, OTHER_SID}
    assert out[LIVE_SID]["last"] == {"ctx": 300, "model": "claude-opus-5-5", "effort": ""}  # the main file only


def test_a_live_session_with_no_transcript_shows_nothing_not_a_crash(tmp_path):
    import usage_cache as uc

    out = uc.session_usage(tmp_path / "nope", {LIVE_SID}, {"claude-opus-5-5": 1.0}, NOW_TS)
    assert out == {LIVE_SID: {"last": None, "cost_today": 0.0, "code_edits": []}}


@pytest.mark.parametrize("path, flagged", [("/opt/x/modules/x.py", True), ("/opt/x/Documentation/x.md", False),
                                           ("/opt/x/scripts/deploy.sh", True), ("/opt/x/notes.txt", False)])
def test_code_edits_name_non_doc_paths_since_the_last_turn(tmp_path, path, flagged):
    import usage_cache as uc

    p = write_jsonl(tmp_path / "s.jsonl", [
        human(30), edit(25, "/opt/x/modules/old.py"),  # an earlier turn: not this one
        human(20), edit(15, path), tool_result(14), call(13, model="claude-fable-5-1"),
    ])
    f = uc.read_transcript(p, (0, NOW_TS + 1), set())
    assert f["code_edits"] == ([path] if flagged else [])


def test_write_and_notebook_edits_count_and_a_tool_result_is_not_a_turn(tmp_path):
    import usage_cache as uc

    p = write_jsonl(tmp_path / "s.jsonl", [human(30), edit(25, "/a/x.py", tool="Write"), tool_result(24),
                                           edit(23, "/a/n.ipynb", tool="NotebookEdit"), tool_result(22)])
    assert uc.read_transcript(p, (0, NOW_TS + 1), set())["code_edits"] == ["/a/x.py", "/a/n.ipynb"]


# --- Do 2: the Sessions view ---------------------------------------------------------------------------------------


def row(**usage):
    return {"sid8": "aaaa1111", "state": "working", "age_s": 5, "prompt": None, "unclaimed": None, "task": None,
            "usage": usage or None}


def test_a_row_shows_context_model_and_cost():
    line = cc.session_line(row(ctx=182_000, model="claude-opus-5-5", cost_today=74.2, code_edits=[]))
    assert "ctx 182k · opus · $74" in line and "⚠" not in line


@pytest.mark.parametrize("ctx, flagged", [(300_000, False), (300_001, True)])
def test_past_300k_flags_the_row(ctx, flagged):
    line = cc.session_line(row(ctx=ctx, model="claude-opus-5-5", cost_today=1.0, code_edits=[]))
    assert ("⚠ past 300k: hand off and start fresh" in line) is flagged


def test_a_fable_session_with_a_code_edit_is_flagged_and_an_opus_one_is_not():
    fable = cc.session_line(row(ctx=50_000, model="claude-fable-5-1", cost_today=3.0, code_edits=["/a/modules/x.py"]))
    assert "fable" in fable and "⚠ Fable editing code" in fable
    opus = cc.session_line(row(ctx=50_000, model="claude-opus-5-5", cost_today=3.0, code_edits=["/a/modules/x.py"]))
    assert "⚠ Fable editing code" not in opus
    clean = cc.session_line(row(ctx=50_000, model="claude-fable-5-1", cost_today=3.0, code_edits=[]))
    assert "⚠" not in clean


def test_a_row_shows_model_slash_effort_when_the_effort_is_known():  # CC133
    line = cc.session_line(row(ctx=182_000, model="claude-opus-5-5", effort="medium", cost_today=74.2, code_edits=[]))
    assert "ctx 182k · opus/medium · $74" in line and "⚠" not in line
    assert "· opus ·" in cc.session_line(row(ctx=1, model="claude-opus-5-5", effort="", cost_today=1.0))


@pytest.mark.parametrize("stage, effort, build_effort, mark", [
    ("build", "high", "medium", "⚠ build at high (rule: medium)"),
    ("build", "medium", "medium", ""),
    ("plan", "high", "medium", ""),
    ("build", "", "medium", ""),
    ("build", "high", "", ""),
])
def test_effort_mark_only_for_a_build_off_its_effort(stage, effort, build_effort, mark):  # CC133
    assert cc_render.effort_mark(stage, effort, build_effort) == mark


def test_a_conductor_build_off_rule_is_marked_in_the_row():  # CC133
    u = dict(ctx=50_000, model="claude-opus-5-5", cost_today=1.0, code_edits=[], stage="build", build_effort="medium")
    assert "opus/high · $1 · ⚠ build at high (rule: medium)" in cc.session_line(row(**u, effort="high"))
    assert "⚠" not in cc.session_line(row(**u, effort="medium"))


def test_a_row_without_usage_is_unchanged():
    assert cc.session_line(row()) == cc.session_line({**row(), "usage": None})
    assert "ctx" not in cc.session_line(row())


@pytest.fixture
def usage(box, tmp_path):
    cache = tmp_path / "ops" / "usage-cache.json"
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["usage"] = {**UCFG, "cache": str(cache), "ccusage": str(tmp_path / "no-ccusage"),
                             "memory_md": str(tmp_path / "nope" / "MEMORY.md"), "projects_dir": str(tmp_path / "cp")}
    c["prompts"]["html"] = str(tmp_path / "cc.html")
    (tmp_path / "config.json").write_text(json.dumps(c))
    cache.parent.mkdir(parents=True)
    return {"cache": cache, "tmp": tmp_path, "ucfg": c["prompts"]["usage"]}


def put_cache(usage, week_cost, sessions):
    usage["cache"].write_text(json.dumps({**cache_of(week_cost, NOW_TS, today_cost=363.0), "sessions": sessions}))


def test_cc_header_counts_today_and_each_row_reads_the_cache(usage, capsys):
    put_cache(usage, 21.4 * 70, {LIVE_SID: {"last": {"ctx": 182_000, "model": "claude-opus-5-5"},
                                            "cost_today": 74.0, "code_edits": []}})
    assert run("--full") == 0  # CC39: the landing's rows leave the $ to the header; --full keeps it per row
    lines = capsys.readouterr().out.splitlines()
    assert lines[1].startswith("Sessions 1 live") and lines[2].endswith(" · today $363")  # CC39: today on line 3
    r = next(x for x in lines if x.startswith(f"  {LIVE_SID[:8]}"))
    assert "ctx 182k · opus · $74" in r
    assert run("--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["sessions"][0]["usage"] == {"ctx": 182_000, "model": "claude-opus-5-5", "effort": "", "cost_today": 74.0,
                                            "code_edits": []}
    assert run("--html") == 0
    capsys.readouterr()
    assert "ctx 182k · opus · $74" in (usage["tmp"] / "cc.html").read_text()


@pytest.mark.parametrize("stage, effort, marked", [("build", "high", True), ("build", "medium", False),
                                                   ("plan", "high", False), (None, "high", False)])
def test_cc_marks_a_conductor_build_off_its_effort(usage, capsys, stage, effort, marked):  # CC133
    import prompt_conduct as pcd

    put_cache(usage, 21.4 * 70, {LIVE_SID: {"last": {"ctx": 90_000, "model": "claude-opus-5-5", "effort": effort},
                                            "cost_today": 1.0, "code_edits": []}})
    if stage:
        pcd.save_state({"sessions": {"ops/CC1": {"sid": LIVE_SID, "stage": stage, "state": "working"}}})
    assert run("--full") == 0
    r = next(x for x in capsys.readouterr().out.splitlines() if x.startswith(f"  {LIVE_SID[:8]}"))
    assert f"opus/{effort}" in r
    assert ("⚠ build at high (rule: medium)" in r) is marked


def test_a_cache_from_yesterday_shows_no_cost_for_today(usage, capsys):
    c = {**cache_of(100.0, NOW_TS), "today": "2026-10-29",
         "sessions": {LIVE_SID: {"last": {"ctx": 90_000, "model": "claude-opus-5-5"}, "cost_today": 80.0, "code_edits": []}}}
    usage["cache"].write_text(json.dumps(c))
    assert run() == 0
    r = next(x for x in capsys.readouterr().out.splitlines() if x.startswith(f"  {LIVE_SID[:8]}"))
    assert "ctx 90k · opus" in r and "$80" not in r


def test_refresh_writes_each_live_sessions_usage(usage, fakebin, monkeypatch):
    import usage_cache as uc

    fake = fakebin / "ccusage"
    (usage["tmp"] / "ccusage.json").write_text(json.dumps({"daily": [
        {"period": "2026-10-30", "totalCost": 50.0, "modelBreakdowns": [{"modelName": "claude-opus-5-5", "cost": 50.0}]}]}))
    fake.write_text(f"#!/bin/sh\ncat {usage['tmp'] / 'ccusage.json'}\n")
    fake.chmod(0o755)
    proj = usage["tmp"] / "cp" / "-opt-x"
    write_jsonl(proj / f"{LIVE_SID}.jsonl", [call(10, inp=100, read=120_000)])
    write_jsonl(proj / f"{OTHER_SID}.jsonl", [call(10, inp=100, read=0, mid="o")])  # not live in the tracker
    assert uc.refresh({**usage["ucfg"], "ccusage": str(fake)}, NOW_TS) == 0
    c = json.loads(usage["cache"].read_text())
    assert set(c["sessions"]) == {LIVE_SID}
    s = c["sessions"][LIVE_SID]
    assert s["last"] == {"ctx": 120_100, "model": "claude-opus-5-5", "effort": ""}
    assert s["cost_today"] == pytest.approx(50.0 * (100 + 12_000) / (100 + 12_000 + 100), abs=0.01)


def test_cc_never_reads_a_transcript(usage, capsys, monkeypatch):
    import usage_cache as uc

    put_cache(usage, 100.0, {})
    monkeypatch.setattr(uc, "read_transcript", lambda *a, **k: pytest.fail("/cc read a transcript"))
    monkeypatch.setattr(uc, "session_usage", lambda *a, **k: pytest.fail("/cc scanned sessions"))
    assert run() == 0 and run("--json") == 0 and run("--html") == 0


# --- Do 3: claiming warns, never refuses --------------------------------------------------------------------------


NEW_SID = "bbbb2222-0000-0000-0000-000000000002"


def claimable(usage):
    write_prompt(usage["tmp"] / "proj", "agents/Agents-A3-X.md", {"id": "A3", "status": "pending"})
    write_sessions(usage["tmp"] / "tracker", [session(LIVE_SID, seen=1), session(NEW_SID, seen=1),
                                              session(OTHER_SID, seen=2)])


def test_claim_warns_when_the_pace_check_warns_and_still_claims(usage, capsys):
    claimable(usage)
    put_cache(usage, 21.4 * 95, {})  # 95% on Friday 16:00 (week 81% gone): ahead of pace
    assert run("claim", "agents/A3", "--session", NEW_SID[:8], "--no-commit") == 0
    out = capsys.readouterr().out
    assert "A3: pending → running" in out
    assert "plan room: 95% used on Friday, 3 sessions running: consider waiting" in out


def test_claim_on_pace_says_nothing_about_plan_room(usage, capsys):
    claimable(usage)
    put_cache(usage, 21.4 * 70, {})
    assert run("claim", "agents/A3", "--session", NEW_SID[:8], "--no-commit") == 0
    assert "plan room" not in capsys.readouterr().out


def test_run_through_the_hook_claims_and_returns_the_warning(usage, monkeypatch):
    """The UserPromptSubmit hook's `run <path>`: the claim happens, and track() hands back the line the hook prints."""
    import session_tracker as st
    import usage_cache as uc

    claimable(usage)
    real = datetime.now().astimezone().isoformat(timespec="seconds")  # the hook counts live sessions on the real clock
    write_sessions(usage["tmp"] / "tracker", [{**session(s), "last_seen": real} for s in (LIVE_SID, NEW_SID, OTHER_SID)])
    c = json.loads((usage["tmp"] / "config.json").read_text())
    c["prompts"]["commit_claims"] = False
    (usage["tmp"] / "config.json").write_text(json.dumps(c))
    put_cache(usage, 21.4 * 95, {})
    monkeypatch.setattr(uc, "_now", lambda: NOW_TS)  # ... and reads the fixture's Friday from the cache
    path = usage["tmp"] / "proj" / "docs/Prompts/agents/Agents-A3-X.md"
    notice = st.track("UserPromptSubmit", {"session_id": NEW_SID, "prompt": f"run {path}", "cwd": str(usage["tmp"])})
    assert notice == "plan room: 95% used on Friday, 3 sessions running: consider waiting"
    assert "status: running" in path.read_text()
    saved = json.loads((usage["tmp"] / "tracker" / f"{NEW_SID}.json").read_text())
    assert "claim_notice" not in saved and saved["prompt_claimed"] is True
    assert st.track("UserPromptSubmit", {"session_id": NEW_SID, "prompt": "go on"}) is None  # only on the claim


def test_the_hook_script_claims_and_prints_the_warning(usage):
    """The real UserPromptSubmit hook, run as the harness runs it (stdin payload, its own process, the real clock):
    `run <path>` claims, and the warning is on stdout (added to the session's context). 200% used is ahead of pace on
    any day of any week."""
    import os
    import subprocess
    import sys

    claimable(usage)
    real = datetime.now().astimezone().isoformat(timespec="seconds")
    write_sessions(usage["tmp"] / "tracker", [{**session(s), "last_seen": real} for s in (LIVE_SID, NEW_SID, OTHER_SID)])
    c = json.loads((usage["tmp"] / "config.json").read_text())
    c["prompts"]["commit_claims"] = False
    (usage["tmp"] / "config.json").write_text(json.dumps(c))
    put_cache(usage, 21.4 * 200, {})
    path = usage["tmp"] / "proj" / "docs/Prompts/agents/Agents-A3-X.md"
    hook = Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "user_prompt_submit.py"
    env = {**os.environ, "SESSION_TRACKER_DIR": str(usage["tmp"] / "tracker"),
           "SESSION_TRACKER_CONFIG": str(usage["tmp"] / "config.json")}
    p = subprocess.run([sys.executable, str(hook), "--log-only", "--store-last-prompt"], cwd=usage["tmp"], env=env,
                       input=json.dumps({"session_id": NEW_SID, "prompt": f"run {path}", "cwd": str(usage["tmp"])}),
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0
    assert p.stdout.startswith("plan room: 200% used on ")
    assert p.stdout.rstrip().endswith(", 3 sessions running: consider waiting")
    assert "status: running" in path.read_text()
