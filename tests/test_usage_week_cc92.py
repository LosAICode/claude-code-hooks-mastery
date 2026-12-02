"""CC92 (2026-12-02): the plan week starts at ``usage.week_starts_hour`` (the owner's plan resets Saturday 03:00), and
Anthropic's own weekly figure, saved by the status line, wins over the dollar estimate while it is fresh."""
import importlib.util
import io
import json
from datetime import datetime
from pathlib import Path

import pytest

import token_usage_report as tur
import usage_cache as uc
from test_token_usage_report_cc25 import call, write

UCFG = {"dollars_per_percent": 20.0, "week_starts": "saturday", "week_starts_hour": 3}
START = datetime(2026, 11, 28, 3)  # a Saturday
WED = datetime(2026, 12, 2, 18)
OPUS = "claude-opus-5-5"


def iso(*a):
    return datetime(*a).astimezone().isoformat()


@pytest.fixture(autouse=True)
def tracker(tmp_path, monkeypatch):
    d = tmp_path / "tracker"
    d.mkdir()
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(d))
    monkeypatch.setattr(uc, "live_sessions", lambda now: set())
    return d


# --- the boundary --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("now, start", [
    (datetime(2026, 11, 28, 2, 59), datetime(2026, 11, 21, 3)),
    (datetime(2026, 11, 28, 3, 0), START),
    (WED, START),
    (datetime(2026, 12, 5, 1, 0), START),
])
def test_the_week_turns_at_the_hour(now, start):
    assert uc.week_start(now.timestamp(), "saturday", 3) == start


def test_no_hour_is_midnight_as_before():
    assert uc.week_start(datetime(2026, 11, 28, 1).timestamp(), "saturday") == datetime(2026, 11, 28)


def test_week_gone_counts_from_the_hour():
    s = uc.summary(None, UCFG, WED.timestamp())
    assert s["week_start"] == "2026-11-28" and s["week_gone_pct"] == pytest.approx(100 * 111 / 168, abs=0.1)


# --- the first day's spend before the hour -------------------------------------------------------------------------


