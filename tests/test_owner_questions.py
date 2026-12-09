"""CC99: every owner question whole, in parts, with a command that works when pasted.

``prompt_sync.question_parts`` is pure; the rest are CLI ticks in CC60's box (its fake ``claude``). Fixed clock."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import json
import re
import time

import pytest

import command_center as cc
import prompt_desk as pdesk
import prompt_sync as ps
from test_command_center_cc9 import box, fakebin, run, write_prompt  # noqa: F401
from test_conduct import T, cbox  # noqa: F401

AUTH7 = ("yes, three: (1) the Turnstile secret is unset on the live web unit, so signup has no CAPTCHA: type it with ! ; "
         "(2) should verified users join the launch email sequence without a marketing opt-in (CASL)? "
         "(3) keep the chat widget and analytics on the sign-in and signup pages?")
BARE_CC = re.compile(r"(?<![/\w])cc (?:set|accept|drop|merge|adopt|unhold|hold|deploy-run|deploy-ready|requests|run)\b")


@pytest.fixture
def qbox(cbox, fakebin, tmp_path, monkeypatch):
    """A tick that writes board.json to ``tmp_path/desk`` and launches nothing (cap 0); the Artifact sync is off."""
    monkeypatch.setenv("CLAUDE_SESSIONS_DIR", str(tmp_path / "no-sessions"))
    monkeypatch.setenv("CC_CLAUDE_BIN", str(fakebin / "claude"))
    c = json.loads((tmp_path / "config.json").read_text())
    c["prompts"]["conduct"].update(desk={"enabled": True, "dir": str(tmp_path / "desk")}, cap=0)
    (tmp_path / "config.json").write_text(json.dumps(c, indent=2))
    return cbox


def ask(box, oid, text, **meta):
    write_prompt(box, f"ops/Ops-{oid}-Q.md", {"id": oid, "status": "pending", "needs_owner": json.dumps(text), **meta})


def tick(tmp_path):
    assert run("conduct") == 0
    return json.loads((tmp_path / "desk" / "board.json").read_text())


def view():
    return cc.View(cc.load_config(), T)


def meta(v, ref):
    return cc.find_prompt(v, ref).meta


def strings(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)
    elif isinstance(x, str):
        yield x


# --- parts ----------------------------------------------------------------------------------------------------------

def test_three_numbered_parts_each_get_their_own_how():
    parts = ps.question_parts("decision", AUTH7)
    assert [(p["n"], p["how"]) for p in parts] == [(1, "hands"), (2, "here"), (3, "here")]
    assert parts[1]["text"] == "should verified users join the launch email sequence without a marketing opt-in (CASL)?"
    assert all(p["recommend"] == "" and p["quick"] == [] for p in parts)
    left = ps.question_parts("decision", "yes, three: (1) type it with ! ; (3) keep the widget?")  # one answered
    assert [p["n"] for p in left] == [1, 3]
    art = ps.question_parts("decision", "(1) pick at https://claude.ai/artifact/abc ; (2) A or B? Suggest: A (cheaper)")
    assert [(p["how"], p["recommend"]) for p in art] == [("artifact", ""), ("here", "A")]


def test_a_text_without_numbers_is_one_part():
    (p,) = ps.question_parts("decision", "yes: apply it? Suggest: yes (it is free).")
    assert p == {"n": 1, "text": "yes: apply it? Suggest: yes (it is free).", "how": "here", "quick": ["yes", "not now"],
                 "recommend": "yes"}
    for text in ("see item (2) of the plan: A or B?", "(a) one (b) two", "rows M13(1) and M13(2)?"):
        assert len(ps.question_parts("decision", text)) == 1, text
    assert ps.question_parts("decision", "Suggest: no")[0]["recommend"] == "no"
    assert ps.question_parts("blocked", "buy the licence")[0]["how"] == "hands"
    assert ps.question_parts("decision", "") == []


# --- answers --------------------------------------------------------------------------------------------------------

def test_answering_one_part_keeps_the_others_open(qbox):
    ask(qbox, "Q1", AUTH7)
    words = "no, " + "only with an opt-in " * 40  # 800+ characters, kept word for word
    cc.write_needs_answer(view(), "ops/Q1", {"2": words})
    m = meta(view(), "ops/Q1")
    assert [p["n"] for p in ps.question_parts("decision", m["needs_owner"])] == [1, 3]
    assert "type it with !" in m["needs_owner"] and "(CASL)" not in m["needs_owner"]
    assert " ".join(words.split()) in m["notes"] and "(2)" in m["notes"]
    for bad in ({"2": "again"}, {"9": "x"}, {"1": "  "}, {}):
        with pytest.raises(ValueError):
            cc.write_needs_answer(view(), "ops/Q1", bad)
    assert meta(view(), "ops/Q1") == m  # a refused answer writes nothing
    cc.write_needs_answer(view(), "ops/Q1", {1: "done", 3: "keep both"})
    m = meta(view(), "ops/Q1")
    assert m["needs_owner"].startswith("answered: (1) done; (3) keep both") and "keep both" in m["notes"]
    assert cc.open_needs(cc.find_prompt(view(), "ops/Q1")) == ""


def test_a_whole_text_answer_still_closes_the_question_and_is_noted(qbox):
    ask(qbox, "Q1", "A or B?")
    cc.write_needs_answer(view(), "ops/Q1", "answered: B, " + "x" * 600)
    m = meta(view(), "ops/Q1")
    assert m["needs_owner"] == "answered: B, " + "x" * 600 and "B, " + "x" * 600 in m["notes"]
    assert len(ps.needs_words("y" * 5000)) == 1000


# --- the blocks beside the board ------------------------------------------------------------------------------------

def test_needs_all_is_uncapped_and_whole(qbox, tmp_path):
    for i in range(30):
        ask(qbox, f"Q{i}", f"question {i}: " + "a long reason " * 60 + "A or B?")
    ask(qbox, "AUTH7", AUTH7)
    d = tick(tmp_path)
    rows = d["needs_all"]
    assert len(d["board"]["needs"]) == 20 and len(rows) == d["board"]["needs_total"] > 30
    by = {r["ref"]: r for r in rows if not r.get("dup")}
    assert len(by) == len([r for r in rows if not r.get("dup")])  # a prompt's second row is marked
    assert all(r["text"].endswith("A or B?") and len(r["text"]) > 800 for k, r in by.items() if k.startswith("ops/Q"))
    assert by["ops/AUTH7"]["text"] == AUTH7
    assert [(p["n"], p["how"]) for p in by["ops/AUTH7"]["parts"]] == [(1, "hands"), (2, "here"), (3, "here")]


def test_an_oversized_file_says_what_it_cut():
    rows = [{"ref": f"ops/Q{i}", "text": "t" * 9000, "parts": [{"n": 1, "text": "t" * 9000}]} for i in range(60)]
    done = [{"ref": f"ops/D{i}", "title": "x", "at": "", "commit": ""} for i in range(100)]
    d = pdesk.doc(T, {"cards": []}, {}, [], None, None, rows, done)
    assert pdesk._size(d) < pdesk.FILE_MAX and d["done_recent_cut"] == 100 - len(d["done_recent"]) > 0
    assert len(d["needs_all"]) == 60 and all(r["cut"] == 9000 - len(r["text"]) > 0 for r in d["needs_all"])
    small = pdesk.doc(T, {"cards": []}, {}, [], None, None, rows[:2], done[:2])
    plain = [{k: v for k, v in r.items() if k not in ("rank", "group", "unblocks")} for r in small["needs_all"]]  # CC126
    assert plain == rows[:2] and small["done_recent"] == done[:2] and "done_recent_cut" not in small


def test_board_hash_ignores_the_new_blocks(qbox, tmp_path):
    ask(qbox, "AUTH7", AUTH7)
    board = tick(tmp_path)["board"]
    assert not {"needs_all", "done_recent"} & set(board)
    assert not any({"text", "parts", "dup"} & set(r) for r in board["needs"])
    with_blocks = pdesk.doc(T, board, {}, [], None, None, [{"ref": "x", "text": "t", "parts": []}], [{"ref": "y"}])
    without = pdesk.doc(T, board, {}, [])
    assert ps.board_hash(with_blocks["board"]) == ps.board_hash(without["board"]) == ps.board_hash(board)


def test_every_command_starts_with_slash_cc(qbox, tmp_path):
    ask(qbox, "AUTH7", AUTH7)
    write_prompt(qbox, "ops/Ops-H1-X.md", {"id": "H1", "status": "pending", "hold": json.dumps("owner: not yet")})
    d = tick(tmp_path)
    assert [s for s in strings(d) if s.startswith("cc ") or BARE_CC.search(s)] == []
    row = next(r for r in d["needs_all"] if r["ref"] == "ops/AUTH7" and r["kind"] == "decision")
    assert row["do"] == '/cc set ops/AUTH7 pending --needs-owner "answered: <your words>"'
    for s in [*cc.READY_DO.values(), *cc.NEEDS_WHERE.values(), cc.deploy_needs_row({"ok": False, "id": "d"})["do"]]:
        assert not s.startswith("cc ") and not BARE_CC.search(s), s
    verify = cc._needs_do({"kind": "verify", "ref": "main", "summary": "x", "age_s": None}, "/r")
    assert "in a terminal" in verify and "python3 /opt/" in verify


def test_done_recent_holds_seven_days(qbox, tmp_path):
    def at(days):
        return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(cc.View(cc.load_config(), T).now - days * 86400))

    for oid, days, status in (("D1", 1, "done"), ("D6", 6, "done"), ("D8", 8, "done"), ("D2", 2, "deployed")):
        write_prompt(qbox, f"ops/Ops-{oid}-X.md", {"id": oid, "status": status, "title": f"Title {oid}",
                                                  "updated": json.dumps(at(days)), "commits": "[aaa111, bbb222]"})
    got = cc.done_recent(view())
    assert [r["ref"] for r in got if r["ref"].startswith("ops/D")] == ["ops/D1", "ops/D6"]
    assert set(got[0]) == {"ref", "title", "at", "commit"} and got[0]["commit"] == "bbb222"


def test_a_waiting_conductor_session_gets_its_attach_line(qbox, tmp_path):
    """Owner 12-03: "In its session's terminal" named no way in; a conductor session's card gives the line that opens it
    (`claude attach`, from the conductor's folder), a hand session's card does not (attach cannot reach it)."""
    (tmp_path / "tracker").mkdir(exist_ok=True)
    (tmp_path / "tracker" / "conductor.json").write_text(json.dumps(
        {"sessions": {"ops/R25": {"sid": "a49d19ac-0000-4000-8000-000000000000", "name": "cc-ops-R25",
                                  "retired": ["c0ffee00-0000-4000-8000-000000000000"]}}}))
    v = view()
    line = cc.attach_line(v, "a49d19ac")
    assert line == f"cd {tmp_path} && claude attach a49d19ac"
    assert cc.attach_line(v, "b0b0b0b0") == "" and cc.attach_line(v, "") == ""
    assert cc.attach_line(v, "c0ffee00") == ""  # a retired id: the session goes on under its new one
    rows = [{"kind": "waiting", "ref": "ops/R25", "rel": None, "age_s": 60, "session": "a49d19ac",
             "waiting_on": "Claude Code needs your approval for the plan", "attach": line},
            {"kind": "waiting", "ref": "ops/R26", "rel": None, "age_s": 60, "session": "b0b0b0b0",
             "waiting_on": "Claude Code needs your approval for the plan", "attach": ""}]
    got = {r["ref"]: r for r in cc.needs_items(rows, v.now, {}, set(), "/r")[0]}
    assert got["ops/R25"]["do"] == line and got["ops/R25"]["where"] == cc.NEEDS_WHERE["waiting attach"]
    assert got["ops/R26"]["do"] == "" and got["ops/R26"]["where"] == cc.NEEDS_WHERE["waiting"]
    assert cc.cc_render.legacy_item(rows[0])["action"] == line
    assert cc.cc_render.legacy_item(rows[1])["action"] == "answer in session b0b0b0b0"
