"""CC45 (owner 11-15): the bare /cc prints a pasteable ``→ run <repo>/<rel>`` line under each blocked prompt and each
decision with no live session, and under each Top row; run lines are never clipped; Top keeps at least 3 rows."""
import os
import re

from test_command_center_cc39 import big, landing  # noqa: F401  (the 80-item fixture)

RUN = re.compile(r"^      → run (\S+\.md)$")


def _pairs(lines):
    """(row line, the run line under it or None) for each numbered Needs you row and each Top row."""
    out = []
    for i, x in enumerate(lines):
        if re.match(r"\s{0,3}\d+\s", x) or re.match(r"  #\d+ ", x):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            out.append((x, RUN.match(nxt).group(1) if RUN.match(nxt) else None))
    return out


def test_each_blocked_row_has_an_absolute_run_path_that_exists(big, capsys):  # noqa: F811
    pairs = [(row, path) for row, path in _pairs(landing(capsys)) if "gate/B" in row]
    assert len(pairs) == 7, pairs
    for row, path in pairs:
        assert path and os.path.isabs(path) and os.path.isfile(path), (row, path)
        ident = re.search(r"gate/(B\d+)", row).group(1)
        assert path == str(big["repo"] / f"docs/Prompts/Gate/Pending/Gate-{ident}-Item.md")


def test_each_shown_decision_has_a_run_line(big, capsys):  # noqa: F811
    pairs = [(row, path) for row, path in _pairs(landing(capsys)) if "choice/D" in row]
    assert len(pairs) == 10, pairs  # DECISIONS_SHOWN
    assert all(path and os.path.isfile(path) for _, path in pairs), pairs


def test_a_row_with_a_live_session_gets_no_run_line(big, capsys):  # noqa: F811
    pairs = [(row, path) for row, path in _pairs(landing(capsys)) if "wait000" in row]
    assert pairs and all(path is None for _, path in pairs), pairs


def test_top_keeps_three_rows_each_with_a_run_line(big, capsys):  # noqa: F811
    lines = landing(capsys)
    assert any(re.match(r"Top \d+ of \d+ open", x) for x in lines), lines
    tops = [(row, path) for row, path in _pairs(lines) if row.startswith("  #")]
    assert len(tops) >= 3, tops
    assert all(path and os.path.isfile(path) for _, path in tops), tops


def test_run_lines_are_never_clipped(big, capsys):  # noqa: F811
    runs = [x for x in landing(capsys) if x.startswith("      → run ")]
    assert runs and all(RUN.match(x) and "…" not in x for x in runs), runs


def test_the_blocked_hint_names_the_run_line(big, capsys):  # noqa: F811
    out = "\n".join(landing(capsys))
    assert "--full has each path" not in out
    assert "paste its run line" in out