@pytest.fixture
def week(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    write(root / "p" / "a.jsonl", [call(iso(2026, 11, 28, 1), "early", inp=0, out=100),   # 1/4 of the day's units
                                   call(iso(2026, 11, 28, 9), "late", inp=0, out=300)])
    monkeypatch.setattr(uc, "fetch", lambda ccusage, since: {"daily": [
        {"period": "2026-11-28", "totalCost": 400.0, "modelBreakdowns": [{"modelName": OPUS, "cost": 400.0}]},
        {"period": "2026-11-29", "totalCost": 100.0, "modelBreakdowns": [{"modelName": OPUS, "cost": 100.0}]}]})
    return {**UCFG, "cache": str(tmp_path / "cache.json"), "projects_dir": str(root), "memory_md": str(tmp_path / "no")}


def test_refresh_drops_only_the_spend_before_the_hour(week):
    assert uc.refresh(week, WED.timestamp()) == 0
    c = uc.load(week["cache"])
    assert c["week_start"] == "2026-11-28" and c["week_cost"] == pytest.approx(400.0)  # 300 + 100
    assert c["days"][0]["models"][OPUS] == pytest.approx(300.0)


def test_without_the_hour_the_whole_day_counts(week):
    assert uc.refresh({**week, "week_starts_hour": 0}, WED.timestamp()) == 0
    assert uc.load(week["cache"])["week_cost"] == pytest.approx(500.0)


def test_a_later_refresh_reuses_the_saved_share(week, monkeypatch):
    assert uc.refresh(week, WED.timestamp()) == 0

    def boom(*a):
        raise AssertionError("scanned again")

    monkeypatch.setattr(uc, "early_share", boom)
    assert uc.refresh(week, WED.timestamp() + 900) == 0
    assert uc.load(week["cache"])["week_cost"] == pytest.approx(400.0)


def test_the_first_day_itself_is_measured_again(week, monkeypatch):
    sat = datetime(2026, 11, 28, 12).timestamp()
    assert uc.refresh(week, sat) == 0
    seen = []
    monkeypatch.setattr(uc, "early_share", lambda *a: seen.append(1) or {})
    assert uc.refresh(week, sat + 900) == 0
    assert seen == [1]


# --- the digest ----------------------------------------------------------------------------------------------------


def test_the_digest_window_and_dates_follow_the_hour(week):
    root = Path(week["projects_dir"])
    cache = {"week_start": "2026-11-28", "days": [{"date": "2026-12-05", "cost": 7.0, "models": {OPUS: 7.0}}]}
    d = tur.week_digest(week, START, cache, root)
    assert d["calls"] == 1 and d["cost"] == 7.0  # not the 01:00 call; the last Saturday's first hours count


def test_week_option_accepts_the_first_day(week, monkeypatch, capsys):
    monkeypatch.setattr(uc, "usage_cfg", lambda: week)
    assert tur.main(["--week", "2026-11-28", "--json", "--projects", week["projects_dir"]]) == 0
    assert json.loads(capsys.readouterr().out)["calls"] == 1
    assert tur.main(["--week", "2026-11-29", "--projects", week["projects_dir"]]) == 2


# --- Anthropic's own figure ----------------------------------------------------------------------------------------

NOW = WED.timestamp()
RESET = datetime(2026, 12, 5, 3).timestamp()


def meter(tracker, pct=49, age=60, reset=RESET):
    (tracker / "plan-meter.json").write_text(json.dumps({"pct": pct, "resets_at": reset, "at": NOW - age}))


def cache():
    return {"fetched": WED.astimezone().isoformat(), "week_start": "2026-11-28", "today": "2026-12-02",
            "week_cost": 1200.0, "today_cost": 10.0, "days": []}


def test_a_fresh_reading_wins(tracker):
    meter(tracker)
    s = uc.summary(cache(), UCFG, NOW)
    assert (s["pct"], s["source"], s["left"]) == (49, "anthropic", 1020.0)
    assert "$1,200 · 49% used" in uc.plan_line(cache(), UCFG, NOW)


def test_a_reading_saved_while_a_tick_runs_is_fresh(tracker):
    meter(tracker, age=-12)  # the tick fixed its now 12 s before the status line wrote
    assert uc.summary(cache(), UCFG, NOW)["source"] == "anthropic"


@pytest.mark.parametrize("kw", [{"age": 1900}, {"age": -600}, {"reset": NOW - 1}, {"pct": "x"}, {"pct": None}])
def test_a_stale_future_past_reset_or_bad_reading_falls_back(tracker, kw):
    meter(tracker, **kw)
    s = uc.summary(cache(), UCFG, NOW)
    assert (s["pct"], s["source"]) == (60.0, "estimate")
    assert "≈ 60% used" in uc.plan_line(cache(), UCFG, NOW)


def test_no_reading_is_the_estimate():
    assert uc.summary(cache(), UCFG, NOW)["source"] == "estimate"


# --- the status line saves it --------------------------------------------------------------------------------------


@pytest.fixture
def line():
    path = Path(__file__).resolve().parent.parent / ".claude" / "status_lines" / "status_line_v6.py"
    spec = importlib.util.spec_from_file_location("status_line_v6_cc92", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def limits(pct, reset=RESET):
    return {"rate_limits": {"seven_day": {"used_percentage": pct, "resets_at": reset}}}


def saved(tracker):
    return json.loads((tracker / "plan-meter.json").read_text())


def test_the_status_line_saves_the_reading(line, tracker):
    line.save_meter(limits(49), NOW)
    assert saved(tracker) == {"pct": 49, "resets_at": RESET, "at": NOW}
    assert [p.name for p in tracker.iterdir()] == ["plan-meter.json"]


def test_an_idle_sessions_lower_reading_never_replaces_a_higher_one(line, tracker):
    line.save_meter(limits(49), NOW)
    line.save_meter(limits(40), NOW + 60)
    assert saved(tracker)["pct"] == 49 and saved(tracker)["at"] == NOW
    line.save_meter(limits(2, RESET + 7 * 86400), NOW + 120)  # a new week starts low
    assert saved(tracker)["pct"] == 2
    line.save_meter(limits(49), NOW + 180)  # last week's figure from an idle session
    assert saved(tracker)["pct"] == 2


@pytest.mark.parametrize("data", [{}, {"rate_limits": None}, {"rate_limits": {"seven_day": {"used_percentage": "x"}}}])
def test_a_bad_input_saves_nothing_and_still_prints(line, tracker, data, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({**data, "model": {"display_name": "Opus"}})))
    with pytest.raises(SystemExit):
        line.main()
    assert "[Opus]" in capsys.readouterr().out
    assert not (tracker / "plan-meter.json").exists()
