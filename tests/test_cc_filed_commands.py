"""CC78: ``cc accept | drop | merge`` on a prompt a session filed. Nothing is deleted; GitHub is a recorder."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
import subprocess

import pytest

import prompt_center as pc
import prompt_issues as pi
from test_command_center_cc9 import box, fakebin, git, run, write_prompt  # noqa: F401
from test_conduct import argv_lines, cbox  # noqa: F401

BODY = "# Fix {n}\n\n## Evidence\nassert 1 == 2 in test_{n}\n\n## Do\n1. Fix it.\n"
META = {"status": "pending", "cost": "0 credits", "filed_by": "s-abc", "accepted": "no"}


@pytest.fixture
def fbox(cbox, monkeypatch):
    calls = []
    monkeypatch.setattr(pi, "gh", lambda repo, *a: calls.append(a) or "")
    for n in (1, 2):
        write_prompt(cbox, f"ops/Ops-F{n}-X.md", {"id": f"F{n}", **META, "issue": f"\"{100 + n}\""}, BODY.format(n=n))
    return cbox, calls


def files(r, n):
    return [p for p in (r / "docs/Prompts").rglob(f"Ops-F{n}-X.md")]


def test_accept_writes_only_accepted_yes(fbox, capsys):
    r, calls = fbox
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "filed")
    meta, body, _ = pc.parse_frontmatter(files(r, 1)[0].read_text())
    assert run("accept", "ops/F1") == 0
    assert "NOT committed" not in capsys.readouterr().out
    after, body2, _ = pc.parse_frontmatter(files(r, 1)[0].read_text())
    assert after == {**meta, "accepted": "yes"} and body2 == body
    # the weekly digest counts an Accept by this subject
    log = subprocess.run(["git", "-C", str(r), "log", "-1", "--format=%s"], capture_output=True, text=True, check=True)
    assert log.stdout.strip() == "docs(prompts): ops/F1 accepted by the owner"
    assert calls == []
    assert run("accept", "ops/F1") == 0 and "already accepted" in capsys.readouterr().out


def test_a_tick_skips_it_until_it_is_accepted(fbox, capsys):
    assert run("conduct", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "start  ops/F1" not in out and "waits for your Accept" in out
    assert run("accept", "ops/F1") == 0
    capsys.readouterr()
    assert run("conduct", "--dry-run") == 0
    assert "start  ops/F1" in capsys.readouterr().out


def test_drop_sets_skipped_and_keeps_the_file(fbox):
    r, calls = fbox
    assert run("drop", "ops/F1") == 0
    assert len(files(r, 1)) == 1
    text = files(r, 1)[0].read_text()
    assert "status: skipped" in text and "assert 1 == 2 in test_1" in text
    assert [c[:3] for c in calls] == [("issue", "close", "101")]


def test_merge_sets_superseded_with_note_and_needs_an_open_target(fbox, capsys):
    r, calls = fbox
    assert run("merge", "ops/F1", "--into", "ops/F1") == 2
    assert run("merge", "ops/F1", "--into", "ops/F99") == 2
    write_prompt(r, "ops/Ops-F3-X.md", {"id": "F3", "status": "skipped"})
    assert run("merge", "ops/F1", "--into", "ops/F3") == 2
    assert "status: pending" in files(r, 1)[0].read_text() and calls == []
    assert run("merge", "ops/F1", "--into", "ops/F2") == 0
    text = files(r, 1)[0].read_text()
    assert "status: superseded" in text and "superseded by docs/Prompts/ops/Ops-F2-X.md" in text
    told = [c for c in calls if c[:3] == ("issue", "comment", "102")]
    assert len(told) == 1 and "ops/F1" in told[0][-1] and "assert 1 == 2 in test_1" in told[0][-1]
    assert [c for c in calls if c[:3] == ("issue", "close", "101")]


@pytest.mark.parametrize("argv", [("accept", "ops/CC99"), ("drop", "ops/CC99"), ("merge", "ops/CC99", "--into", "ops/F1")])
def test_commands_refuse_a_prompt_with_no_filed_by(fbox, capsys, argv):
    r, calls = fbox
    path = r / "docs/Prompts/ops/Ops-CC99-X.md"
    before = path.read_text()
    assert run(*argv) == 2
    assert "no filed_by" in capsys.readouterr().err
    assert path.read_text() == before and calls == []


def test_asks_and_the_landing_list_it_with_its_commands(fbox, capsys):
    assert run("asks") == 0
    out = capsys.readouterr().out
    assert "Filed for you (2)" in out
    for line in ("cc accept ops/F1", "cc merge ops/F1 --into", "cc drop ops/F1"):
        assert line in out
    assert run() == 0
    out = capsys.readouterr().out
    assert "ops/F1" in out and "accept <ref>" in out
