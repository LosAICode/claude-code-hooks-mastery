"""CC103: a sandbox file that breaks (a 21:00 load timeout) reruns right after the sandbox suite, before the pure
suite, which runs to the deadline and left no time for it on 2026-12-02 (``reruns: []``, two false fix prompts)."""
from datetime import datetime

import pytest
from test_nightly_cc27 import FakeNight, meminfo  # noqa: F401 - a fixture, used through pytestmark

pytestmark = pytest.mark.usefixtures('meminfo')

LISTS = {'pure': ['tests/test_p.py'], 'guarded': [], 'full': ['tests/test_f.py']}


def _order(n):
    return [(c[0], c[1]) for c in n.calls if c[0] in ('sandbox', 'pure')]


def test_a_broken_sandbox_file_reruns_before_the_pure_suite(tmp_path):
    plan = {'tests/test_p.py': ['PASS'], 'tests/test_f.py': ['BROKEN', 'PASS']}
    n = FakeNight(tmp_path, plan, LISTS)
    night = n.run()
    assert _order(n) == [('sandbox', '1'), ('sandbox', 'r'), ('pure', 'p-1')]
    assert night['reruns'] == ['tests/test_f.py'] and night['verdict'] == 'green'


def test_a_broken_pure_file_still_reruns_after_the_pure_suite(tmp_path):
    plan = {'tests/test_p.py': ['BROKEN', 'PASS'], 'tests/test_f.py': ['BROKEN', 'PASS']}
    n = FakeNight(tmp_path, plan, LISTS)
    night = n.run()
    assert _order(n) == [('sandbox', '1'), ('sandbox', 'r'), ('pure', 'p-1'), ('pure', 'r-1')]
    assert night['reruns'] == ['tests/test_f.py', 'tests/test_p.py'] and night['verdict'] == 'green'


def test_a_pure_suite_that_runs_to_the_deadline_leaves_the_sandbox_rerun_done(tmp_path):
    """The 12-02 night: the pure suite ends minutes before 07:00, so only the early rerun can happen."""
    calls = []

    def clock():
        late = any(c[0] == 'pure' for c in calls)
        return datetime(2026, 11, 10, 6, 58) if late else datetime(2026, 11, 9, 21, 30)

    plan = {'tests/test_p.py': ['BROKEN', 'PASS'], 'tests/test_f.py': ['BROKEN', 'PASS']}
    n = FakeNight(tmp_path, plan, LISTS, now=clock)
    n.calls = calls
    night = n.run()
    assert _order(n) == [('sandbox', '1'), ('sandbox', 'r'), ('pure', 'p-1')]
    assert night['reruns'] == ['tests/test_f.py']
    assert [f['file'] for f in night['failures']] == ['tests/test_p.py']
