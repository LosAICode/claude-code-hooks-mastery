"""CC50 (2026-11-22): MEMORY.md trims itself. Only "Current work" changes: done lines move to memory_index_more.md
first, then the oldest owed lines, until MEMORY.md is at or under its cap; the `open work: /cc work` pointer stays at
the top. Dry run by default; ``--apply`` writes read → temp → ``os.replace`` (never ``open(p, 'w')``: 11-19)."""
import builtins
import os
from datetime import date
from pathlib import Path

import pytest

import memory_trim as mt

TODAY = date(2026, 11, 22)
POINTER = mt.POINTER


class P:
    """The fields of a ``prompt_center.Prompt`` memory_trim reads."""

    def __init__(self, module, pid, status, issue=None):
        self.module, self.id, self.status = module, pid, status
        self.meta = {"issue": issue} if issue else {}


INDEX = [
    P("ops", "CC48", "done", "1345"),
    P("ops", "CC49", "on-main", "1346"),
    P("crm", "CRM14", "done", "1323"),
    P("crm", "CRM13", "on-main", "1322"),
    P("academic", "A23", "done"),
    P("assistants", "A23", "on-main"),
    P("engine", "F37", "superseded"),
    P("engine", "R6", "done"),
]

HEAD = "# Memory\n\n> index only\n\n## Feedback / working rules\n- rule one\n- rule two\n\n"
TAIL = "\n## Infra status\n- infra line\n\n## Security\n- sec line\n"


def line(title, file, rest=""):
    return f"- **[{title}]({file})** {rest}".rstrip() + "\n"


L_CC49 = line("Ops CC49 gate ON MAIN 11-22", "project_ops_cc49_2026_11_22.md", "#1346 `cb1cdca`: proof owed")
L_CC48 = line("Ops CC48 status DONE 11-22", "project_ops_cc48_2026_11_22.md", "#1345 `54b7aa4`: done")
L_CRM14 = line("CRM14 rate limits DONE 11-22", "project_crm14_2026_11_22.md", "#1323: deployed, closed")
L_CRM13 = line("CRM13 board reads ON MAIN 11-21", "project_crm13_2026_11_21.md", "#1322: proof owed")
L_TEXT = line("Text AI to Sonnet 11-20", "project_routing_2026_11_20.md", "admin routing row")
L_META = line("Old note 11-19", "project_old_note_2026_11_19.md", "kept a while")
L_A23 = line("A23 something 11-18", "project_a23_2026_11_18.md", "no issue, ambiguous id")
L_R6 = line("Engine R6 page 11-17", "project_r6_2026_11_17.md", "no issue, unique id")
L_TWO = line("A22 + A19 11-21", "project_two_2026_11_21.md", "#1345 #9999 one unknown")

CURRENT = [L_CC49, L_CC48, L_CRM14, L_CRM13, L_TEXT, L_META, L_A23, L_R6, L_TWO]


def memory_text(entries, pointer=False):
    body = (POINTER + "\n" if pointer else "") + "".join(entries)
    return HEAD + "## Current work\n" + body + TAIL


MORE = "---\nname: memory-index-more\n---\n\n# Memory index — continued\n\n## Moved 11-21\n- **[x](x.md)** old\n"


@pytest.fixture
def memdir(tmp_path):
    d = tmp_path / "memory"
    d.mkdir()
    (d / "project_old_note_2026_11_19.md").write_text(
        "---\nname: old\ndescription: x\nmetadata:\n  type: project\n  status: done\n---\n\nbody\n")
    (d / "project_crm13_2026_11_21.md").write_text("---\nname: crm13\nmetadata:\n  type: project\n---\nbody\n")
    (d / "MEMORY.md").write_text(memory_text(CURRENT))
    (d / "memory_index_more.md").write_text(MORE)
    return d


def run_plan(memdir, cap):
    return mt.plan((memdir / "MEMORY.md").read_text(), (memdir / "memory_index_more.md").read_text(),
                   INDEX, memdir, cap, TODAY)


def entries_of(text):
    return [ln for ln in text.splitlines(keepends=True) if ln.startswith("- **[")]


