# ruff: noqa: F811  (the tests take fixtures imported by name)
"""`top [N]`: the most important open prompts across all modules, each with the reason it ranked there."""
import json

import prompt_requests as pq
from conftest import commit_file
from test_prompt_status_folders import ROOT, run, tree  # noqa: F401  (tree: fixture)


def add(root, ident, status="pending", **meta):
    lines = [f"status: {status}", f"id: {ident}", *(f"{k}: {v}" for k, v in meta.items())]
    commit_file(root, f"{ROOT}/Zeta/Pending/Zeta-{ident}-Item.md", "---\n" + "\n".join(lines) + f"\n---\n# {ident}: item\n",
                ident, when="2020-01-02T00:00:00")


def top(capsys, *args):
    capsys.readouterr()
    code = run("top", *args, "--module", "zeta", "--json")
    assert code == 0
    return json.loads(capsys.readouterr().out)


def ids(got):
    return [r["id"] for r in got["top"]]


def test_tiers_finish_what_is_nearly_done_first(tree, capsys):
    add(tree, "D", "deployed")
    add(tree, "W", depends_on="[S]")
    add(tree, "S")
    add(tree, "O", needs_owner='"which way?"')
    add(tree, "K", "blocked")
    add(tree, "B", "on-branch")
    add(tree, "M", "on-main")
    got = ids(top(capsys))
    assert got.index("M") < got.index("B") < min(got.index("O"), got.index("K"))
    assert max(got.index("O"), got.index("K")) < got.index("S") < got.index("W") < got.index("D")


def test_priority_high_beats_every_tier_and_low_sinks_below_deployed(tree, capsys):
    add(tree, "H", priority="high")
    add(tree, "M", "on-main")
    add(tree, "D", "deployed")
    add(tree, "L", "on-main", priority="low")
    assert ids(top(capsys)) == ["H", "M", "D", "L"]


def test_an_invalid_priority_is_flagged_and_ignored(tree, capsys):
    add(tree, "M", "on-main")
    add(tree, "X", priority="urgent")
    rows = top(capsys)["top"]
    assert [r["id"] for r in rows] == ["M", "X"]
    assert "urgent" in rows[1]["why"] and "ignored" in rows[1]["why"]


def test_blocks_count_breaks_a_tie_and_shows_in_the_reason(tree, capsys):
    add(tree, "A")
    add(tree, "B")
    add(tree, "C", depends_on="[B]")
    add(tree, "E", after="[B]")
    rows = {r["id"]: r for r in top(capsys)["top"]}
    assert ids({"top": sorted(rows.values(), key=lambda r: r["rank"])}).index("B") == 0
    assert rows["B"]["blocks"] == 2 and "blocks 2" in rows["B"]["why"]
    assert rows["A"]["blocks"] == 0 and "blocks" not in rows["A"]["why"]


def test_a_finished_dependent_blocks_nothing(tree, capsys):
    add(tree, "B")
    add(tree, "C", "done", depends_on="[B]")
    add(tree, "F", "deployed", depends_on="[B]")
    rows = {r["id"]: r for r in top(capsys)["top"]}
    assert rows["B"]["blocks"] == 0


def test_a_dependency_id_is_scoped_to_its_module(tree, capsys):
    add(tree, "A1")  # the fixture's Alpha module has an A1 too
    commit_file(tree, f"{ROOT}/Alpha/Pending/Alpha-A9-Wait.md", "---\nstatus: pending\nid: A9\ndepends_on: [A1]\n---\n# A9\n", "a9",
                when="2020-01-02T00:00:00")
    assert top(capsys)["top"][0]["blocks"] == 0


def test_needs_owner_no_is_not_owner_blocked(tree, capsys):
    add(tree, "N", needs_owner="no")
    add(tree, "Y", needs_owner='"pick one"')
    rows = {r["id"]: r for r in top(capsys)["top"]}
    assert rows["Y"]["tier"] < rows["N"]["tier"]
    assert "pick one" in rows["Y"]["why"]


def test_an_open_deploy_request_lifts_a_deployed_prompt_but_a_done_one_does_not(tree, capsys):
    add(tree, "D", "deployed")
    add(tree, "G", "deployed")
    add(tree, "B", "on-branch")
    pq.add("zeta/D", None, None)
    closed = pq.add("zeta/G", None, None)
    pq.update(lambda r: r["id"] == closed["id"], {"state": "done"})
    rows = top(capsys)["top"]
    assert [r["id"] for r in rows] == ["D", "B", "G"]
    assert "deploy request" in rows[0]["why"] and "deploy request" not in rows[2]["why"]


