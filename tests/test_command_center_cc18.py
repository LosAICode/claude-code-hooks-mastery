# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC18: /cc says what the owner does (Needs you), then what sessions do (Work queue), in 120 columns."""
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import command_center as cc
import prompt_center as pc
import prompt_requests as pq
from conftest import commit_file
from test_prompt_join import NOW, session, write_sessions
from test_prompt_status_folders import ROOT, run, tree  # noqa: F401  (tree: fixture)


def add(root, folder, ident, status="pending", title="item", **meta):
    lines = [f"status: {status}", f"id: {ident}", *(f"{k}: {v}" for k, v in meta.items())]
    rel = f"{ROOT}/{folder}/Pending/{folder}-{ident}-Item.md"
    commit_file(root, rel, "---\n" + "\n".join(lines) + f"\n---\n# {ident}: {title}\n", ident, when="2020-01-02T00:00:00")
    return rel


def out_of(capsys, *args, code=0):
    capsys.readouterr()
    assert run(*args) == code
    return capsys.readouterr().out


def view_json(capsys):
    return json.loads(out_of(capsys, "--json"))


def tracker():
    return Path(os.environ["SESSION_TRACKER_DIR"])


def section(out, title):
    """The lines of one view section, up to the next blank line."""
    return out.split(f"\n{title}", 1)[1].split("\n\n", 1)[0]


# --- 1. column widths follow the data ---------------------------------------------------------------------------


def test_a_long_module_key_never_runs_into_its_id(tree, capsys):
    add(tree, "Business-Intelligence", "B2")
    add(tree, "Business-Intelligence", "B13", "on-main")
    out = out_of(capsys, "--full")
    assert "business-intelligence B2" in out  # Next up
    assert "business-intelligence/B13" in out  # Top 5
    assert "business-intelligenceB2" not in out and "business-intelligence…" not in out
    assert "business-intelligence [" in out  # Modules
    nxt = out_of(capsys, "next")
    assert "business-intelligence/B2 " in nxt and "business-intelligence…" not in nxt


def test_widths_floor_at_14_and_cap_the_ref_at_28():
    def v(module):
        return SimpleNamespace(prompts=[SimpleNamespace(module=module, id="X1", name="n.md")])

    assert cc.col_widths(v("a" * 40)) == (41, 28)
    assert cc.col_widths(v("ops")) == (14, 7)


# --- 3. ask kinds ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, kind", [
    ("deploy OK", "deploy-ok"),
    ("deploy OK (web ×3; no migration)", "deploy-ok"),
    ("OK the web x3 restart in /cc: it turns the five modules on", "deploy-ok"),
    ("deploy OK, naming the extra-clients billing change", "deploy-ok"),
    ("1 question + deploy OK", "decision"),
    ("**retention decision** + migration + deploy OK", "decision"),
    ("design OK + deploy OK", "decision"),
    ("Should single downloads get text extraction back?", "decision"),
    ("R2 free part proven live. Owed, by you: one real send", "decision"),
    ("02 deployed first", "dependency"),
    ("waits on AF15 landing (AF12 done)", "dependency"),
    ("starts after Security 01 lands on main", "dependency"),
    ("one 0-credit live proof as 322 owed", "proof"),
    ("an owner-approved build", "decision"),
])
def test_ask_kind(text, kind):
    assert cc.ask_kind(text) == kind


# --- 2. the Needs you block -----------------------------------------------------------------------------------------


@pytest.fixture
def owner_items(tree):
    write_sessions(tracker(), [session("live0000-1111"),
                               session("wait0000-2222", state="waiting_on_owner", seen=1,
                                       waiting_reason=cc.GENERIC_WAIT, last_tool="Bash: Commit the analysis update")])
    add(tree, "Zeta", "K", "blocked", needs_owner='"pick one"')
    add(tree, "Zeta", "H", hold='"not this week"')
    add(tree, "Zeta", "D", needs_owner='"which way?"')
    add(tree, "Zeta", "W", needs_owner='"waits on K landing"')
    add(tree, "Zeta", "P", "deployed", needs_owner='"a live proof owed"')
    add(tree, "Zeta", "A", needs_owner='"answered: left"')
    return pq.add("zeta/K", "note", "sess0000-9999")


