"""CC59: ``cc ask`` / ``cc asks`` and the review-pending deploy-ready check.

A background session (CC60's coordinator sets ``CC_CONDUCTOR=1``) cannot stop at a dialog: it records what it needs
from the owner in ``<tracker>/asks.jsonl`` and ends its turn. An open review ask on a prompt main would ship keeps
``deploy-ready`` at WAIT (owner 11-27: sign-off comes before shipping). Store tests use the conftest tmp tracker; the
CLI and deploy-ready tests reuse the CC9 box (two on-main prompts, fakes first on PATH)."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json
import threading

import pytest

try:
    import prompt_asks as pa
except ImportError:  # before CC59: the tests fail one by one, not at collection
    pa = None
from test_command_center_cc9 import LIVE_SID, box, fakebin, run, write_prompt  # noqa: F401

NOW = 1764277200.0  # 2026-11-27 16:00 EST


# --- the store ----------------------------------------------------------------------------------------------------

def test_add_writes_a_row_and_it_is_open(tracker_env):
    row = pa.add("ops/CC99", "sid-0001-aaaa", "plan", file="/x/plan.md", now=NOW)
    assert set(row) == {"id", "at", "prompt", "session_id", "kind", "text", "file", "cost_credits", "answer",
                        "answer_kind", "answered_at", "applied_at"}
    assert (row["prompt"], row["kind"], row["file"], row["answer_kind"]) == ("ops/CC99", "plan", "/x/plan.md", None)
    assert [r["id"] for r in pa.load()] == [row["id"]] == [r["id"] for r in pa.open_asks()]
    assert (tracker_env / "asks.jsonl").exists()


def test_answer_closes_it(tracker_env):
    row = pa.add("ops/CC99", "sid-0001-aaaa", "question", text="which unit?", now=NOW)
    got = pa.answer(row["id"], "the web one", "approve", now=NOW + 60)
    assert (got["answer"], got["answer_kind"]) == ("the web one", "approve") and got["answered_at"]
    assert pa.open_asks() == []
    assert pa.load()[0]["answer"] == "the web one"


def test_a_bad_kind_or_answer_kind_is_refused(tracker_env):
    with pytest.raises(ValueError):
        pa.add("ops/CC99", "sid-0001-aaaa", "deploy", text="x")
    row = pa.add("ops/CC99", "sid-0001-aaaa", "plan", text="x")
    with pytest.raises(ValueError):
        pa.answer(row["id"], "ok", "yes")
    with pytest.raises(LookupError):
        pa.answer("nope", "ok", "approve")


def test_a_corrupt_line_is_skipped(tracker_env):
    pa.add("ops/CC99", "sid-0001-aaaa", "plan", text="a", now=NOW)
    with open(tracker_env / "asks.jsonl", "a") as fh:
        fh.write('{"id": "torn", "kin\n[1, 2]\n')
    pa.add("ops/CC98", "sid-0001-aaaa", "plan", text="b", now=NOW + 1)
    assert [r["prompt"] for r in pa.load()] == ["ops/CC99", "ops/CC98"]


def test_an_unreadable_store_reads_empty(tracker_env):
    tracker_env.mkdir(parents=True, exist_ok=True)
    (tracker_env / "asks.jsonl").mkdir()  # a directory where the file should be
    assert pa.load() == [] and pa.open_asks() == [] and pa.review_pending(["ops/CC99"]) == {}


def test_concurrent_adds_keep_every_row(tracker_env):
    def worker(n):
        for i in range(10):
            pa.add(f"ops/W{n}", "sid-0001-aaaa", "question", text=str(i))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(pa.load()) == 40 and len({r["id"] for r in pa.load()}) == 40


def test_the_newest_review_decides(tracker_env):
    first = pa.add("ops/CC99", "sid-0001-aaaa", "review", text="v1", now=NOW)
    got = pa.review_pending(["ops/CC99", "ops/CC98"])
    assert list(got) == ["ops/CC99"] and got["ops/CC99"]["id"] == first["id"]
    pa.answer(first["id"], "tighten the copy", "change", now=NOW + 60)
    assert pa.review_pending(["ops/CC99"])["ops/CC99"]["answer_kind"] == "change"  # changes asked: still not signed off
    second = pa.add("ops/CC99", "sid-0002-bbbb", "review", text="v2", now=NOW + 120)
    assert pa.review_pending(["ops/CC99"])["ops/CC99"]["id"] == second["id"]
    pa.answer(second["id"], "", "approve", now=NOW + 180)
    assert pa.review_pending(["ops/CC99"]) == {}
    pa.add("ops/CC99", "sid-0002-bbbb", "plan", text="a plan ask is no review", now=NOW + 240)
    assert pa.review_pending(["ops/CC99"]) == {}


# --- cc ask / cc asks ---------------------------------------------------------------------------------------------

def test_ask_takes_the_prompt_from_this_sessions_claim(box, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    assert run("ask", "review", "--text", "screenshots in /x") == 0
    out = capsys.readouterr().out
    assert "written: ask " in out and "agents/A1 review" in out
    (row,) = pa.load()
    assert (row["prompt"], row["session_id"], row["kind"], row["text"]) == ("agents/A1", LIVE_SID, "review",
                                                                           "screenshots in /x")


def test_ask_with_no_claim_is_refused(box, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSION_ID", "cccc3333-0000-0000-0000-000000000003")
    assert run("ask", "plan", "--text", "x") == 2
    assert "holds no prompt" in capsys.readouterr().err and pa.load() == []


def test_a_conductor_session_without_a_claim_asks_for_the_prompt_it_was_given(box, capsys, monkeypatch):
    """CC61 live 11-28: a resumed copy has a new id and no claim yet; the conductor names its prompt in the env."""
    monkeypatch.setenv("CLAUDE_SESSION_ID", "cccc3333-0000-0000-0000-000000000003")
    monkeypatch.setenv("CC_CONDUCTOR", "1")
    monkeypatch.setenv("CC_CONDUCTOR_PROMPT", "agents/A1")
    assert run("ask", "question", "--text", "dontAsk refused the test runner") == 0
    (row,) = pa.load()
    assert (row["prompt"], row["session_id"]) == ("agents/A1", "cccc3333-0000-0000-0000-000000000003")
    monkeypatch.setenv("CC_CONDUCTOR_PROMPT", "agents/NOPE")
    assert run("ask", "question", "--text", "x") == 2 and len(pa.load()) == 1
    monkeypatch.delenv("CC_CONDUCTOR")
    monkeypatch.setenv("CC_CONDUCTOR_PROMPT", "agents/A1")
    assert run("ask", "question", "--text", "x") == 2 and len(pa.load()) == 1  # only under the conductor


NEW_SID, OLD_SID = "cccc3333-0000-0000-0000-000000000003", "dddd4444-0000-0000-0000-000000000004"


@pytest.fixture
def unclaimed(box, tmp_path, monkeypatch, tracker_env):
    """CC95: a conductor session the daemon runs: no claim and no ``CC_CONDUCTOR_PROMPT``. Returns a writer of its
    conductor entry and its job file."""
    monkeypatch.setenv("CLAUDE_SESSION_ID", NEW_SID)
    monkeypatch.setenv("CC_CONDUCTOR", "1")
    job = tmp_path / "job"
    job.mkdir()
    monkeypatch.setenv("CLAUDE_JOB_DIR", str(job))

    def write(sid=None, retired=(), job_sid=None, refs=("agents/A1",)):
        entries = {r: {"ref": r, "name": "cc-agents-A1", "sid": sid, "retired": list(retired)} for r in refs}
        tracker_env.mkdir(parents=True, exist_ok=True)
        (tracker_env / "conductor.json").write_text(json.dumps({"sessions": entries}))
        if job_sid:
            (job / "state.json").write_text(json.dumps({"name": "cc-agents-A1", "sessionId": job_sid}))
    return write


@pytest.mark.parametrize("entry", [{"retired": [OLD_SID], "job_sid": NEW_SID}, {"sid": NEW_SID},
                                   {"retired": [NEW_SID]}], ids=["by-name", "by-sid", "by-retired-id"])
def test_an_unclaimed_conductor_session_without_the_variable_asks_under_its_own_prompt(unclaimed, entry):
    unclaimed(**entry)
    assert run("ask", "question", "--text", "dontAsk refused the test runner") == 0
    (row,) = pa.load()
    assert (row["prompt"], row["session_id"]) == ("agents/A1", NEW_SID)


@pytest.mark.parametrize("entry", [{}, {"job_sid": OLD_SID}, {"job_sid": NEW_SID, "refs": ("agents/A1", "agents/A2")}],
                         ids=["no-match", "another-sessions-job-file", "two-entries"])
def test_an_unclaimed_conductor_session_the_conductor_cannot_place_is_refused(unclaimed, entry, capsys):
    unclaimed(**entry)
    assert run("ask", "question", "--text", "x") == 2
    assert "holds no prompt" in capsys.readouterr().err and pa.load() == []


def test_a_hand_session_is_never_placed_by_its_name(unclaimed, monkeypatch):
    unclaimed(job_sid=NEW_SID)
    monkeypatch.delenv("CC_CONDUCTOR")
    assert run("ask", "question", "--text", "x") == 2 and pa.load() == []


def test_ask_cost_needs_a_cost_and_a_file_must_exist(box, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    assert run("ask", "cost", "--text", "a paid proof") == 2
    assert "--cost" in capsys.readouterr().err
    assert run("ask", "plan", "--file", str(tmp_path / "missing.md")) == 2
    assert "no such file" in capsys.readouterr().err
    plan = tmp_path / "plan.md"
    plan.write_text("# plan\n")
    assert run("ask", "plan", "--file", str(plan)) == 0
    assert run("ask", "cost", "--text", "a paid proof", "--cost", "4.5") == 0
    assert [(r["kind"], r["file"], r["cost_credits"]) for r in pa.load()] == [("plan", str(plan), None),
                                                                              ("cost", None, 4.5)]


def test_asks_lists_open_and_json(box, capsys, monkeypatch):
    assert run("asks") == 0
    assert "none" in capsys.readouterr().out
    monkeypatch.setenv("CLAUDE_SESSION_ID", LIVE_SID)
    run("ask", "question", "--text", "which probe?")
    run("ask", "review", "--text", "done, see /x")
    capsys.readouterr()
    pa.answer(pa.load()[0]["id"], "320", "approve")
    assert run("asks", "--open") == 0
    out = capsys.readouterr().out
    assert "done, see /x" in out and "which probe?" not in out
    assert run("asks") == 0
    out = capsys.readouterr().out
    assert "which probe?" in out and "approve: 320" in out
    assert run("asks", "--open", "--json") == 0
    got = json.loads(capsys.readouterr().out)
    assert [a["kind"] for a in got["asks"]] == ["review"]


# --- deploy-ready: review pending ---------------------------------------------------------------------------------

def test_deploy_ready_waits_on_an_open_review_of_a_prompt_it_ships(box, capsys):
    row = pa.add("agents/A1", LIVE_SID, "review", text="after-walk", now=NOW)
    assert run("deploy-ready") == 1
    out = capsys.readouterr().out
    assert "WAIT: agents/A1 review pending" in out
    assert run("deploy-ready", "--json") == 1
    assert any(w.startswith("agents/A1 review pending") for w in json.loads(capsys.readouterr().out)["waits"])
    pa.answer(row["id"], "", "approve")
    assert run("deploy-ready") == 0


def test_a_change_answer_still_waits(box, capsys):
    row = pa.add("agents/A1", LIVE_SID, "review", text="after-walk", now=NOW)
    pa.answer(row["id"], "fix the header", "change")
    assert run("deploy-ready") == 1
    assert "WAIT: agents/A1 review: changes asked" in capsys.readouterr().out


def test_a_review_on_a_prompt_that_does_not_ship_is_no_wait(box, capsys):
    write_prompt(box, "agents/Agents-A3-X.md", {"id": "A3", "status": "pending"})
    pa.add("agents/A3", LIVE_SID, "review", text="x", now=NOW)
    assert run("deploy-ready") == 0
    capsys.readouterr()
