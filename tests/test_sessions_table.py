import time
from datetime import datetime

import sessions


def iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


NOW = time.time()


def s(sid, state, seen_ago, **kw):
    return {"session_id": sid, "state": state, "last_seen": iso(NOW - seen_ago), **kw}


def test_newest_first_and_old_ended_hidden():
    rows = [s("old-ended", "ended", 25 * 3600), s("a-recent", "working", 10), s("b-older", "idle", 600),
            s("c-ended", "ended", 3600)]
    shown = [r["session_id"] for r in sessions.visible(rows, NOW, show_all=False)]
    assert shown == ["a-recent", "b-older", "c-ended"]
    shown_all = [r["session_id"] for r in sessions.visible(rows, NOW, show_all=True)]
    assert shown_all[-1] == "old-ended"


def test_stale_when_not_seen_for_2h_and_not_ended():
    assert sessions.display_state(s("x", "working", 2 * 3600 + 5), NOW) == "stale?"
    assert sessions.display_state(s("x", "ended", 5 * 3600), NOW) == "ended"
    assert sessions.display_state(s("x", "waiting_on_owner", 60), NOW) == "WAITING ON YOU"


def test_render_has_summary_task_branch_and_commit():
    rows = [s("12345678abcdef", "waiting_on_owner", 30, task="/opt/p/Documentation/Prompts/Task-A.md",
              worktree="/var/lib/wt/feature-x", branch="feature-x", last_commit="abc123def feat: thing"),
            s("87654321", "idle", 90)]
    out = sessions.render(rows, NOW)
    assert out.splitlines()[0] == "2 live sessions · 1 waiting on you"
    line = out.splitlines()[3]
    assert line.startswith("12345678  WAITING ON YOU")
    assert "Prompts/Task-A.md" in line and "wt/feature-x @feature-x" in line and "abc123def feat: thing" in line


def test_empty_table():
    assert "(no sessions)" in sessions.render([], NOW)


def test_prompt_column_shows_module_and_id():
    rows = [s("12345678abcdef", "working", 30, task="Run x", prompt_file="docs/P/Alpha/Alpha-A1-First.md"),
            s("87654321", "idle", 90, prompt_file="docs/P/Alpha/Unknown-File.md"), s("abcdabcd", "idle", 99)]
    labels = {"docs/P/Alpha/Alpha-A1-First.md": "alpha/A1"}
    out = sessions.render(rows, NOW, labels)
    header = out.splitlines()[2]
    assert header.index("task") < header.index("prompt") < header.index("worktree")
    lines = out.splitlines()
    assert "alpha/A1" in lines[3] and "Unknown-File.md" in lines[4]


def test_loader_is_the_prompt_center_one():
    import prompt_center

    assert sessions.load_sessions is prompt_center.load_sessions
    assert not hasattr(sessions, "load_all")


def test_prompt_labels_follow_moved_paths():
    class P:
        def __init__(self, rel, module, ident, name):
            self.rel, self.module, self.id, self.name = rel, module, ident, name

    index = [P("docs/P/Alpha/Completed/Alpha-A1-First.md", "alpha", "A1", "Alpha-A1-First.md")]
    moved = {"docs/P/Alpha/Alpha-A1-First.md": "docs/P/Alpha/Completed/Alpha-A1-First.md"}
    labels = sessions.prompt_labels(["docs/P/Alpha/Alpha-A1-First.md", "docs/P/x.md"], index, moved)
    assert labels == {"docs/P/Alpha/Alpha-A1-First.md": "alpha/A1"}


def test_model_column_shows_model_and_effort_from_the_usage_cache():  # CC133
    cache = {"sessions": {"12345678abcdef": {"last": {"ctx": 1, "model": "claude-opus-5-5", "effort": "medium"}},
                          "87654321": {"last": {"ctx": 1, "model": "claude-fable-5-1"}},
                          "abcdabcd": {"last": None}, "bad": "x"}}
    models = sessions.model_labels(cache)
    assert models == {"12345678abcdef": "opus/medium", "87654321": "fable"}
    assert sessions.model_labels(None) == {} == sessions.model_labels({"sessions": "x"})
    rows = [s("12345678abcdef", "working", 30, task="Run x"), s("abcdabcd", "idle", 99)]
    out = sessions.render(rows, NOW, models=models)
    header = out.splitlines()[2]
    assert header.index("seen") < header.index("model") < header.index("task")
    assert "opus/medium" in out.splitlines()[3] and "opus" not in out.splitlines()[4]


def test_model_labels_never_raise_without_a_cache(monkeypatch):  # CC133
    import usage_cache as uc

    monkeypatch.setattr(uc, "usage_cfg", lambda: (_ for _ in ()).throw(RuntimeError("no config")))
    assert sessions.load_models() == {}