def test_needs_you_lists_owner_items_in_order_each_with_its_action(owner_items, capsys):
    items = view_json(capsys)["needs_you"]
    assert [(i["kind"], i["ref"]) for i in items] == [
        ("deploy request", "zeta/K"), ("waiting", "(no prompt)"), ("held", "zeta/H"), ("blocked", "zeta/K"),
        ("decision", "zeta/D")]
    assert [i["action"] for i in items] == [
        f"deploy-ready --answer {owner_items['id']}", "answer in session wait0000", 'unhold zeta/H --owner "<your words>"',
        f"run {ROOT}/Zeta/Pending/Zeta-K-Item.md (after your OK)", 'set zeta/D --needs-owner "answered: <your words>"']


def test_the_view_shows_needs_you_numbered_with_arrows_and_drops_inbox_and_blocked(owner_items, capsys):
    out = out_of(capsys, "--full")
    block = section(out, "Needs you (5)")
    assert "   1  deploy request" in block and "   5  decision" in block
    assert "→ deploy-ready --answer" in block and "→ unhold zeta/H" in block
    assert "Inbox:" not in out and "Blocked on owner" not in out


def test_header_counts_exactly_the_needs_you_items_then_sessions_and_work_queue(owner_items, capsys):
    lines = out_of(capsys, "--full").splitlines()
    # CC39: line 1 the stamp + Needs you (the title drops first at 100 columns), line 2 Sessions + Queue
    assert lines[0].endswith(" · Needs you: 1 deploy request · 1 waiting · 1 held · 1 blocked · 1 decision")
    assert lines[1].startswith("Sessions 2 live · ") and "1 waiting" not in lines[1]
    assert " Queue " in lines[1] and "proofs owed" in lines[1]


def test_json_keeps_every_cc17_key_and_adds_needs_you_and_work_queue(owner_items, capsys):
    data = view_json(capsys)
    for key in ("modules", "running", "stalled", "blocked", "sessions", "parked", "stale_branches", "session_counts"):
        assert key in data
    assert {"running", "stalled", "parked", "proofs_owed", "startable"} <= set(data["work_queue"])
    assert data["work_queue"]["proofs_owed"] == 2  # comms C1 + zeta P


def test_a_decision_on_a_prompt_a_live_session_holds_is_answered_there(tree, capsys):
    add(tree, "Zeta", "D", "running", needs_owner='"which way?"', session_id="live0000-1111")
    item = next(i for i in view_json(capsys)["needs_you"] if i["ref"] == "zeta/D")
    assert item["action"] == "answer in session live0000"


def test_a_long_request_note_is_cut_with_where_to_read_it_whole(tree, capsys):
    add(tree, "Zeta", "K", "on-main")
    pq.add("zeta/K", "word " * 40 + "end", None)
    block = section(out_of(capsys, "--full"), "Needs you (1)")
    assert "end" not in block and "(`requests` has it whole)" in block


# --- 5. stale deploy requests -----------------------------------------------------------------------------------------


def test_a_request_for_a_deployed_prompt_is_stale_and_close_stale_closes_it(tree, capsys):
    add(tree, "Zeta", "D", "deployed")
    add(tree, "Zeta", "M", "on-main")
    stale, live = pq.add("zeta/D", "old", None), pq.add("zeta/M", "new", None)
    assert "1 deploy request" in out_of(capsys).splitlines()[0]  # CC39: header line 1
    rows = out_of(capsys, "requests")
    assert "stale (prompt deployed)" in rows.split(stale["id"], 1)[1].splitlines()[0]
    assert "stale" not in rows.split(live["id"], 1)[1].splitlines()[0]
    out_of(capsys, "requests", "--close-stale")
    got = {r["id"]: r for r in pq.load()}
    assert got[stale["id"]]["state"] == "done" and got[stale["id"]]["deploy"] == "by status"
    assert got[live["id"]]["state"] == "open"