def test_done_lines_move_even_under_the_cap(memdir):
    r = run_plan(memdir, 10_000_000)
    moved = set(r.moved)
    # CC48 (#1345 done), CRM14 (#1323 done), the metadata status: done note, R6 (unique id, done)
    assert moved == {L_CC48, L_CRM14, L_META, L_R6}
    # on-main, no prompt, an ambiguous id, or one unknown issue: kept
    for kept in (L_CC49, L_CRM13, L_TEXT, L_A23, L_TWO):
        assert kept in r.memory


def test_every_line_in_exactly_one_file_and_order_kept(memdir):
    r = run_plan(memdir, len(HEAD) + len(TAIL) + 400)
    mem_e, more_e = entries_of(r.memory), entries_of(r.more)
    for e in CURRENT:
        assert (e in mem_e) + (e in more_e) == 1, e
    kept = [e for e in CURRENT if e in mem_e]
    assert mem_e == kept  # kept lines stay in their order
    new_more = more_e[1:]  # the old "x" line first
    assert new_more == [e for e in CURRENT if e in new_more]  # moved lines in their original order
    assert r.more.startswith(MORE)


def test_done_first_then_oldest_owed(memdir):
    base = len(memory_text([], pointer=True).encode())
    cap = base + len(L_CC49.encode()) + len(L_CRM13.encode())
    r = run_plan(memdir, cap)
    assert len(r.memory.encode()) <= cap
    assert r.reached
    # decision order: every done line, then owed oldest first (A23 11-18, Text 11-20, then of the two 11-21 lines
    # the lower one in the list, A22 + A19), and no more once under the cap
    assert set(r.order[:4]) == {L_CC48, L_CRM14, L_META, L_R6}
    assert r.order[4:] == [L_A23, L_TEXT, L_TWO]
    assert L_CC49 in r.memory and L_CRM13 in r.memory


def test_cap_holds_and_pointer_stays_first(memdir):
    cap = len(memory_text([], pointer=True).encode()) + 5
    r = run_plan(memdir, cap)
    assert len(r.memory.encode()) <= cap
    body = r.memory.split("## Current work\n", 1)[1]
    assert body.startswith(POINTER + "\n")
    assert POINTER not in r.more


def test_pointer_inserted_once_and_never_duplicated(memdir):
    (memdir / "MEMORY.md").write_text(memory_text(CURRENT, pointer=True))
    r = run_plan(memdir, 10_000_000)
    assert r.memory.count(POINTER) == 1


def test_other_sections_byte_identical(memdir):
    r = run_plan(memdir, 1)
    assert r.memory.startswith(HEAD + "## Current work\n")
    assert r.memory.endswith(TAIL)
    assert not r.reached  # head + tail alone are over a 1-byte cap


def test_moved_lines_go_under_moved_today(memdir):
    r = run_plan(memdir, 10_000_000)
    assert "\n## Moved 11-22\n" in r.more
    tail = r.more.split("\n## Moved 11-22\n", 1)[1]
    assert set(entries_of(tail)) == set(r.moved)


def test_existing_today_heading_is_reused(memdir):
    (memdir / "memory_index_more.md").write_text(MORE + "\n## Moved 11-22\n- **[y](y.md)** earlier today\n")
    r = run_plan(memdir, 10_000_000)
    assert r.more.count("## Moved 11-22") == 1


def test_rerun_after_crash_adds_no_duplicate(memdir):
    """A crash between the two writes leaves the more file written and MEMORY.md not: the re-run removes the lines
    from MEMORY.md and does not append them again."""
    first = run_plan(memdir, 10_000_000)
    (memdir / "memory_index_more.md").write_text(first.more)
    second = run_plan(memdir, 10_000_000)
    for e in first.moved:
        assert second.more.count(e) == 1
        assert e not in second.memory


def test_dry_run_writes_nothing(memdir, capsys):
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in memdir.iterdir()}
    rc = mt.main(["--memory", str(memdir / "MEMORY.md"), "--cap-kb", "0.5", "--today", "2026-11-22"],
                 index=INDEX)
    assert rc in (0, 1)
    after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in memdir.iterdir()}
    assert after == before
    out = capsys.readouterr().out
    assert "dry run" in out and "move" in out


