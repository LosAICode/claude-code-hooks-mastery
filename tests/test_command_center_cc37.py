# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC37 (2026-11-13): the owner's queue shrinks. A decision past 7 days rises above waiting sessions (``⏰ Nd``); the
morning report opens with the open deploy requests and the decisions over 7 days; an answered request older than 24 h
says it was never run, and ``requests --close <id>`` closes one only on the owner's words; proofs owed split out the
prompts deployed before proofs were tracked (``proofs --legacy``, closed only with ``--owner-ok``); a MEMORY.md over
its cap is a Needs you item, and /cc never edits memory."""
import json
from datetime import datetime

import command_center as cc
import prompt_center as pc
import prompt_morning as pm
import prompt_requests as pq
from test_command_center_cc9 import NOW, box, fakebin, run, write_prompt  # noqa: F401

TODAY = NOW[:10]  # 2026-10-30 16:00


def ts(text):
    return datetime.fromisoformat(text).timestamp()


def view():
    return cc.View(cc.load_config(), ts(NOW))


def decision(r, pid, updated):
    write_prompt(r, f"agents/Agents-{pid}-X.md", {"id": pid, "status": "pending", "needs_owner": f'"{pid}: pick A or B?"',
                                                  "updated": f'"{updated}"'})


WAITING = {"sid8": "wait1234", "state": "WAITING ON YOU", "age_s": 60, "prompt": None, "unclaimed": None, "task": None,
           "branch": None, "worktree": None, "last_commit": None, "waiting_on": "your answer on the menu",
           "last_tool": None}


def answered_request(prompt, at, answered_at):
    row = pq.add(prompt, "ship it", "sess1234", now=ts(at), verify="PASS", proof_cost=0)
    pq.update(lambda r: r["id"] == row["id"], {"state": "answered", "verdict": "OK",
                                               "answered_at": datetime.fromisoformat(answered_at).astimezone().isoformat()})
    return row["id"]


# --- Do 2: decisions past 7 days ------------------------------------------------------------------------------

def test_a_decision_past_7_days_rises_above_waiting_sessions_and_reads_alarm(box):
    decision(box, "D1", "2026-10-22T10:00:00")  # 8 d
    decision(box, "D2", "2026-10-28T10:00:00")  # 2 d
    items = cc.needs_you(view(), [WAITING])
    kinds = [(it["kind"], it["ref"]) for it in items]
    assert kinds.index(("decision", "agents/D1")) < kinds.index(("waiting", "(no prompt)")) < kinds.index(("decision", "agents/D2"))
    d1 = next(it for it in items if it["ref"] == "agents/D1")
    assert d1["escalated"] is True and not next(it for it in items if it["ref"] == "agents/D2").get("escalated")
    text = "\n".join(cc.needs_you_lines(items, 14))
    assert "decision ⏰ 8d" in text and "decision 2d" in text and "⏰ 2d" not in text


# --- Do 3: requests -------------------------------------------------------------------------------------------

def test_an_answered_request_over_24h_says_it_was_never_run(box, capsys):
    rid = answered_request("agents/A1", "2026-10-28T09:00:00", "2026-10-28T10:00:00")
    assert run("requests") == 0
    line = next(x for x in capsys.readouterr().out.splitlines() if rid in x)
    assert "stale: answered 2026-10-28, never run" in line
    item = next(it for it in cc.needs_you(view(), []) if rid in it["action"])
    assert item["kind"] == "stale request" and item["action"] == f'requests --close {rid} --owner "<your words>"'


def test_a_fresh_answer_is_not_stale(box, capsys):
    rid = answered_request("agents/A1", "2026-10-30T09:00:00", "2026-10-30T10:00:00")
    assert run("requests") == 0
    assert "never run" not in next(x for x in capsys.readouterr().out.splitlines() if rid in x)


def test_requests_close_needs_the_owners_words(box, capsys):
    rid = answered_request("agents/A1", "2026-10-28T09:00:00", "2026-10-28T10:00:00")
    assert run("requests", "--close", rid) == 2
    assert next(r for r in pq.load() if r["id"] == rid)["state"] == "answered"
    assert run("requests", "--close", "20991231T000000-beef", "--owner", "close it") == 2
    assert run("requests", "--close", rid, "--owner", "close the old one") == 0
    row = next(r for r in pq.load() if r["id"] == rid)
    assert row["state"] == "done" and row["owner"] == "close the old one" and row["deploy"] == "closed by owner"
    assert run("requests", "--close", rid, "--owner", "again") == 2  # done already


# --- Do 2 + 3: the morning report opens with both --------------------------------------------------------------

def test_the_morning_report_opens_with_requests_then_old_decisions(box, capsys):
    decision(box, "D1", "2026-10-22T10:00:00")
    decision(box, "D2", "2026-10-28T10:00:00")
    rid = answered_request("agents/A1", "2026-10-28T09:00:00", "2026-10-28T10:00:00")
    assert run("morning") == 0
    text = capsys.readouterr().out
    assert text.index("## Open deploy requests (1)") < text.index("## Decisions over 7 days (1)") < text.index("## Night")
    req = next(x for x in text.splitlines() if x.startswith(f"- {rid}"))
    assert "agents/A1" in req and "2d" in req and "app" in req and "verify PASS · proof 0 cr" in req
    assert "answered" in req and "stale: answered 2026-10-28, never run" in req
    dec = text.split("## Decisions over 7 days", 1)[1].split("\n## ", 1)[0]
    assert "agents/D1 (8d): D1: pick A or B?" in dec and "agents/D2" not in dec
    assert '`set agents/D1 --needs-owner "answered: <your words>"`' in dec


def test_the_morning_report_says_none_when_nothing_waits(box, capsys):
    assert run("morning") == 0
    text = capsys.readouterr().out
    assert "## Open deploy requests (0)\n- none" in text and "## Decisions over 7 days (0)\n- none" in text


# --- Do 4: proofs from before tracking ------------------------------------------------------------------------

def legacy_tree(r):
    """L1: no date; L2: deployed before CC26 with no proof; T1: before CC26 but a proof is written; T2: after CC26."""
    write_prompt(r, "agents/Agents-L1-X.md", {"id": "L1", "status": "deployed"})
    write_prompt(r, "agents/Agents-L2-X.md", {"id": "L2", "status": "deployed", "deployed": '"2026-10-20T09:00:00"'})
    write_prompt(r, "agents/Agents-T1-X.md", {"id": "T1", "status": "deployed", "deployed": '"2026-10-21T09:00:00"',
                                              "proof": '"probe 320 sees 200"'})
    write_prompt(r, "agents/Agents-T2-X.md", {"id": "T2", "status": "deployed", "deployed": '"2026-11-10T09:00:00"'})
    write_prompt(r, "agents/Agents-T3-X.md", {"id": "T3", "status": "deployed", "deployed": '"2026-10-22T09:00:00"',
                                              "proof_owed": '"2026-10-22T09:00:00"'})


def test_legacy_is_deployed_before_tracking_without_a_proof(box):
    legacy_tree(box)
    got = {p.id: pm.is_legacy(p) for p in view().prompts if p.status == "deployed"}
    assert got == {"L1": True, "L2": True, "T1": False, "T2": False, "T3": False}


def test_the_report_splits_proofs_from_before_tracking(box, capsys):
    legacy_tree(box)
    assert run("morning") == 0
    text = capsys.readouterr().out
    owed = text.split("## Proofs owed", 1)[1].split("\n## ", 1)[0]
    tracked, legacy = owed.split("### Deployed before proofs were tracked (2)", 1)
    assert "agents/T1" in tracked and "agents/T2" in tracked and "agents/T3" in tracked
    assert "agents/L1" not in tracked and "agents/L1" in legacy and "agents/L2" in legacy
    assert "proofs --legacy" in legacy
    assert pm.counts(view(), [])["legacy"] == 2


def test_proofs_legacy_lists_them_and_the_one_command_to_ok(box, capsys):
    legacy_tree(box)
    assert run("proofs", "--legacy") == 0
    out = capsys.readouterr().out
    assert "agents L1" in out and "agents L2" in out and "agents T1" not in out and "agents T2" not in out
    assert out.index("agents L2") < out.index("agents L1")  # dated first, oldest first; no date last
    assert 'proofs --legacy --close --owner-ok "<your words>"' in out


def test_proofs_legacy_close_refuses_without_the_owners_words(box, capsys):
    legacy_tree(box)
    assert run("proofs", "--legacy", "--close") == 2
    assert run("proofs", "--close", "--owner-ok", "yes") == 2  # --close only with --legacy
    assert {p.id: p.status for p in view().prompts}["L1"] == "deployed"


def test_proofs_legacy_close_sets_each_done_with_the_owners_words(box, capsys, monkeypatch):
    import prompt_issues as pi

    monkeypatch.setattr(pi, "gh", lambda repo, *a: "")
    legacy_tree(box)
    assert run("proofs", "--legacy", "--close", "--owner-ok", "close the pre-tracking ones", "--no-commit") == 0
    by_id = {p.id: p for p in view().prompts}
    for pid in ("L1", "L2"):
        assert by_id[pid].status == "done"
        meta = pc.parse_frontmatter(by_id[pid].path.read_text())[0]
        assert meta["proof"] == f"pre-tracking; owner OK {TODAY}: close the pre-tracking ones"
    assert by_id["T1"].status == by_id["T2"].status == "deployed"


# --- Do 5: MEMORY.md over its cap -----------------------------------------------------------------------------

def with_usage(box, tmp_path, mem_bytes):
    cache = tmp_path / "usage-cache.json"
    cache.write_text(json.dumps({"fetched": datetime.fromisoformat(NOW).astimezone().isoformat(), "week_start": "2026-10-25",
                                 "today": TODAY, "week_cost": 100.0, "today_cost": 10.0, "days": [],
                                 "hygiene": {"memory_md_bytes": mem_bytes}}))
    cfg_path = tmp_path / "config.json"
    c = json.loads(cfg_path.read_text())
    mem = tmp_path / "MEMORY.md"
    mem.write_text("# Memory\n")
    c["prompts"]["usage"] = {"dollars_per_percent": 21.4, "week_starts": "sunday", "memory_md_cap_kb": 10,
                             "cache": str(cache), "memory_md": str(mem)}
    cfg_path.write_text(json.dumps(c))
    return mem


def test_memory_over_its_cap_is_a_needs_you_item_and_nothing_edits_it(box, tmp_path, capsys):
    mem = with_usage(box, tmp_path, 20_480)
    before = mem.read_text()
    items = cc.needs_you(view(), [])
    it = next(i for i in items if i["kind"] == "memory")
    assert it["detail"] == 'MEMORY.md 20 KB > 10 KB: move the oldest "Current work" lines to memory_index_more.md'
    assert "never edits memory" in it["action"]
    assert run() == 0
    assert "MEMORY.md 20 KB > 10 KB" in capsys.readouterr().out
    assert mem.read_text() == before


def test_memory_under_its_cap_is_no_item(box, tmp_path):
    with_usage(box, tmp_path, 9_000)
    assert not [i for i in cc.needs_you(view(), []) if i["kind"] == "memory"]