def test_deploy_check_apply_closes_stale_requests(tree, capsys, monkeypatch):
    import prompt_deploy as pd

    add(tree, "Zeta", "D", "deployed")
    stale = pq.add("zeta/D", "old", None)
    monkeypatch.setattr(pd, "load_map", lambda spec: {"units": {}})
    monkeypatch.setattr(pd, "check", lambda prompts, umap, history: [])
    monkeypatch.setattr(cc, "render_deploy", lambda results, umap, now: "")
    out_of(capsys, "deploy-check", "--apply", "--no-commit")
    assert {r["id"]: r for r in pq.load()}[stale["id"]]["state"] == "done"


# --- 4. deploy-OK asks clear themselves ----------------------------------------------------------------------------


def test_deploy_check_apply_clears_a_deploy_ok_ask_and_keeps_a_decision(tree):
    ok = add(tree, "Zeta", "O", "on-main", needs_owner='"deploy OK (web x3)"')
    ask = add(tree, "Zeta", "Q", "on-main", needs_owner='"which tier?"')
    view = cc.View(cc.load_config(), NOW.timestamp())
    results = [{"state": "live", "status": "on-main", "rel": rel, "live_since": NOW.timestamp(), "module": "zeta",
                "id": ident, "name": ident} for rel, ident in ((ok, "O"), (ask, "Q"))]
    assert set(cc.apply_live(view, results, no_commit=True)) == {ok, ask}
    metas = {p.id: p.meta for p in pc.scan(cc.load_config())}
    assert metas["O"]["status"] == "deployed" and "needs_owner" not in metas["O"]
    assert metas["Q"]["status"] == "deployed" and metas["Q"]["needs_owner"] == "which tier?"


# --- 3. inbox groups, top, next up, audit ----------------------------------------------------------------------------


def test_inbox_groups_asks_by_kind_and_lists_deploy_oks_the_deploy_answered(tree, capsys):
    add(tree, "Zeta", "D", needs_owner='"which way?"')
    add(tree, "Zeta", "O", "on-branch", needs_owner='"deploy OK"')
    add(tree, "Zeta", "W", needs_owner='"waits on D landing"')
    add(tree, "Zeta", "P", "on-branch", needs_owner='"a live proof owed"')
    add(tree, "Zeta", "L", "deployed", needs_owner='"deploy OK"')
    out = out_of(capsys, "inbox")
    heads = ["Decisions (1)", "Deploy OKs (1)", "Dependencies (1)", "Proofs (1)", "Answered by the deploy (1)"]
    at = [out.index(h) for h in heads]
    assert at == sorted(at)
    answered = out.split("Answered by the deploy", 1)[1]
    assert "zeta/L" in answered and 'set zeta/L --needs-owner ""' in answered
    asks = json.loads(out_of(capsys, "inbox", "--json"))["asks"]
    assert {a["id"]: a["kind"] for a in asks} == {"D": "decision", "O": "deploy-ok", "W": "dependency", "P": "proof",
                                                    "L": "deploy-ok"}


def test_top_does_not_call_a_dependency_or_proof_ask_needs_you(tree, capsys):
    add(tree, "Zeta", "W", needs_owner='"waits on K landing"')
    add(tree, "Zeta", "D", needs_owner='"which way?"')
    rows = {r["id"]: r for r in json.loads(out_of(capsys, "top", "--module", "zeta", "--json"))["top"]}
    assert "needs you" not in rows["W"]["why"] and "needs you: which way?" in rows["D"]["why"]


def test_next_up_says_waits_on_for_a_dependency_ask(tree, capsys):
    add(tree, "Zeta", "W", needs_owner='"waits on K landing"')
    line = next(ln for ln in out_of(capsys, "--full").splitlines() if "zeta" in ln and " W " in ln)
    assert "⚑ waits on K landing" in line and "needs owner" not in line


