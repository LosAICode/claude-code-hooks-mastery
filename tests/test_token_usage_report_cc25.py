"""CC25 (2026-11-07): the weekly usage digest counts each call on its own timestamp, de-duplicated on
``(message.id, requestId)``; helper agents are the files under ``/subagents/``; cost by model comes from the CC23
usage cache. The refresher writes the digest once an hour; /cc --html shows it as a card, the terminal does not."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json
import os
from datetime import datetime

import pytest

import token_usage_report as tur
import usage_cache as uc
from test_command_center_cc9 import NOW, box, fakebin, run  # noqa: F401
from test_command_center_cc23 import NOW_TS, cache_of, usage  # noqa: F401

WEEK = "2026-11-01"  # a Sunday


def call(when, msg_id, req="r1", inp=10, read=0, create=0, out=100, model="claude-opus-5-5"):
    return {"type": "assistant", "timestamp": when, "requestId": req,
            "message": {"id": msg_id, "model": model, "role": "assistant", "content": [],
                        "usage": {"input_tokens": inp, "cache_read_input_tokens": read,
                                  "cache_creation_input_tokens": create, "output_tokens": out}}}


def write(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in entries))
    return path


def projects(tmp_path):
    """A main session from 10-31 into the week (one call each side) with a duplicated line, plus a helper agent."""
    root = tmp_path / "projects"
    write(root / "-opt-x" / "sess-a.jsonl", [
        call("2026-10-31T12:00:00Z", "m-old", read=900_000, out=5_000),            # before the week: never counts
        call("2026-11-02T10:00:00Z", "m1", read=350_000, create=1_000, out=1_000),  # 351,010 context
        call("2026-11-02T10:00:00Z", "m1", read=350_000, create=1_000, out=1_000),  # same (id, requestId): once
        call("2026-11-02T10:05:00Z", "m1", req="r2", read=100_000, out=500),        # same id, other request: counts
        call("2026-11-03T09:00:00Z", "m2", read=50_000, out=500, model="claude-fable-5-1"),
    ])
    write(root / "-opt-x" / "sess-a" / "subagents" / "agent-x.jsonl", [
        call("2026-11-04T09:00:00Z", "s1", read=200_000, out=2_000),
        call("2026-11-08T05:00:00Z", "s-next", read=999_000, out=9_000),           # next week (UTC): never counts
    ])
    return root


def week_cache():
    return {"week_start": WEEK, "days": [
        {"date": "2026-11-02", "cost": 300.0, "models": {"claude-opus-5-5": 280.0, "claude-fable-5-1": 20.0}},
        {"date": "2026-11-03", "cost": 128.0, "models": {"claude-opus-5-5": 128.0}}]}


def week_of(tmp_path, cache=None):
    start = datetime.strptime(WEEK, "%Y-%m-%d")
    return tur.week_digest({"dollars_per_percent": 21.4}, start, cache, projects(tmp_path))


# --- per-call counting -------------------------------------------------------------------------------------------


def test_a_session_started_before_the_week_counts_only_its_calls_inside(tmp_path):
    d = week_of(tmp_path)
    assert d["calls"] == 4  # m1, m1/r2, m2, s1; not m-old, not s-next, not the duplicate
    assert d["max_context"] == 351_010  # the 900k call before the week never shows
    assert d["output"] == 1_000 + 500 + 500 + 2_000


def test_a_duplicate_id_and_request_counts_once_another_request_counts(tmp_path):
    root = tmp_path / "p"
    write(root / "s.jsonl", [call("2026-11-02T10:00:00Z", "m1"), call("2026-11-02T10:00:01Z", "m1"),
                             call("2026-11-02T10:00:02Z", "m1", req="r2")])
    sessions = tur.scan_all(root, tur.week_window(datetime(2026, 11, 1)))[0]
    assert [s.calls for s in sessions] == [2]


def test_a_subagent_file_counts_toward_the_helper_share(tmp_path):
    d = week_of(tmp_path)
    assert (d["main_sessions"], d["helper_sessions"], d["sessions"]) == (1, 1, 2)
    assert d["cache_read"] == 350_000 + 100_000 + 50_000 + 200_000
    assert d["helper_share_of_cache_reads"] == pytest.approx(100 * 200_000 / 700_000, abs=0.1)


def test_a_file_last_written_before_the_window_is_not_read(tmp_path, monkeypatch):
    root = tmp_path / "p"
    f = write(root / "s.jsonl", [call("2026-11-02T10:00:00Z", "m1")])
    old = datetime(2026, 10, 20).timestamp()
    os.utime(f, (old, old))
    opened = []
    monkeypatch.setattr(tur, "scan", lambda p, *a, **k: opened.append(p) or tur.Session(p, False))
    tur.scan_all(root, tur.week_window(datetime(2026, 11, 1)))
    assert opened == []


# --- the digest ----------------------------------------------------------------------------------------------


def test_digest_numbers_and_cost_by_model_from_the_cache(tmp_path):
    d = week_of(tmp_path, week_cache())
    assert d["week_start"] == WEEK
    assert d["avg_context"] == round((351_010 + 100_010 + 50_010 + 200_010) / 4)
    assert d["pct_calls_over_300k"] == pytest.approx(25.0) and d["pct_calls_over_400k"] == 0.0
    assert d["sessions_past_300k"] == 1
    assert d["output_by_model"] == {"claude-opus-5-5": 3_500, "claude-fable-5-1": 500}
    assert d["cost"] == pytest.approx(428.0)
    assert d["cost_by_model"] == {"claude-opus-5-5": 408.0, "claude-fable-5-1": 20.0}
    assert d["plan_pct"] == pytest.approx(20.0)  # 428 / 21.4
    assert d["dollars_per_1m_output"] == pytest.approx(428.0 / 0.004)
    assert d["cache_reads_per_output_token"] == pytest.approx(700_000 / 4_000)
    text = tur.render_digest(d)
    assert "sessions past 300k  1 of 2 (1 main, 1 helper agents)" in text
    by_model = text.split("\n  by model and effort")[0]  # CC133: the (model, effort) table names models too
    fable = [x for x in by_model.splitlines() if "claude-fable-5-1" in x and "$" in x]
    assert len(fable) == 1 and "$20.00" in fable[0]  # Fable on its own line


def test_a_cache_from_another_week_gives_no_cost_not_a_guess(tmp_path):
    d = week_of(tmp_path, {**week_cache(), "week_start": "2026-11-08"})
    assert d["cost"] is None and d["plan_pct"] is None and d["dollars_per_1m_output"] is None
    assert "cost: not in the usage cache" in tur.render_digest(d)


def test_cli_week_json_and_a_non_sunday_is_refused(tmp_path, monkeypatch, capsys):
    root = projects(tmp_path)
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps(week_cache()))
    monkeypatch.setattr(uc, "usage_cfg", lambda: {"cache": str(cache), "dollars_per_percent": 21.4})
    assert tur.main(["--week", WEEK, "--json", "--projects", str(root)]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["calls"] == 4 and d["cost"] == pytest.approx(428.0)
    assert tur.main(["--week", "2026-11-03", "--projects", str(root)]) == 2
    assert "not the first day of a plan week" in capsys.readouterr().err


def test_days_report_counts_per_call_too(tmp_path, monkeypatch, capsys):
    root = tmp_path / "p"
    write(root / "s.jsonl", [call("2020-01-01T00:00:00Z", "old", read=5_000_000),
                             call(datetime.now().astimezone().isoformat(), "new", read=1_000)])
    assert tur.main(["--days", "7", "--projects", str(root)]) == 0
    out = capsys.readouterr().out
    assert "1 API calls" in out


# --- hourly in the refresher, a card in --html ------------------------------------------------------------------


def _ucfg(usage, root):  # noqa: F811
    c = json.loads((usage["tmp"] / "config.json").read_text())
    c["prompts"]["usage"].update(digest=str(usage["tmp"] / "ops" / "usage-digest.json"), projects_dir=str(root))
    (usage["tmp"] / "config.json").write_text(json.dumps(c))
    return c["prompts"]["usage"]


def test_refresh_writes_the_digest_hourly_not_every_run(usage, tmp_path):  # noqa: F811
    root = tmp_path / "claude-projects"
    write(root / "s.jsonl", [call("2026-10-29T10:00:00Z", "m1", read=120_000)])
    ucfg = _ucfg(usage, root)
    dig = usage["tmp"] / "ops" / "usage-digest.json"
    assert uc.refresh(ucfg, NOW_TS) == 0
    d = json.loads(dig.read_text())
    assert d["week_start"] == "2026-10-25" and d["calls"] == 1
    assert d["cost"] == pytest.approx(1498.0)  # the cache the same run wrote
    assert "Plan week of 2026-10-25" in dig.with_suffix(".txt").read_text()
    write(root / "s2.jsonl", [call("2026-10-29T11:00:00Z", "m2", read=120_000)])
    assert uc.refresh(ucfg, NOW_TS + 10 * 60) == 0
    assert json.loads(dig.read_text())["calls"] == 1  # 10 min later: not rebuilt
    assert uc.refresh(ucfg, NOW_TS + 60 * 60) == 0
    assert json.loads(dig.read_text())["calls"] == 2  # an hour later: rebuilt


def test_a_failing_digest_never_fails_the_cache(usage, tmp_path, monkeypatch):  # noqa: F811
    ucfg = _ucfg(usage, tmp_path / "none")

    def boom(*a, **k):
        raise RuntimeError("scan broke")

    monkeypatch.setattr(tur, "week_digest", boom)
    assert uc.refresh(ucfg, NOW_TS) == 0
    assert json.loads(usage["cache"].read_text())["week_cost"] == pytest.approx(1498.0)
    assert not (usage["tmp"] / "ops" / "usage-digest.json").exists()


def test_html_shows_the_card_and_link_terminal_shows_nothing_new(usage, tmp_path, capsys):  # noqa: F811
    root = tmp_path / "claude-projects"
    write(root / "s.jsonl", [call("2026-10-29T10:00:00Z", "m1", read=120_000)])
    ucfg = _ucfg(usage, root)
    assert uc.refresh(ucfg, NOW_TS) == 0
    usage["marker"].unlink()
    capsys.readouterr()
    assert run("--html") == 0
    capsys.readouterr()
    page = (usage["tmp"] / "cc.html").read_text()
    assert "Usage this week" in page and "usage-digest.txt" in page and "sessions past 300k" in page
    assert run() == 0
    out = capsys.readouterr().out
    assert "Usage this week" not in out and "usage-digest" not in out
    assert not usage["marker"].exists()  # /cc never ran ccusage
