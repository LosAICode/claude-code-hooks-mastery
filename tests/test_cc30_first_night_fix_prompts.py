# ruff: noqa: F811  (the tests take fixtures imported by name)
"""CC30 (2026-11-11, #1023): a fix prompt from a night with no night before it does not claim the file passed then
(the loopback half of CC30 landed first as NF20261110ab, #1014)."""
from test_command_center_cc29 import gh, morning_dirs  # noqa: F401
from test_command_center_cc29b import NEW_X, NEW_Y, fix_prompts, night_json
from test_command_center_cc9 import box, fakebin, run  # noqa: F401


def test_a_first_night_fix_prompt_does_not_claim_the_night_before(box, gh, morning_dirs):
    night_json(morning_dirs[0], new=[NEW_Y], last_night=None)
    assert run("night-fixes", "--no-commit") == 0
    text = (box / fix_prompts(box)[0]).read_text()
    assert "had passed the night before" not in text
    assert "no night before it" in text and "tests/known_failures.txt" in text
    assert "no merge since the last green night" not in text


def test_a_later_night_still_says_it_passed_the_night_before(box, gh, morning_dirs):
    night_json(morning_dirs[0], new=[NEW_X], last_night="2026-10-28")
    assert run("night-fixes", "--no-commit") == 0
    assert "had passed the night before" in (box / fix_prompts(box)[0]).read_text()


def test_a_night_without_the_key_is_not_called_a_first_night(box, gh, morning_dirs):
    night_json(morning_dirs[0], new=[NEW_Y])  # older nights carry no last_night at all
    assert run("night-fixes", "--no-commit") == 0
    assert "no night before it" not in (box / fix_prompts(box)[0]).read_text()
