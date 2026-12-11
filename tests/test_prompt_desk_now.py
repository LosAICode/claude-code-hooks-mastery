"""CC126: the desk's first tab is "Now": the few items that unblock the most, then one group per kind of ask.

``prompt_desk.rank_needs`` is pure: board cards and ``needs_all`` rows in, ``rank`` / ``group`` / ``unblocks`` on every
row, ``needs_now`` (at most 7), ``needs_counts`` and ``needs_cards`` out. ``doc`` puts them beside the board."""
import prompt_desk as pdesk
import prompt_sync as ps
from test_conduct import T


def row(ref, kind="decision", blocks=0, held=(), at="2026-12-08T10:00:00-05:00", **kw):
    return {"kind": kind, "ref": ref, "id": ref.replace("/", "_"), "title": ref, "at": at, "blocks": blocks,
            "held_refs": list(held), "text": "t", "parts": [], **kw}


def card(cid, kind="question", text="A or B?", blocks=0, held=(), at="2026-12-08T10:00:00-05:00", **kw):
    return {"id": cid, "kind": kind, "ref": "ops/" + cid, "title": cid, "at": at, "text": text, "blocks": blocks,
            "held_refs": list(held), **kw}


def test_every_row_gets_rank_group_and_unblocks():
    rows = [row("int/INT1", blocks=6, held=["int/INT4", "int/INT5", "int/INT6", "int/INT7", "int/INT8"]),
            row("ops/OT1", "owner-todo"), row("ops/W1", "waiting"), row("ops/B1", "blocked"), row("ops/H1", "held"),
            row("ops/R1", "ready"), row("ops/F1", "filed"), row("MEMORY.md", "memory", at=""),
            row("a/X1, b/X2", "restart plan", blocks=2, held=["a/X1", "b/X2"])]
    out = pdesk.rank_needs({"cards": []}, rows)
    by = {r["ref"]: r for r in out["needs_all"]}
    assert {k: by[k]["group"] for k in by} == {
        "int/INT1": "decision", "ops/OT1": "hands", "ops/W1": "waiting", "ops/B1": "blocked", "ops/H1": "blocked",
        "ops/R1": "decision", "ops/F1": "filed", "MEMORY.md": "hands", "a/X1, b/X2": "hands"}
    assert by["int/INT1"]["rank"] == 6 and by["int/INT1"]["unblocks"] == "unblocks 6: INT4, INT5, INT6 …"
    assert by["a/X1, b/X2"]["unblocks"] == "ships 2: X1, X2"
    assert by["ops/OT1"]["rank"] == 0 and by["ops/OT1"]["unblocks"] == ""
    assert pdesk.rank_needs({"cards": []}, [row("ux/UX11", blocks=1, held=["comms/14"])])["needs_all"][0][
        "unblocks"] == "unblocks 1: comms/14"
    assert all({"rank", "group", "unblocks"} <= set(r) for r in out["needs_all"])


def test_rank_order_window_first_then_most_blocked_then_oldest():
    rows = [row("a/A", blocks=3, at="2026-12-08T10:00:00-05:00"), row("a/B", blocks=3, at="2026-12-01T10:00:00-05:00"),
            row("a/C", blocks=9), row("a/D", blocks=3, at=""),
            {**row("deploy d1", "deploy"), "blocks": 0}]
    cards = [card("rev1", "review", blocks_window="holds the 15:00 deploy window")]
    out = pdesk.rank_needs({"cards": cards}, rows)
    now = [(n["src"], n["id"]) for n in out["needs_now"]]
    assert now == [("need", "deploy d1"), ("card", "rev1"), ("need", "a_C"), ("need", "a_B"), ("need", "a_A"),
                   ("need", "a_D")]
    assert out["needs_now"][1]["unblocks"] == "holds the 15:00 deploy window"
    assert out["needs_cards"]["rev1"] == {"group": "decision", "rank": 1000, "unblocks": "holds the 15:00 deploy window"}


def test_now_is_capped_at_seven_and_never_a_stalled_card():
    rows = [row(f"a/N{i}", blocks=i) for i in range(10)]
    cards = [card("st1", text="stalled: cause not known; Retry or park?", blocks=500)]
    out = pdesk.rank_needs({"cards": cards}, rows)
    assert len(out["needs_now"]) == 7 and all(n["group"] != "stalled" for n in out["needs_now"])
    assert [n["id"] for n in out["needs_now"]] == [f"a_N{i}" for i in range(9, 2, -1)]
    assert out["needs_cards"]["st1"]["group"] == "stalled"
    alone = pdesk.rank_needs({"cards": cards}, [])
    assert [(n["src"], n["id"], n["group"]) for n in alone["needs_now"]] == [("card", "st1", "stalled")]


def test_counts_per_group_skip_dup_filed_and_answered_cards():
    rows = [row("a/D1"), row("a/D1", dup=True), row("a/T1", "owner-todo"), row("a/W1", "waiting"),
            row("a/B1", "blocked"), row("a/F1", "filed")]
    cards = [card("q1"), card("p1", "plan"), card("c1", "cost"), card("r1", "review"), card("s1", sent="approve"),
             card("h1", "hand", text=""), card("st1", text="stalled: the session ended its turn with no ask")]
    out = pdesk.rank_needs({"cards": cards}, rows)
    assert out["needs_counts"] == {"decision": 5, "hands": 1, "waiting": 2, "stalled": 1, "blocked": 1}
    assert "s1" not in out["needs_cards"] and out["needs_cards"]["h1"]["group"] == "waiting"
    assert all(n["id"] not in ("a_F1", "s1") for n in out["needs_now"])
    assert sum(1 for n in out["needs_now"] if n["id"] == "a_D1") == 1


def test_doc_puts_the_blocks_beside_the_board_and_keeps_its_hash():
    board = {"cards": [card("q1", blocks=2, held=["x/Y1", "x/Y2"])]}
    d = pdesk.doc(T, board, {}, [], None, None, [row("a/A1", blocks=1, held=["b/B1"])], [])
    assert d["needs_now"][0] == {"src": "card", "id": "q1", "group": "decision", "rank": 2, "unblocks": "unblocks 2: Y1, Y2"}
    assert d["needs_counts"]["decision"] == 2 and set(d["needs_cards"]) == {"q1"}
    assert d["needs_all"][0]["unblocks"] == "unblocks 1: B1"
    assert not {"needs_now", "needs_counts", "needs_cards"} & set(d["board"])
    assert ps.board_hash(d["board"]) == ps.board_hash(pdesk.doc(T, board, {}, [])["board"])


def test_no_needs_all_means_no_now_block():
    d = pdesk.doc(T, {"cards": [card("q1")]}, {}, [])
    assert d["needs_all"] is None and "needs_now" not in d and "needs_counts" not in d
