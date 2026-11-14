"""CC23 (2026-11-07): plan room and hygiene in the /cc header, read from a usage cache cron refreshes every 15 min.
/cc, --html and --json never run ccusage and never measure MEMORY.md or ~/.claude/projects themselves."""
import json
import os
from datetime import datetime, timedelta

import pytest

from test_command_center_cc9 import NOW, box, fakebin, run  # noqa: F401

NOW_TS = datetime.fromisoformat(NOW).timestamp()  # Friday 2026-10-30 16:00 local; the plan week began Sun 10-25
UCFG = {"dollars_per_percent": 21.4, "week_starts": "sunday", "memory_md_cap_kb": 10}


def ts(text):
    return datetime.fromisoformat(text).timestamp()


def cache_of(week_cost, now, today_cost=363.0, fetched_min_ago=5, week_start="2026-10-25", hygiene=None):
    fetched = datetime.fromtimestamp(now) - timedelta(minutes=fetched_min_ago)
    return {"fetched": fetched.astimezone().isoformat(timespec="seconds"), "week_start": week_start,
            "today": datetime.fromtimestamp(now).strftime("%Y-%m-%d"), "week_cost": week_cost,
            "today_cost": today_cost, "days": [],
            "hygiene": hygiene if hygiene is not None else {"memory_md_bytes": 18_059, "projects_bytes": 3_900_000_000}}


# --- the plan-room line: pace, staleness, money --------------------------------------------------------------


def test_week_start_is_local_sunday_midnight():
    import usage_cache as uc

    assert uc.week_start(ts("2026-10-30T16:00:00")) == datetime(2026, 10, 25)
    assert uc.week_start(ts("2026-10-25T00:00:01")) == datetime(2026, 10, 25)
    assert uc.week_start(ts("2026-10-24T23:59:59")) == datetime(2026, 10, 18)


def test_tuesday_at_50_percent_warns_ahead_of_pace():
    import usage_cache as uc

    now = ts("2026-10-27T12:00:00")  # 36% of the week gone
    line = uc.plan_line(cache_of(21.4 * 50, now), UCFG, now)
    assert "≈ 50% used" in line and "⚠ ahead of pace (week 36% gone)" in line


def test_friday_at_70_percent_does_not_warn():
    import usage_cache as uc

    line = uc.plan_line(cache_of(21.4 * 70, NOW_TS), UCFG, NOW_TS)
    assert "≈ 70% used" in line and "⚠" not in line and "stale" not in line


def test_the_line_reads_money_the_way_the_prompt_writes_it():
    import usage_cache as uc

    line = uc.plan_line(cache_of(1816.0, NOW_TS, today_cost=363.0), UCFG, NOW_TS)
    assert line == "Plan week: $1,816 ≈ 85% used, ~$320 left · today $363"


def test_over_the_plan_says_by_how_much():
    import usage_cache as uc

    line = uc.plan_line(cache_of(2240.0, NOW_TS), UCFG, NOW_TS)
    assert "≈ 105% used" in line and "~$0 left, over by $100" in line


@pytest.mark.parametrize("minutes, stale", [(29, False), (31, True)])
def test_a_cache_older_than_30_min_is_stale(minutes, stale):
    import usage_cache as uc

    line = uc.plan_line(cache_of(1000.0, NOW_TS, fetched_min_ago=minutes), UCFG, NOW_TS)
    assert ("(stale: usage refresher did not run)" in line) is stale


def test_a_cache_from_last_plan_week_is_stale():
    import usage_cache as uc

    line = uc.plan_line(cache_of(1000.0, NOW_TS, fetched_min_ago=1, week_start="2026-10-18"), UCFG, NOW_TS)
    assert "(stale: usage refresher did not run)" in line


# --- /cc reads the cache, never ccusage, never the files ------------------------------------------------------


@pytest.fixture
def usage(box, tmp_path, fakebin):
    """The fixture config gains a ``usage`` block; ccusage is a fake that leaves a marker whenever it runs; MEMORY.md
    and the projects dir point at paths that do not exist, so any size /cc shows came from the cache."""
    marker = tmp_path / "ccusage-ran"
    fake = fakebin / "ccusage"  # /tmp is noexec here
    fake.write_text(f"#!/bin/sh\ntouch {marker}\ncat {tmp_path / 'ccusage.json'}\n")
    fake.chmod(0o755)
    (tmp_path / "ccusage.json").write_text(json.dumps({"daily": [
        {"period": "2026-10-25", "totalCost": 200.0, "modelBreakdowns": [{"modelName": "claude-opus-5-5", "cost": 200.0}]},
        {"period": "2026-10-29", "totalCost": 900.0, "modelBreakdowns": [{"modelName": "claude-opus-5-5", "cost": 800.0},
                                                                          {"modelName": "claude-fable-5-1", "cost": 100.0}]},
        {"period": "2026-10-30", "totalCost": 398.0, "modelBreakdowns": [{"modelName": "claude-opus-5-5", "cost": 398.0}]},
    ], "totals": {}}))
    cache = tmp_path / "ops" / "usage-cache.json"
    cfg_path = tmp_path / "config.json"
    c = json.loads(cfg_path.read_text())
    c["prompts"]["usage"] = {**UCFG, "cache": str(cache), "ccusage": str(fake),
                             "memory_md": str(tmp_path / "nope" / "MEMORY.md"), "projects_dir": str(tmp_path / "nope")}
    c["prompts"]["html"] = str(tmp_path / "cc.html")
    cfg_path.write_text(json.dumps(c))
    return {"cache": cache, "marker": marker, "fake": fake, "tmp": tmp_path}


