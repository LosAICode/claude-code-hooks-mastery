"""CC133: the usage report counts tokens per (model, effort) and checks the "Opus at medium writes code" rule.

Effort comes from the transcript line's ``effort``, then a subagent's ``agent-<id>.meta.json`` ``effort``, else ``-``.
Cost per (model, effort) is the model's ccusage cost split by call units. Fixture transcripts under ``tmp_path``."""
import json
from datetime import datetime

import pytest
import token_usage_report as tur
import usage_cache as uc

WEEK = "2026-11-01"  # a Sunday
OPUS, FABLE = "claude-opus-5-5", "claude-fable-5-1"
OLD_KEYS = {"week_start", "generated", "calls", "sessions", "main_sessions", "helper_sessions", "avg_context",
            "max_context", "pct_calls_over_300k", "pct_calls_over_400k", "sessions_past_300k",
            "helper_share_of_cache_reads", "cache_read", "output", "output_by_model", "cache_reads_per_output_token",
            "cost", "cost_by_model", "dollars_per_1m_output", "dollars_per_percent", "plan_pct"}
REAL_RULE_BUILD = getattr(tur, "rule_build", None)  # before the autouse fixture replaces it


def call(when, msg_id, model=OPUS, effort=None, inp=0, read=0, create=0, out=0, tools=()):
    entry = {"type": "assistant", "timestamp": when, "requestId": "r-" + msg_id,
             "message": {"id": msg_id, "model": model, "role": "assistant",
                         "content": [{"type": "tool_use", "id": f"{msg_id}-{i}", "name": n, "input": inp_}
                                     for i, (n, inp_) in enumerate(tools)],
                         "usage": {"input_tokens": inp, "cache_read_input_tokens": read,
                                   "cache_creation_input_tokens": create, "output_tokens": out}}}
    if effort:
        entry["effort"] = effort
    return entry


def write(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in entries))
    return path


def projects(tmp_path):
    root = tmp_path / "projects"
    write(root / "-opt-x" / "sess-a.jsonl", [
        call("2026-11-02T10:00:00Z", "m1", effort="medium", inp=10, read=1_000, create=90, out=100,
             tools=[("Edit", {"file_path": "/w/a.py"})]),
        call("2026-11-02T10:01:00Z", "m2", effort="high", inp=20, read=2_000, out=200,
             tools=[("Agent", {"subagent_type": "builder", "effort": "medium", "model": "opus", "prompt": "x"}),
                    ("Edit", {"file_path": "/w/README.md"}),  # a doc: not code
                    ("Edit", {"file_path": "/w/c.py"})]),
        call("2026-11-02T10:02:00Z", "m3", model=FABLE, inp=5, read=500, create=5, out=50,
             tools=[("Agent", {"subagent_type": "Explore", "prompt": "find"}),  # read-only: not counted
                    ("Agent", {"prompt": "general"}),  # no type = general-purpose = code-writing
                    ("Task", {"subagent_type": "builder", "effort": "high", "model": "sonnet", "prompt": "y"}),
                    ("Write", {"file_path": "/w/f.py"})]),
        call("2026-11-02T10:03:00Z", "syn", model="<synthetic>", effort="medium"),
        call("2026-10-20T10:00:00Z", "early", effort="low", inp=999, out=999,
             tools=[("Edit", {"file_path": "/w/old.py"})]),  # before the week
    ])
    sub = root / "-opt-x" / "sess-a" / "subagents"
    write(sub / "agent-x.jsonl", [
        call("2026-11-02T11:00:00Z", "s1", inp=10, read=3_000, out=300, tools=[("Write", {"file_path": "/w/b.py"})])])
    (sub / "agent-x.meta.json").write_text(json.dumps({"agentType": "builder", "model": "opus", "effort": "medium"}))
    write(sub / "agent-y.jsonl", [call("2026-11-02T11:05:00Z", "s2", inp=1, read=100, out=10)])
    (sub / "agent-y.meta.json").write_text(json.dumps({"agentType": "code-reviewer"}))
    return root


def week_cache():
    return {"week_start": WEEK, "days": [{"date": "2026-11-02", "models": {OPUS: 381.35, FABLE: 10.0}}]}


def digest(tmp_path, cache=None):
    start = datetime.strptime(WEEK, "%Y-%m-%d")
    return tur.week_digest({"dollars_per_percent": 21.4}, start, cache, projects(tmp_path))


@pytest.fixture(autouse=True)
def fixed_rule(monkeypatch):
    monkeypatch.setattr(tur, "rule_build", lambda: (OPUS, "medium"))
    monkeypatch.setattr(tur, "filed_week", lambda lo, hi: None)


def by_key(d):
    return {(r["model"], r["effort"]): r for r in d["by_model_effort"]}


def test_table_rows_per_model_and_effort_with_the_meta_fallback(tmp_path):
    rows = by_key(digest(tmp_path))
    assert set(rows) == {(OPUS, "medium"), (OPUS, "high"), (FABLE, "-"), (OPUS, "-")}  # no <synthetic>
    assert {k: (r["turns"], r["input"], r["output"], r["cache_read"]) for k, r in rows.items()} == {
        (OPUS, "medium"): (2, 110, 400, 4_000),  # m1 + the subagent whose meta says medium
        (OPUS, "high"): (1, 20, 200, 2_000),
        (FABLE, "-"): (1, 10, 50, 500),
        (OPUS, "-"): (1, 1, 10, 100)}  # a meta without effort
    assert all(r["cost"] is None for r in rows.values())  # no cache: no cost


