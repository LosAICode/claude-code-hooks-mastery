"""2026-12-04: the status line shows the real context in tokens, against the point where it compacts.

Claude Code's ``used_percentage`` came in at 30.0 for a 92k context (92k of the 300k ``autoCompactWindow``), and the
line multiplied it by the 1M ``context_window_size``: "~700.0k left" when about 208k was left before compaction. The
line now counts ``current_usage`` itself and measures it against the smaller of the window and ``autoCompactWindow``."""
import importlib.util
import json
from pathlib import Path

import pytest

LINE = Path(__file__).resolve().parent.parent / ".claude" / "status_lines" / "status_line_v6.py"


def status_line():
    spec = importlib.util.spec_from_file_location("status_line_v6_ctx", LINE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def stdin(usage, pct=30.0, size=1_000_000):
    return {"model": {"display_name": "Opus 5.5"}, "session_id": "abcd1234",
            "context_window": {"used_percentage": pct, "context_window_size": size, "current_usage": usage}}


USAGE_92K = {"input_tokens": 431, "cache_creation_input_tokens": 2000, "cache_read_input_tokens": 90000,
             "output_tokens": 500}


@pytest.fixture
def home(tmp_path, monkeypatch):
    h, proj = tmp_path / "home", tmp_path / "proj"
    (h / ".claude").mkdir(parents=True)
    (proj / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    return h, proj


def settings(d, **kw):
    (d / ".claude" / "settings.json").write_text(json.dumps(kw))


def test_counts_tokens_against_the_compact_window(home):
    settings(home[0], autoCompactWindow=300000)
    line = status_line().generate_status_line(stdin(USAGE_92K))
    assert "92.4k / 300.0k" in line
    assert "30.8%" in line
    assert "~207.6k left" in line
    assert "700" not in line


def test_project_setting_wins_over_user_setting(home):
    settings(home[0], autoCompactWindow=300000)
    settings(home[1], autoCompactWindow=400000)
    assert "92.4k / 400.0k" in status_line().generate_status_line(stdin(USAGE_92K))


def test_no_compact_setting_uses_the_window(home):
    line = status_line().generate_status_line(stdin(USAGE_92K, size=200000))
    assert "92.4k / 200.0k" in line and "46.2%" in line and "~107.6k left" in line


def test_compact_window_larger_than_the_window_is_capped(home):
    settings(home[0], autoCompactWindow=300000)
    assert "92.4k / 200.0k" in status_line().generate_status_line(stdin(USAGE_92K, size=200000))


def test_before_the_first_call_shows_zero(home):
    settings(home[0], autoCompactWindow=300000)
    line = status_line().generate_status_line(stdin(None, pct=0))
    assert "0 / 300.0k" in line and "0.0%" in line and "~300.0k left" in line