def test_cc_shows_the_plan_line_and_hygiene_from_the_cache_only(usage, capsys):
    usage["cache"].parent.mkdir(parents=True)
    usage["cache"].write_text(json.dumps(cache_of(21.4 * 70, NOW_TS)))
    assert run("--full") == 0  # CC39: --full prints the disk line even below a warning
    lines = capsys.readouterr().out.splitlines()
    plan = next(x for x in lines if "· Plan week:" in x)  # CC39: header line 3, after Deploy
    assert "≈ 70% used" in plan
    disk = next(x for x in lines if x.startswith("Disk ·"))
    assert "MEMORY.md 18 KB ⚠ (cap 10 KB)" in disk and "projects 3.9 GB" in disk
    assert lines.index(plan) < lines.index(disk)
    assert not usage["marker"].exists()


def test_cc_html_and_json_never_run_ccusage(usage, capsys):
    usage["cache"].parent.mkdir(parents=True)
    usage["cache"].write_text(json.dumps(cache_of(21.4 * 70, NOW_TS)))
    assert run("--html") == 0
    capsys.readouterr()
    page = (usage["tmp"] / "cc.html").read_text()
    assert "Plan week:" in page and "MEMORY.md 18 KB" in page
    assert run("--json") == 0
    data = json.loads(capsys.readouterr().out)
    u = data["usage"]
    assert u["pct"] == pytest.approx(70.0) and u["stale"] is False and u["ahead"] is False
    assert u["hygiene"]["memory_md_bytes"] == 18_059
    assert not usage["marker"].exists()


def test_no_cache_yet_shows_stale_not_a_crash(usage, capsys):
    assert run() == 0
    plan = next(x for x in capsys.readouterr().out.splitlines() if "· Plan week:" in x)  # CC39: header line 3
    assert "stale: usage refresher did not run" in plan
    assert not usage["marker"].exists()


def test_no_usage_key_shows_no_plan_line(box, capsys):
    assert run() == 0
    assert "Plan week:" not in capsys.readouterr().out


# --- the refresher -----------------------------------------------------------------------------------------------


def test_refresh_writes_the_week_atomically(usage):
    import usage_cache as uc

    mem = usage["tmp"] / "mem" / "MEMORY.md"
    mem.parent.mkdir()
    mem.write_text("x" * 12_000)
    proj = usage["tmp"] / "claude-projects"  # tmp/proj is the fixture repo
    (proj / "a").mkdir(parents=True)
    (proj / "a" / "s.jsonl").write_text("y" * 5_000)
    os.symlink("/etc", proj / "link")  # never followed
    ucfg = {**json.loads((usage["tmp"] / "config.json").read_text())["prompts"]["usage"],
            "memory_md": str(mem), "projects_dir": str(proj)}
    assert uc.refresh(ucfg, NOW_TS) == 0
    assert usage["marker"].exists()
    c = json.loads(usage["cache"].read_text())
    assert c["week_start"] == "2026-10-25" and c["week_cost"] == pytest.approx(1498.0)
    assert c["today"] == "2026-10-30" and c["today_cost"] == pytest.approx(398.0)
    assert [d["date"] for d in c["days"]] == ["2026-10-25", "2026-10-29", "2026-10-30"]
    assert c["days"][1]["models"] == {"claude-opus-5-5": 800.0, "claude-fable-5-1": 100.0}
    assert c["hygiene"] == {"memory_md_bytes": 12_000, "projects_bytes": 5_000}
    assert [p.name for p in usage["cache"].parent.iterdir()] == ["usage-cache.json"]  # no temp file left


def test_a_failing_ccusage_keeps_the_old_cache(usage):
    import usage_cache as uc

    usage["cache"].parent.mkdir(parents=True)
    old = json.dumps(cache_of(100.0, NOW_TS))
    usage["cache"].write_text(old)
    usage["fake"].write_text("#!/bin/sh\necho boom >&2\nexit 1\n")
    ucfg = json.loads((usage["tmp"] / "config.json").read_text())["prompts"]["usage"]
    assert uc.refresh(ucfg, NOW_TS) != 0
    assert usage["cache"].read_text() == old


def test_refresh_cli_reads_the_tracker_config(usage):
    import usage_cache as uc

    assert uc.main(["refresh", "--now", NOW]) == 0
    assert json.loads(usage["cache"].read_text())["week_cost"] == pytest.approx(1498.0)


def test_a_bad_cache_or_config_never_breaks_cc(usage, capsys):
    usage["cache"].parent.mkdir(parents=True)
    usage["cache"].write_text(json.dumps({**cache_of(1000.0, NOW_TS), "week_cost": "lots"}))
    assert run() == 0
    assert "Plan week: unreadable usage cache" in capsys.readouterr().out
    c = json.loads((usage["tmp"] / "config.json").read_text())
    c["prompts"]["usage"]["week_starts"] = "someday"
    (usage["tmp"] / "config.json").write_text(json.dumps(c))
    usage["cache"].write_text(json.dumps(cache_of(21.4 * 70, NOW_TS)))
    assert run() == 0
    assert "≈ 70% used" in capsys.readouterr().out  # an unknown week start reads as Sunday
