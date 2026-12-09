"""Owner 12-08: the conductor resumes a build (or question) turn on the build model at ``build_effort`` (medium).

Without ``--effort`` a resume ran at the saved per-model level (high). A plan-stage resume carries no ``--effort``;
an empty ``build_effort`` turns the flag off. Nothing launches here."""
import pytest

import prompt_conduct as pcd


@pytest.fixture
def cfg():
    return pcd.config({"conduct": {"enabled": True}})


@pytest.mark.parametrize("stage", ["build", "question"])
def test_build_and_question_resume_carry_medium_effort_after_the_model(cfg, stage):
    argv = pcd._argv_resume(cfg, "s9", "cc-ops-CC9", stage, "go")
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--model") + 1] == cfg["build_model"]
    assert argv.index("--effort") == argv.index("--model") + 2
    assert argv[-1] == f"go\n\n{pcd.DONT_ASK_NOTE}"


def test_plan_resume_has_no_effort(cfg):
    argv = pcd._argv_resume(cfg, "s9", "cc-ops-CC9", "plan", "go")
    assert "--effort" not in argv
    assert argv[-1] == f"go\n\n{pcd.DONT_ASK_NOTE}"


def test_launch_has_no_effort(cfg):
    assert "--effort" not in pcd._argv_launch(cfg, "cc-ops-CC1", "/r/x.md")


def test_configured_effort_is_used():
    c = pcd.config({"conduct": {"build_effort": "low"}})
    argv = pcd._argv_resume(c, "s9", "cc-ops-CC9", "build", "go")
    assert argv[argv.index("--effort") + 1] == "low"
    assert argv[-1] == f"go\n\n{pcd.DONT_ASK_NOTE}"


@pytest.mark.parametrize("off", ["", None])
def test_empty_effort_means_no_flag(off):
    c = pcd.config({"conduct": {"build_effort": off}})
    argv = pcd._argv_resume(c, "s9", "cc-ops-CC9", "build", "go")
    assert "--effort" not in argv
    assert argv[-1] == f"go\n\n{pcd.DONT_ASK_NOTE}"