def test_audit_flags_dependency_or_proof_text_in_needs_owner(tree, capsys):
    add(tree, "Zeta", "W", needs_owner='"waits on K landing"')
    add(tree, "Zeta", "D", needs_owner='"which way?"')
    out = out_of(capsys, "audit", "--module", "zeta", code=1)
    flagged = [ln for ln in out.splitlines() if "not an owner ask; move it to notes" in ln]
    assert len(flagged) == 1 and "W" in flagged[0]


# --- 6. waiting sessions say what they were doing --------------------------------------------------------------------


def test_a_waiting_session_shows_its_last_tool_without_the_tool_name():
    row = {"sid8": "abcd1234", "state": "WAITING ON YOU", "age_s": 5, "prompt": None, "unclaimed": None, "task": None,
           "branch": None, "worktree": None, "last_commit": None, "waiting_on": None,
           "last_tool": "Bash: Commit the analysis update on the branch " + "x" * 80}
    line = cc.session_line(row)
    assert "on: Commit the analysis update on the branch" in line and "Bash:" not in line
    assert len(line.split("on: ", 1)[1].split(" · ")[0]) <= 60


def test_session_rows_carry_the_last_tool_and_drop_the_generic_reason(tree):
    write_sessions(tracker(), [session("wait0000-2222", state="waiting_on_owner", seen=1, waiting_reason=cc.GENERIC_WAIT,
                                       last_tool="Bash: run it")])
    row = next(r for r in cc.session_rows(cc.View(cc.load_config(), NOW.timestamp())) if r["sid8"] == "wait0000")
    assert row["last_tool"] == "Bash: run it" and row["waiting_on"] is None


# --- 7. stalled rows carry their action ------------------------------------------------------------------------------


def test_a_stalled_prompt_with_no_commits_says_set_it_pending(tree, capsys):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    block = section(out_of(capsys, "--full"), "  Stalled (1)")
    assert "→ set zeta/R pending" in block


def test_a_stalled_prompt_with_commits_says_claim_or_set_on_branch(tree, capsys):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111", commits="[abc1234]")
    block = section(out_of(capsys, "--full"), "  Stalled (1)")
    assert "→ claim zeta/R --session <yours> to resume, or set zeta/R on-branch" in block


def test_a_stale_branch_says_land_or_park_with_its_worktree(tree, capsys, monkeypatch, tmp_path):
    rel = add(tree, "Zeta", "B", "on-branch")
    wt = tmp_path / "wt" / "zeta-b"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /somewhere/.git/worktrees/zeta-b\n")  # a linked worktree's .git is a file
    write_sessions(tracker(), [session("live0000-1111"),
                               session("ended000-3333", state="ended", prompt_file=rel, worktree=str(wt))])
    monkeypatch.setattr(cc, "stale_branches", lambda v: [("zeta", next(p for p in v.prompts if p.id == "B"),
                                                           "abc1234", 4 * 86400)])
    block = section(out_of(capsys, "--full"), "  Stalled (1)")
    assert f"→ land it (merge --no-ff) or park {wt} --archive" in re.sub(r"\n +", " ", block)  # the long path wraps


# --- 8/9. work queue line, proofs owed, 120 columns ------------------------------------------------------------------


def test_the_work_queue_holds_session_work_and_says_proofs_owed(tree, capsys):
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    out = out_of(capsys, "--full")
    queue = out.split("\nWork queue\n", 1)[1].split("\nModules\n", 1)[0]
    assert "  Stalled (1)" in queue and "  Proofs owed: 1 deployed prompt (`proofs`)" in queue
    assert out.index("\nWork queue\n") > out.index("\nSessions\n")
    assert "1 stalled" in out.splitlines()[1] and "stalled" not in out.splitlines()[0]  # CC39: Queue on line 2


# A line that is only a paste line keeps its full path on one line (owner 11-15); any other text on it is checked.
PASTE_LINE = re.compile(r" *(?:→ *)?run \S+")


