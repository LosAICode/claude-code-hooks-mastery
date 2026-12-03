"""CC93: every session the conductor starts or resumes is told which command forms don't-ask mode refuses.

The forms were probed one variable at a time on 2026-12-02 (``reports/dont-ask-refusals-2026-12-02.md``). Only the
text changes: the mode, the settings file and its rules stay as they were. Nothing launches here."""
import pytest

import prompt_conduct as pcd

PATH = "/r/docs/Prompts/ops/Ops-CC1-X.md"
FORMS = ("git -C", "`VAR=x cmd`", "`$(…)`", "`env`", "`>`", "`\\cp`", "EnterWorktree", "Read tool", "/var/tmp",
         "NEUROGEN_SKIP_EVENTLET_MONKEYPATCH=1")


@pytest.fixture
def cfg():
    return pcd.config({"conduct": {"enabled": True}})


def test_the_note_names_each_probed_form():
    for form in FORMS:
        assert form in pcd.DONT_ASK_NOTE, form


def test_launch_text_starts_with_run_and_carries_the_note(cfg):
    argv = pcd._argv_launch(cfg, "cc-ops-CC1", PATH)
    assert argv[-1] == f"run {PATH}\n\n{pcd.DONT_ASK_NOTE}"


def test_launch_text_keeps_the_land_note(cfg):
    argv = pcd._argv_launch(cfg, "cc-ops-CC1", PATH, "land only")
    assert argv[-1] == f"run {PATH}\n\nland only\n\n{pcd.DONT_ASK_NOTE}"


@pytest.mark.parametrize("stage,mode", [("plan", "plan"), ("build", "dontAsk"), ("question", "dontAsk")])
def test_resume_text_keeps_the_owners_words_first_and_carries_the_note(cfg, stage, mode):
    argv = pcd._argv_resume(cfg, "s9", "cc-ops-CC9", stage, "split step 3")
    assert argv[-1] == f"split step 3\n\n{pcd.DONT_ASK_NOTE}"
    assert argv[argv.index("--permission-mode") + 1] == mode
    assert argv[argv.index("--settings") + 1] == cfg["settings"]
    assert not any("skip-permissions" in a for a in argv)