def test_apply_writes_via_temp_and_replace_never_open_w(memdir, monkeypatch):
    targets = {str(memdir / "MEMORY.md"), str(memdir / "memory_index_more.md")}
    real_open = builtins.open

    def guarded(file, mode="r", *a, **k):
        if str(file) in targets and any(c in mode for c in "wa+"):
            raise AssertionError(f"open({file!r}, {mode!r}) on a target")
        return real_open(file, mode, *a, **k)

    replaced = []
    real_replace = os.replace
    monkeypatch.setattr(builtins, "open", guarded)
    monkeypatch.setattr(mt.os, "replace", lambda s, d: (replaced.append(str(d)), real_replace(s, d)))
    rc = mt.main(["--memory", str(memdir / "MEMORY.md"), "--apply", "--today", "2026-11-22", "--no-snapshot"],
                 index=INDEX)
    assert rc == 0
    assert set(replaced) == targets
    assert replaced.index(str(memdir / "memory_index_more.md")) < replaced.index(str(memdir / "MEMORY.md"))
    text = (memdir / "MEMORY.md").read_text()
    assert L_CC48 not in text and L_CC49 in text
    assert L_CC48 in (memdir / "memory_index_more.md").read_text()
    assert not [p for p in memdir.iterdir() if p.name.startswith(".memtrim")]  # no temp left behind


def test_apply_never_deletes_a_memory_file(memdir):
    names = sorted(p.name for p in memdir.iterdir())
    mt.main(["--memory", str(memdir / "MEMORY.md"), "--apply", "--cap-kb", "0.3", "--today", "2026-11-22",
             "--no-snapshot"], index=INDEX)
    assert sorted(p.name for p in memdir.iterdir()) == names


def test_raced_write_aborts_and_writes_nothing(memdir, monkeypatch):
    mem = memdir / "MEMORY.md"
    more = memdir / "memory_index_more.md"
    real_plan = mt.plan

    def plan_then_edit(*a, **k):
        r = real_plan(*a, **k)
        mem.write_text(mem.read_text() + "- **[new](new.md)** another session's line\n")  # a session's Edit lands
        os.utime(mem, ns=(mem.stat().st_atime_ns, mem.stat().st_mtime_ns + 10_000_000))
        return r

    monkeypatch.setattr(mt, "plan", plan_then_edit)
    more_before = more.read_bytes()
    rc = mt.main(["--memory", str(mem), "--apply", "--today", "2026-11-22", "--no-snapshot"], index=INDEX)
    assert rc == 2
    assert more.read_bytes() == more_before
    assert "another session's line" in mem.read_text()


def test_cap_not_reachable_exits_1_and_says_why(memdir, capsys):
    rc = mt.main(["--memory", str(memdir / "MEMORY.md"), "--cap-kb", "0.05", "--today", "2026-11-22"],
                 index=INDEX)
    assert rc == 1
    assert "cap not reached" in capsys.readouterr().out


def test_text_between_entries_stays_with_its_entry():
    text = HEAD + "## Current work\n" + L_CC49 + "  indented note\nstray paragraph\n" + L_CC48 + TAIL
    head, pre, entries, tail = mt.split_section(text)
    assert pre == [] and entries == [L_CC49 + "  indented note\nstray paragraph\n", L_CC48]
    assert head + "".join(entries) + tail == text


def test_section_last_without_newline():
    head, pre, entries, tail = mt.split_section("# M\n## Current work\n" + L_CC49.rstrip("\n"))
    assert entries == [L_CC49] and tail == ""
    assert mt.split_section("# M\n## Current work\nonly text")[1] == ["only text\n"]


def test_cap_read_like_usage_cache():
    assert mt.cap_bytes({"memory_md_cap_kb": 10}) == 10_000
    assert mt.cap_bytes({}) == 10_000


def test_age_from_title_then_file_name(tmp_path):
    assert mt.age_of(line("X 11-20", "project_x_2026_11_18.md"), tmp_path, TODAY) == date(2026, 11, 20)
    assert mt.age_of(line("X", "project_x_2026_11_18.md"), tmp_path, TODAY) == date(2026, 11, 18)
    assert mt.age_of(line("Y 12-30", "y.md"), tmp_path, TODAY) == date(2025, 12, 30)  # a later day = last year
    (tmp_path / "z.md").write_text("x")
    os.utime(tmp_path / "z.md", (1_763_000_000, 1_763_000_000))
    assert mt.age_of(line("Z", "z.md"), tmp_path, TODAY) == date.fromtimestamp(1_763_000_000)


def test_never_called_from_cc():
    src = (Path(__file__).resolve().parent.parent / "scripts" / "command_center.py").read_text()
    assert "memory_trim" not in src
