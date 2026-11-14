# ruff: noqa: F811  (the tests take fixtures imported by name)
"""NF20261113km (2026-11-14, #1119): the night before ran no results for a file's suite (11-10..11-12: the sandbox
died at `ip link set lo up`, files=0), so its first failing night must not claim the file "had passed the night
before" or that "no merge since <sha> selects it": it is the first night with results for this file."""
import nightly as nt
from test_command_center_cc29 import gh, morning_dirs  # noqa: F401
from test_command_center_cc29b import NEW_X, NEW_Y, fix_prompts, night_json
from test_command_center_cc9 import box, fakebin, run  # noqa: F401

LAST_NO_SANDBOX = {'date': '2026-11-12', 'failures': [],
                   'suites': {'sandbox': {'files': 0}, 'pure': {'files': 1641}}}


def test_a_full_file_after_a_night_with_no_sandbox_results_is_a_first_result():
    full, pure = nt.mark_new([{'file': 'a', 'kind': 'full'}, {'file': 'b', 'kind': 'pure'}], LAST_NO_SANDBOX)
    assert full['new_tonight'] and full['first_results']
    assert pure['new_tonight'] and not pure['first_results']


def test_a_night_with_sandbox_results_is_not_a_first_result():
    last = {'date': '2026-11-13', 'failures': [], 'suites': {'sandbox': {'files': 400}, 'pure': {'files': 1641}}}
    assert not nt.mark_new([{'file': 'a', 'kind': 'full'}], last)[0]['first_results']
    # an older night with no `suites` record is not called empty
    assert not nt.mark_new([{'file': 'a', 'kind': 'full'}], {'date': 'x', 'failures': []})[0]['first_results']


def test_a_first_result_is_not_traced_as_no_merge_selects_it():
    night = nt.Night.__new__(nt.Night)
    night.suspects = lambda since, sha: []
    night.selects = lambda root, sus: {}
    fails = [{'file': 'a', 'new_tonight': True, 'first_results': True},
             {'file': 'b', 'new_tonight': True, 'first_results': False}]
    night.trace(fails, 'abcdef1234567', 'f' * 40, None)
    assert fails[0]['trace_note'] == 'first night with results for this file'
    assert 'selects it' in fails[1]['trace_note']


def test_its_fix_prompt_says_first_night_with_results(box, gh, morning_dirs):
    night_json(morning_dirs[0], new=[dict(NEW_Y, first_results=True)], last_night="2026-11-12")
    assert run("night-fixes", "--no-commit") == 0
    text = (box / fix_prompts(box)[0]).read_text()
    assert "first night with results for this file" in text
    assert "had passed the night before" not in text
    assert "no merge since the last green night" not in text


def test_a_file_with_results_the_night_before_still_says_it_passed(box, gh, morning_dirs):
    night_json(morning_dirs[0], new=[NEW_X], last_night="2026-11-12")
    assert run("night-fixes", "--no-commit") == 0
    assert "had passed the night before" in (box / fix_prompts(box)[0]).read_text()
