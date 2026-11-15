# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC34: a claim or a status change never silently undoes someone's work. A `run` paste claims, takes over or says who
holds it; `set` refuses a backward move without --force and a changed status with --expect-status; --add-note appends
and a replacing --notes prints what it replaced; a second claim names the first; the worktree hook reads a claim in
the same command."""
import json
from pathlib import Path

import pytest

import prompt_center as pc
import session_tracker as st
from conftest import commit_file, git, write_config
from test_command_center_cc18 import add, out_of
from test_prompt_join import NOW, session, write_sessions
from test_prompt_status_folders import ROOT, run, tree  # noqa: F401  (tree: fixture)

SID = "cc340000-0000-0000-0000-000000000001"
LIVE = "live3434-0000-0000-0000-000000000002"
GONE = "gone3434-0000-0000-0000-000000000003"
P = "docs/Prompts/ops"
HANDOVER = f"{P}/Ops-CC90-Handover.md"
HELD = f"{P}/Ops-CC91-Held.md"
FREE = f"{P}/Ops-CC92-Free.md"
OTHER = f"{P}/Ops-CC93-Other.md"
DONE = f"{P}/Ops-CC94-Done.md"


def meta(repo, rel):
    return pc.parse_frontmatter((Path(repo) / rel).read_text())[0]


# --- the hook's `run` path (Do 2) ---------------------------------------------------------------------------


@pytest.fixture
def hook(tmp_path, tracker_env):
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    prompts = {
        HANDOVER: f"module: ops\nid: CC90\nstatus: on-main\nsession_id: {GONE}",
        HELD: f"module: ops\nid: CC91\nstatus: running\nsession_id: {LIVE}\nupdated: \"2026-11-13T17:58:00-05:00\"",
        FREE: "module: ops\nid: CC92\nstatus: pending",
        OTHER: "module: ops\nid: CC93\nstatus: pending",
        DONE: "module: ops\nid: CC94\nstatus: done",
    }
    for rel, fm in prompts.items():
        commit_file(r, rel, f"---\n{fm}\n---\n# {rel}\n", rel, when="2026-11-13T08:00:00")
    write_config(tmp_path, {"prompts": {"repo": str(r), "root": "docs/Prompts", "gate": True, "commit_claims": True,
                                        "claim_verbs": ["run", "execute", "start"]}})
    now = st.now_iso()
    write_sessions(tracker_env, [{"session_id": LIVE, "state": "working", "last_seen": now},
                                 {"session_id": SID, "state": "working", "last_seen": now}])
    return r


def say(text, sid=SID):
    notice = st.track("UserPromptSubmit", {"session_id": sid, "cwd": "/elsewhere", "prompt": text})
    return notice, st.load_session(sid)


def test_a_run_of_a_handover_prompt_whose_session_is_gone_takes_it_over(hook):
    notice, s = say(f"run {HANDOVER}")
    m = meta(hook, HANDOVER)
    assert m["status"] == "on-main" and m["session_id"] == SID and m["previous_sessions"] == [GONE]
    assert s["prompt_file"] == HANDOVER and s["prompt_claimed"] is True and s["prompt_prev_status"] == "on-main"
    assert git(hook, "log", "-1", "--format=%s") == "docs(prompts): ops CC90 taken over (cc340000)"
    assert notice and "taken over" in notice


def test_a_run_of_a_live_holders_prompt_says_who_and_leaves_the_session_free(hook):
    notice, s = say(f"run {HELD}")
    assert meta(hook, HELD)["session_id"] == LIVE
    assert notice and "held by live live3434 since 2026-11-13T17:58:00-05:00: claim refused" in notice
    assert not s.get("prompt_file") and not s.get("prompt_claimed")
    assert s["prompt_mentioned"] == HELD
    _, s = say(f"run {FREE}")  # free to claim the next one (the CC8 gate is not shut by the refusal)
    assert s["prompt_file"] == FREE and meta(hook, FREE)["status"] == "running"


def test_a_message_naming_two_prompts_claims_none_and_lists_each(hook):
    notice, s = say(f"run these prompts in parallel\n{FREE}\n{OTHER}")
    assert meta(hook, FREE)["status"] == "pending" and meta(hook, OTHER)["status"] == "pending"
    assert not s.get("prompt_file")
    assert notice and "claims none" in notice
    for ref in ("ops/CC92", "ops/CC93"):
        assert f"command_center.py claim {ref} --session {SID[:8]}" in notice


def test_a_run_of_a_done_prompt_claims_nothing_and_says_so(hook):
    notice, s = say(f"run {DONE}")
    assert meta(hook, DONE)["status"] == "done"
    assert not s.get("prompt_file") and notice and "ops CC94 is done" in notice


def test_a_hook_claim_names_another_prompt_this_session_still_runs(hook):
    commit_file(hook, f"{P}/Ops-CC95-Mine.md", f"---\nmodule: ops\nid: CC95\nstatus: running\nsession_id: {SID}\n---\n#\n",
                "mine", when="2026-11-13T08:00:00")
    notice, s = say(f"run {FREE}")
    assert s["prompt_file"] == FREE
    assert notice and "also runs ops/CC95" in notice and meta(hook, f"{P}/Ops-CC95-Mine.md")["status"] == "running"


# --- set: backward moves and a changed status (Do 3) ----------------------------------------------------------------


@pytest.mark.parametrize("old,new", [("superseded", "running"), ("superseded", "on-main"), ("done", "running"),
                                     ("skipped", "pending"), ("deployed", "running"), ("on-main", "pending")])
def test_set_refuses_a_backward_move_without_force(tree, capsys, old, new):
    rel = add(tree, "Zeta", "B1", old)
    capsys.readouterr()
    assert run("set", "zeta/B1", new, "--no-commit") == 2
    assert "--force" in capsys.readouterr().err
    assert meta(tree, rel)["status"] == old


def test_set_force_moves_back_and_records_why(tree, capsys):
    rel = add(tree, "Zeta", "B2", "superseded", notes="by B3")
    out = out_of(capsys, "set", "zeta/B2", "running", "--force", "owner reopened it", "--no-commit")
    m = meta(tree, rel)
    assert m["status"] == "running" and "superseded → running" in out
    assert m["notes"].startswith("by B3; ") and "forced superseded → running: owner reopened it" in m["notes"]


@pytest.mark.parametrize("old,new", [("on-main", "deployed"), ("running", "pending"),
                                     ("blocked", "running")])  # CC41: on-branch → pending is a move back now
def test_set_lets_forward_and_handback_moves_through(tree, capsys, old, new):
    rel = add(tree, "Zeta", "B4", old)
    out_of(capsys, "set", "zeta/B4", new, "--no-commit")
    assert meta(tree, rel)["status"] == new


def test_expect_status_refuses_when_the_status_changed(tree, capsys):
    rel = add(tree, "Zeta", "B5", "blocked")
    capsys.readouterr()
    assert run("set", "zeta/B5", "running", "--expect-status", "pending", "--no-commit") == 2
    assert "blocked, not pending" in capsys.readouterr().err
    assert meta(tree, rel)["status"] == "blocked"
    out_of(capsys, "set", "zeta/B5", "running", "--expect-status", "blocked", "--no-commit")
    assert meta(tree, rel)["status"] == "running"


# --- notes (Do 4) -----------------------------------------------------------------------------------------------


def test_add_note_appends_a_dated_line(tree, capsys):
    rel = add(tree, "Zeta", "N1", "running", notes="migration m42 applied")
    out_of(capsys, "set", "zeta/N1", "on-main", "--add-note", "tests 12/12", "--no-commit")
    assert meta(tree, rel)["notes"] == f"migration m42 applied; {NOW:%Y-%m-%d}: tests 12/12"


def test_add_note_on_a_prompt_with_no_notes(tree, capsys):
    rel = add(tree, "Zeta", "N2", "running")
    out_of(capsys, "set", "zeta/N2", "running", "--add-note", "half way", "--no-commit")
    assert meta(tree, rel)["notes"] == f"{NOW:%Y-%m-%d}: half way"


def test_a_replacing_notes_prints_the_old_notes_in_full(tree, capsys):
    old = "migration m42 applied; " + "x" * 200 + " END"
    rel = add(tree, "Zeta", "N3", "running", notes=old)
    out = out_of(capsys, "set", "zeta/N3", "running", "--replace-notes", "fresh", "--no-commit")  # CC41
    assert f"notes replaced; the old notes were: {old}" in out
    assert meta(tree, rel)["notes"] == "fresh"


def test_notes_and_add_note_together_are_refused(tree, capsys):
    add(tree, "Zeta", "N4", "running")
    with pytest.raises(SystemExit):
        run("set", "zeta/N4", "running", "--notes", "a", "--add-note", "b")


# --- one running prompt per session (Do 5) ---------------------------------------------------------------------


def test_a_second_claim_warns_and_names_the_first(tree, capsys, tmp_path):
    write_sessions(tmp_path / "tracker", [session(SID)])
    first = add(tree, "Zeta", "HF14", "running", session_id=SID)
    second = add(tree, "Zeta", "HF16", "pending")
    out = out_of(capsys, "claim", "zeta/HF16", "--session", SID, "--no-commit")
    assert meta(tree, second)["status"] == "running" and meta(tree, first)["status"] == "running"
    assert "also runs zeta/HF14" in out and "set zeta/HF14 on-branch" in out


def test_a_first_claim_does_not_warn(tree, capsys, tmp_path):
    write_sessions(tmp_path / "tracker", [session(SID)])
    add(tree, "Zeta", "HF17", "pending")
    assert "also runs" not in out_of(capsys, "claim", "zeta/HF17", "--session", SID, "--no-commit")


# --- the worktree hook (Do 6) ---------------------------------------------------------------------------------


@pytest.fixture
def wt(hook, tmp_path):
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["worktree_root"] = "/var/lib/wts"
    return c


def ask(cfg, command, sid=SID):
    return st.worktree_name_gate({"session_id": sid, "cwd": "/opt/x", "tool_input": {"command": command}}, cfg)


CC = "python3 /opt/claude-code-hooks-mastery/scripts/command_center.py"


@pytest.mark.parametrize("claim", [f"{CC} claim ops/CC92 --session {SID[:8]}", f"{CC} run {FREE}",
                                   f"cd /opt/x && {CC} claim CC92"])
def test_a_claim_in_the_same_command_names_the_worktree(wt, claim):
    assert ask(wt, f"{claim}; git worktree add -b ops-cc92-x /var/lib/wts/ops-cc92-x main") is None
    why = ask(wt, f"{claim} && git worktree add -b x /var/lib/wts/ng_x main")
    assert why and "/var/lib/wts/ops-cc92-<what>" in why


def test_no_claim_anywhere_says_run_the_claim_first(wt):
    why = ask(wt, "git worktree add -b x /var/lib/wts/ops-cc92-x main")
    assert why and "run the claim as its own step first" in why


def test_a_stale_prompt_file_is_dropped_and_not_used(wt, tracker_env):
    s = st.load_session(SID)
    s.update(prompt_file=HELD, prompt_claimed=True)  # CC91 is held by LIVE now, not by this session
    st.write_session(s)
    why = ask(wt, "git worktree add -b ops-cc91-x /var/lib/wts/ops-cc91-x main")
    assert why and "ops-cc91-<what>" not in why
    s = st.load_session(SID)
    assert not s.get("prompt_file") and not s.get("prompt_claimed")


def test_a_prompt_this_session_holds_still_names_the_worktree(wt, hook):
    s = st.load_session(SID)
    s.update(prompt_file=FREE, prompt_claimed=True)
    st.write_session(s)
    pc.write_meta(hook / FREE, {"status": "running", "session_id": SID})
    assert ask(wt, "git worktree add -b ops-cc92-x /var/lib/wts/ops-cc92-x main") is None
    assert st.load_session(SID)["prompt_file"] == FREE