def too_wide(out):
    return [ln for ln in out.splitlines() if len(ln) > 120 and not PASTE_LINE.fullmatch(ln)]


def test_only_a_bare_paste_line_may_pass_120_columns():
    path = "/tmp/" + "x" * 130 + ".md"
    assert too_wide(f"run {path}\n    → run {path}") == []
    for text in (f"→ run {path} then stop", f"next: run {path}", "run " + "word " * 30, "word " * 30):
        assert too_wide(text) == [text]


def test_no_line_of_the_view_passes_120_columns(tree, capsys):
    long = "word " * 60
    add(tree, "Business-Intelligence", "B13", "blocked", title=long, needs_owner=f'"{long}end"')
    add(tree, "Business-Intelligence", "B14", needs_owner=f'"{long}?"', title=long)
    pq.add("business-intelligence/B14", long, "sess0000-9999")
    views = ((), ("next",), ("inbox",), ("requests",), ("top",), ("--module", "business-intelligence"))
    wide = {args: too_wide(out_of(capsys, *args)) for args in views}
    assert wide == {args: [] for args in views}


def test_wrap_continues_on_an_indented_line_cut_at_a_word():
    line = "  " + " ".join(f"w{i:03d}" for i in range(40))
    got = cc.wrap(line, 60)
    assert len(got) > 1 and all(len(x) <= 60 for x in got)
    assert all(x.startswith("      ") for x in got[1:])
    assert " ".join(x.strip() for x in got) == line.strip()


# --- 10/11. module table and bars ------------------------------------------------------------------------------------


def test_module_table_has_the_new_columns_and_a_second_line_per_prompt(tree, capsys):
    add(tree, "Zeta", "K", "blocked", needs_owner='"pick one"', commits="[abc1234, def5678]", notes='"left off here"')
    add(tree, "Zeta", "P")
    lines = out_of(capsys, "--module", "zeta").splitlines()
    assert lines[2].split() == ["#", "id", "status", "session", "updated", "issue", "title"]
    at = next(i for i, ln in enumerate(lines) if ln.split()[:1] == ["K"] or " K " in ln[:12])
    assert lines[at + 1].startswith("      ") and "⚑ owner: pick one" in lines[at + 1]
    assert "commits: abc1234, def5678" in lines[at + 1] and "notes: left off here" in lines[at + 1]
    p_at = next(i for i, ln in enumerate(lines) if " P " in ln[:12])
    assert p_at + 1 == len(lines) or not lines[p_at + 1].startswith("      ")


def test_module_line_has_a_ten_cell_bar():
    m = {"module": "zeta", "total": 5, "finished": 1, "counts": {"pending": 4}, "running": [], "active": []}
    assert cc.module_line(m).startswith("zeta          [██░░░░░░░░] 1/5 done · 4 pending")


def test_a_stale_branch_never_offers_to_park_a_main_tree(tree, capsys, monkeypatch):
    # Live 11-06: sessions that worked in /opt/neurogenserver itself got "park /opt/neurogenserver --archive"
    rel = add(tree, "Zeta", "B", "on-branch")
    write_sessions(tracker(), [session("live0000-1111"),
                               session("ended000-3333", state="ended", prompt_file=rel, worktree=str(tree))])
    monkeypatch.setattr(cc, "stale_branches", lambda v: [("zeta", next(p for p in v.prompts if p.id == "B"),
                                                           "abc1234", 4 * 86400)])
    block = section(out_of(capsys, "--full"), "  Stalled (1)")
    assert "→ land it (merge --no-ff) or park <worktree> --archive" in block and str(tree) not in block


def test_requests_pads_a_long_ref_so_the_session_never_touches_it(tree, capsys):
    add(tree, "Business-Intelligence", "B2", "on-main")
    pq.add("business-intelligence/B2", "note", "eb79796d-0000")
    assert "business-intelligence/B2 " in out_of(capsys, "requests")