def test_totals_match_the_digest_less_synthetic(tmp_path):
    d = digest(tmp_path)
    assert sum(r["turns"] for r in d["by_model_effort"]) == d["calls"] - 1
    assert sum(r["output"] for r in d["by_model_effort"]) == d["output"]
    assert sum(r["cache_read"] for r in d["by_model_effort"]) == d["cache_read"]


def test_cost_is_the_models_cost_split_by_call_units(tmp_path):
    d = digest(tmp_path, week_cache())
    rows = by_key(d)
    # opus units: m1 722.5 + s1 1810 (medium), m2 1220 (high), s2 61 (-) = 3813.5 for $381.35
    assert rows[(OPUS, "medium")]["cost"] == pytest.approx(253.25)
    assert rows[(OPUS, "high")]["cost"] == pytest.approx(122.0)
    assert rows[(OPUS, "-")]["cost"] == pytest.approx(6.10)
    assert rows[(FABLE, "-")]["cost"] == pytest.approx(10.0)
    assert (d["by_model_effort"][0]["model"], d["by_model_effort"][0]["effort"]) == (OPUS, "medium")  # by cost


def test_rule_counts_code_edits_and_agent_calls(tmp_path):
    rule = digest(tmp_path)["rule"]
    assert (rule["build_model"], rule["build_effort"]) == (OPUS, "medium")
    code = rule["code"]
    assert (code["sessions"], code["edits"]) == (2, 4)  # sess-a and agent-x; the doc and the early edit left out
    assert code["on_rule"] == {"sessions": 2, "edits": 2}
    assert code["other_effort"] == {"high": {"sessions": 1, "edits": 1}}
    assert code["other_model"] == {FABLE: {"sessions": 1, "edits": 1}}
    agents = rule["agents"]
    assert agents["calls"] == 3
    assert agents["with_effort"] == {"medium": 1, "high": 1} and agents["without_effort"] == 1
    assert agents["model"] == {"opus": 1, "other": 1, "not named": 1}


def test_a_tool_call_repeated_in_another_file_counts_once(tmp_path):
    root = projects(tmp_path)
    write(root / "-opt-x" / "sess-copy.jsonl", [  # a resumed copy repeats sess-a's first call, tool ids included
        call("2026-11-02T10:00:00Z", "m1", effort="medium", inp=10, read=1_000, create=90, out=100,
             tools=[("Edit", {"file_path": "/w/a.py"})]),
        call("2026-11-02T12:00:00Z", "new", effort="medium", inp=1, read=10, out=1)])  # its own new call
    start = datetime.strptime(WEEK, "%Y-%m-%d")
    rule = tur.week_digest({"dollars_per_percent": 21.4}, start, None, root)["rule"]
    assert rule["code"]["edits"] == 4 and rule["code"]["on_rule"]["edits"] == 2


def test_rule_build_comes_from_the_conductor_config_and_falls_back_to_opus_medium(monkeypatch):
    import prompt_conduct as pcd

    monkeypatch.setattr(pcd, "config", lambda spec: {"build_model": "claude-opus-6", "build_effort": "high"})
    assert REAL_RULE_BUILD() == ("claude-opus-6", "high")
    monkeypatch.setattr(pcd, "config", lambda spec: (_ for _ in ()).throw(RuntimeError("no config")))
    assert REAL_RULE_BUILD() == (OPUS, "medium")


def test_cli_week_json_has_the_new_keys_and_every_old_one(tmp_path, monkeypatch, capsys):
    root = projects(tmp_path)
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps(week_cache()))
    monkeypatch.setattr(uc, "usage_cfg", lambda: {"cache": str(cache), "dollars_per_percent": 21.4})
    assert tur.main(["--week", WEEK, "--json", "--projects", str(root)]) == 0
    d = json.loads(capsys.readouterr().out)
    assert set(d) == OLD_KEYS | {"by_model_effort", "rule"}
    assert d["calls"] == 6 and d["output"] == 660 and d["cost"] == pytest.approx(391.35)
    assert d["cost_by_model"] == {OPUS: 381.35, FABLE: 10.0}
    assert tur.main(["--week", WEEK, "--projects", str(root)]) == 0
    text = capsys.readouterr().out
    assert "by model and effort" in text and "code-writing agent calls" in text and "$253.25" in text


def test_days_prints_the_table_and_rule_without_cost(tmp_path, capsys):
    root = tmp_path / "p"
    now = datetime.now().astimezone().isoformat()
    write(root / "s.jsonl", [call(now, "n1", effort="medium", inp=1, read=1_000, out=10,
                                  tools=[("Edit", {"file_path": "/w/a.py"})])])
    assert tur.main(["--days", "7", "--projects", str(root)]) == 0
    out = capsys.readouterr().out
    assert "1 API calls" in out and "by model and effort" in out and "code written" in out
    line = next(x for x in out.splitlines() if "claude-opus-5-5" in x and "medium" in x)
    assert line.rstrip().endswith("-")  # no cost in --days


def test_an_old_digest_renders_as_before(tmp_path):
    d = digest(tmp_path, week_cache())
    old = {k: v for k, v in d.items() if k in OLD_KEYS}
    old_text, new_text = tur.render_digest(old), tur.render_digest(d)
    assert "by model and effort" not in old_text and "rule" not in old_text
    assert new_text.startswith(old_text + "\n") and "by model and effort" in new_text
