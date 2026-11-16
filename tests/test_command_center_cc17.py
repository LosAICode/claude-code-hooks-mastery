# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC17: the default view leads with what needs the owner; module totals go last, finished modules collapse."""
import command_center as cc
import prompt_requests as pq
from conftest import commit_file
from test_prompt_status_folders import ROOT, run, tree  # noqa: F401  (tree: fixture)


def add(root, folder, ident, status="pending", **meta):
    lines = [f"status: {status}", f"id: {ident}", *(f"{k}: {v}" for k, v in meta.items())]
    commit_file(root, f"{ROOT}/{folder}/Pending/{folder}-{ident}-Item.md", "---\n" + "\n".join(lines) + f"\n---\n# {ident}: item\n",
                ident, when="2020-01-02T00:00:00")


def view(capsys, *args):
    capsys.readouterr()
    assert run(*args) == 0
    return capsys.readouterr().out


def test_sections_run_from_what_needs_you_to_the_totals(tree, capsys):
    add(tree, "Zeta", "K", "blocked", needs_owner='"pick one"')
    add(tree, "Zeta", "R", "running", session_id="gone0000-1111")
    pq.add("zeta/K", "note", None)
    out = view(capsys, "--full")  # CC39: the old sections are --full's
    order = ["\nNeeds you (", "\nSessions\n", "\nWork queue\n", "Stalled", "Top 5", "Next up", "\nModules"]  # CC18 Do 2
    at = [out.index(s) for s in order]
    assert at == sorted(at), order


def test_header_says_what_needs_you_first_and_drops_zeros(tree, capsys):
    add(tree, "Zeta", "K", "blocked")
    pq.add("zeta/K", "note", None)
    head = view(capsys).splitlines()[0]  # CC39: line 1 counts the Needs you items
    assert "Needs you: 1 deploy request · 1 blocked" in head
    assert "waiting" not in head and "stalled" not in head


def test_header_says_so_when_nothing_needs_you(tree, capsys):
    head = view(capsys).splitlines()[0]  # CC39: line 1
    assert "Nothing needs you" in head and "blocked" not in head


def test_the_now_and_deploy_lines_sit_right_under_the_header(tree, capsys, monkeypatch):
    monkeypatch.setattr(cc, "deploy_line", lambda v: "Deploy: OK")
    lines = view(capsys, "--full").splitlines()
    # CC39: Needs you line, then Sessions + Queue on one line, then Deploy; CC46: then the Flow: line
    assert lines[0].startswith("Command center ") and lines[1].startswith("Sessions ") and " Queue " in lines[1]
    assert lines[2] == "Deploy: OK" and lines[3].startswith("Flow: ") and lines[4] == ""


def test_finished_modules_collapse_into_one_line(tree, capsys):
    for i in ("D1", "D2"):
        add(tree, "Omega", i, "done")
    add(tree, "Zeta", "P")
    lines = view(capsys, "--full").splitlines()  # CC39: the landing's Modules collapse; --full keeps the lines
    assert any(line.startswith("Finished:") and "omega 2" in line for line in lines)
    assert not any(line.startswith("omega") for line in lines)
    assert any(line.startswith("zeta") for line in lines)


def test_a_stale_branch_counts_as_stalled_in_the_header(tree, capsys, monkeypatch):
    add(tree, "Zeta", "B", "on-branch")
    monkeypatch.setattr(cc, "stale_branches", lambda v: [("zeta", v.prompts[0], "abc1234", 4 * 86400)])
    head = view(capsys).splitlines()[1]  # CC39: stalled is session work: the Sessions + Queue line
    assert "1 stalled" in head


def test_a_session_row_shows_the_sha_without_the_commit_subject():
    row = {"sid8": "abcd1234", "state": "working", "age_s": 5, "prompt": None, "unclaimed": None, "task": None,
           "branch": "main", "worktree": None, "waiting_on": None, "last_commit": "8aa2ef95d test(history): the proof"}
    line = cc.session_line(row)
    assert "last 8aa2ef95d" in line and "test(history)" not in line


def test_the_generic_wait_text_is_dropped_but_a_real_reason_stays():
    row = {"sid8": "abcd1234", "state": "WAITING ON YOU", "age_s": 5, "prompt": None, "unclaimed": None, "task": None,
           "branch": None, "worktree": None, "last_commit": None}
    assert "waits on" not in cc.session_line({**row, "waiting_on": "Claude is waiting for your input"})
    assert "waits on: Bash: run it" in cc.session_line({**row, "waiting_on": "Bash: run it"})


def test_a_long_blocked_reason_is_cut_in_the_view_and_whole_in_inbox(tree, capsys):
    add(tree, "Zeta", "K", "blocked", needs_owner='"' + "why " * 60 + 'end"')
    line = next(ln for ln in view(capsys).splitlines() if "zeta/K" in ln and "why why" in ln)  # CC18: a Needs you row
    assert line.endswith("…") and "end" not in line
    capsys.readouterr()
    run("inbox")
    assert "why end" in capsys.readouterr().out


def test_no_top_section_when_nothing_is_open(tree, capsys, monkeypatch):
    monkeypatch.setattr(cc, "_top_rows", lambda v, module=None: {"total": 0, "running": 0, "top": []})
    assert "Top 5" not in view(capsys)