def test_a_blocked_reason_says_blocked_once(tree, capsys):
    add(tree, "K", "blocked", notes='"blocked: waits on X"')
    add(tree, "L", "blocked", notes='"waits on Y"')
    rows = {r["id"]: r["why"] for r in top(capsys)["top"]}
    assert rows == {"K": "blocked: waits on X", "L": "blocked: waits on Y"}


def test_a_deployed_prompt_stays_last_even_with_a_needs_owner_left_on_it(tree, capsys):
    add(tree, "D", "deployed", needs_owner='"answered 10-29"')
    add(tree, "P")
    rows = top(capsys)["top"]
    assert [r["id"] for r in rows] == ["P", "D"] and rows[1]["tier"] == 5


def test_a_deployed_prompt_whose_request_was_answered_ok_is_not_lifted(tree, capsys):
    add(tree, "D", "deployed")
    add(tree, "H", "deployed")
    add(tree, "B", "on-branch")
    for ref, verdict in (("zeta/D", "OK"), ("zeta/H", "WAIT: locks: held: x")):
        row = pq.add(ref, None, None)
        pq.update(lambda r, i=row["id"]: r["id"] == i, {"state": "answered", "verdict": verdict})
    rows = top(capsys)["top"]
    assert [r["id"] for r in rows] == ["H", "B", "D"]
    assert "deploy request WAIT" in rows[0]["why"] and "deploy request" not in rows[2]["why"]


def test_running_and_closed_prompts_are_left_out_and_counted(tree, capsys):
    add(tree, "R", "running", session_id="live0000-1111")
    add(tree, "F", "done")
    add(tree, "S", "skipped")
    add(tree, "U", "superseded")
    add(tree, "P")
    got = top(capsys)
    assert ids(got) == ["P"] and got["running"] == 1 and got["total"] == 1


def test_a_running_prompt_with_its_session_gone_ranks_as_stalled(tree, capsys):
    add(tree, "G", "running", session_id="gone0000-1111")
    add(tree, "P")
    rows = top(capsys)["top"]
    assert rows[0]["id"] == "G" and rows[0]["status"] == "stalled" and rows[0]["tier"] == 1 and "stalled" in rows[0]["why"]


def test_n_limits_the_list_and_total_still_counts_all(tree, capsys):
    for i in "ABC":
        add(tree, i)
    capsys.readouterr()
    assert run("top", "2", "--module", "zeta", "--json") == 0
    got = json.loads(capsys.readouterr().out)
    assert len(got["top"]) == 2 and got["total"] == 3 and [r["rank"] for r in got["top"]] == [1, 2]


def test_default_is_ten_across_modules_and_the_text_gives_reasons(tree, capsys):
    for i in range(12):
        add(tree, f"I{i:02}")
    capsys.readouterr()
    assert run("top") == 0
    out = capsys.readouterr().out
    assert "alpha/A3" in out and "on main" in out  # another module, on-main, ranks first
    assert out.index("alpha/A3") < out.index("zeta/I00")
    assert sum(1 for line in out.splitlines() if line.strip()[:2].strip().isdigit()) == 10


def test_module_is_case_insensitive_and_unknown_exits_2(tree, capsys):
    add(tree, "P")
    assert run("top", "--module", "Zeta") == 0
    assert "zeta/P" in capsys.readouterr().out
    assert run("top", "--module", "nope") == 2
    assert "nope" in capsys.readouterr().err


def test_top_writes_nothing(tree, capsys):
    from conftest import git

    add(tree, "P")
    before = git(tree, "status", "--porcelain")
    run("top")
    assert git(tree, "status", "--porcelain") == before


def test_a_file_without_frontmatter_is_no_prompt(tree, capsys):
    # Evidence or notes filed in a module folder (no frontmatter) is neither ranked nor counted.
    add(tree, "M", "on-main")
    commit_file(tree, f"{ROOT}/Zeta/Pending/Zeta-Audit-Evidence.md", "# Audit evidence, not a prompt\n", "evidence",
                when="2020-01-02T00:00:00")
    got = top(capsys)
    assert [r["rel"].rsplit("/", 1)[-1] for r in got["top"]] == ["Zeta-M-Item.md"]
    assert got["total"] == 1
