"""CC27 (2026-11-09): the night runs every test file on main, report-only, and traces each new failure to the merge
that brought it. Pure: the decisions are functions, and the orchestration runs with fakes for git, the sandbox,
the jail and the pure runner (nothing here starts a test, a worktree or a namespace)."""
import inspect
import json
import re
from datetime import datetime
from pathlib import Path

import pytest

import nightly as nt

SRC = Path(nt.__file__).read_text()


# --- decisions ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('start,want', [
    ('2026-11-09T21:00', '2026-11-10T07:00'),
    ('2026-11-10T00:30', '2026-11-10T07:00'),
    ('2026-11-10T06:59', '2026-11-10T07:00'),
    ('2026-11-10T07:00', '2026-11-11T07:00'),
])
def test_deadline_is_the_next_seven_oclock(start, want):
    assert nt.deadline_for(datetime.fromisoformat(start)) == datetime.fromisoformat(want)


@pytest.mark.parametrize('now,want', [('2026-11-09T21:00', '2026-11-09'), ('2026-11-10T00:30', '2026-11-09'),
                                      ('2026-11-10T11:59', '2026-11-09'), ('2026-11-10T12:00', '2026-11-10')])
def test_a_night_after_midnight_belongs_to_the_evening_before(now, want):
    assert nt.night_date(datetime.fromisoformat(now)) == want


def test_two_chunks_only_with_three_gb_available():
    assert nt.mem_available_mb('MemTotal: 7000000 kB\nMemAvailable:    3145728 kB\n') == 3072
    assert nt.chunk_slots(3072) == 2 and nt.chunk_slots(3071) == 1 and nt.chunk_slots(0) == 1


def test_chunks_keep_order_and_size():
    assert nt.chunks(list('abcdefg'), 3) == [['a', 'b', 'c'], ['d', 'e', 'f'], ['g']]


@pytest.mark.parametrize('res,want', [
    ({'verdict': 'BROKEN'}, True),
    ({'verdict': 'NEW-FAILURES', 'output_tail': 'psycopg2.OperationalError: Connection refused'}, True),
    ({'verdict': 'NEW-FAILURES', 'output_tail': 'assert 1 == 2'}, False),
    ({'verdict': 'PASS'}, False),
    ({'verdict': 'KNOWN-FAILURES', 'output_tail': 'Connection refused'}, False),
])
def test_rerun_once_only_broken_or_connection_refused(res, want):
    assert nt.needs_rerun(res) is want


def test_a_rerun_replaces_the_first_result():
    first = [{'file': 'a', 'verdict': 'BROKEN'}, {'file': 'b', 'verdict': 'PASS'}]
    out = nt.merge_results(first, [{'file': 'a', 'verdict': 'PASS'}])
    assert out == [{'file': 'a', 'verdict': 'PASS', 'rerun': True}, {'file': 'b', 'verdict': 'PASS'}]
    assert nt.summary_line(out) == 'SUMMARY PASS=2 | files=2 | OK'


def test_new_tonight_against_the_last_finished_night():
    fails = [{'file': 'a'}, {'file': 'b'}]
    assert [f['new_tonight'] for f in nt.mark_new(fails, None)] == [True, True]
    last = {'date': '2026-11-08', 'failures': [{'file': 'b', 'since': '2026-11-05'}]}
    a, b = nt.mark_new(fails, last)
    assert a['new_tonight'] and a['since'] is None
    assert not b['new_tonight'] and b['since'] == '2026-11-05'


@pytest.mark.parametrize('pairs,want', [
    ([('m1', False, False), ('m2', True, False)], 'm2'),
    ([('m1', True, True), ('m2', True, False)], 'm2'),
    ([('m1', True, True)], None),            # already failing before it: not this merge
    ([('m1', True, None)], None),            # the parent did not run: not traced
    ([('m1', None, False)], None),
    ([], None),
])
def test_the_merge_that_brought_it_fails_while_its_parent_passes(pairs, want):
    assert nt.brought_by(pairs) == want


def test_issue_and_verdict_and_results_path():
    assert nt.issue_of('Merge ops-cc26-tracking: x (CC26, #959)') == '959'
    assert nt.issue_of('Merge branch x') is None
    assert nt.verdict_of({'unfinished': ['x']}) == 'unfinished'
    assert nt.verdict_of({'failures': [{'new_tonight': True}]}) == 'new-failures'
    assert nt.verdict_of({'failures': [{'new_tonight': False}]}) == 'failures-known'
    assert nt.verdict_of({'failures': []}) == 'green'
    out = 'PASS x\nresults: /var/lib/neurogen-test/results/20261110T010203-77.txt\n'
    assert nt.parse_results_path(out) == '/var/lib/neurogen-test/results/20261110T010203-77.json'
    assert nt.parse_results_path('no line') is None


def test_the_report_names_each_new_failure_its_nodes_and_its_merge():
    night = {'date': '2026-11-09', 'main_sha': 'a' * 40, 'started': 's', 'finished': 'f', 'deadline': 'd',
             'verdict': 'new-failures', 'suites': {'pure': {'summary': 'SUMMARY PASS=1 | files=1 | OK', 'seconds': 120}},
             'failures': [{'file': 'tests/test_x.py', 'kind': 'pure', 'verdict': 'NEW-FAILURES', 'new_tonight': True,
                           'nodes': ['tests/test_x.py::test_a'],
                           'brought_by': {'merge': 'b' * 40, 'subject': 'Merge l20 (L20, #916)', 'issue': '916'}},
                          {'file': 'tests/test_y.py', 'kind': 'full', 'verdict': 'BROKEN', 'new_tonight': False,
                           'nodes': [], 'since': '2026-11-07'}],
             'reruns': ['tests/test_z.py'], 'unfinished': []}
    md = nt.render_report(night)
    assert md.startswith('# Night 2026-11-09: new-failures')
    assert '`tests/test_x.py::test_a`' in md and 'brought by `bbbbbbbbb` Merge l20 (L20, #916)' in md
    assert 'since 2026-11-07' in md and 'Reran once: `tests/test_z.py`' in md and 'pure: SUMMARY' in md


def test_report_only_by_construction():
    """It merges nothing, pushes nothing, restarts nothing and writes no prompt (CC27: report-only): every git
    subcommand it runs reads, or adds/removes its own worktrees."""
    subs = set(re.findall(r"self\.git\('([\w-]+)'", SRC))
    subs |= set(re.findall(r"'git', '-C', str\([^)]*\), '([\w-]+)'", SRC))
    subs |= set(re.findall(r"\['git', '-C', str\(self\.repo\), '([\w-]+)'", SRC))
    assert subs and subs <= {'rev-parse', 'log', 'diff', 'worktree', 'cat-file'}, subs
    assert set(re.findall(r"'worktree', '(\w+)'", SRC)) <= {'add', 'remove', 'prune'}
    for bad in ('systemctl', 'restart_web', 'deploy_launch', 'prompt_center', 'command_center', 'set_status',
                'gh issue', 'git push'):
        assert bad not in SRC, bad


# NF20261110ac: cron's PATH is /usr/bin:/bin, where cPanel's `php` is php-cgi (prints a Content-type header first).
# CC31: it has no /usr/sbin either (`ip`, `runuser`: the sandbox died at once); appended, so no name resolves anew.
@pytest.mark.parametrize('given,want', [
    ('/usr/bin:/bin', '/usr/local/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'),
    ('', '/usr/local/sbin:/usr/local/bin:/usr/sbin:/sbin'),
    ('/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/root/bin',
     '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/root/bin'),
    ('/root/bin:/usr/local/bin:/usr/bin', '/usr/local/sbin:/root/bin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin'),
])
def test_the_night_puts_usr_local_ahead_of_crons_path(given, want):
    assert nt.full_path(given) == want


def test_the_night_sets_its_path_before_anything_runs():
    body = inspect.getsource(nt.main)
    assert "os.environ['PATH'] = full_path(" in body
    assert body.index("os.environ['PATH']") < body.index('Night(')


@pytest.mark.skipif(not Path('/usr/local/bin/php').exists(), reason='no cPanel php wrapper on this box')
def test_crons_path_finds_the_cli_php():
    import shutil
    assert shutil.which('php', path=nt.full_path('/usr/bin:/bin')) == '/usr/local/bin/php'


# --- the orchestration, with fakes --------------------------------------------------------------------------------

class FakeNight(nt.Night):
    """Every box-touching method replaced: results come from ``plan`` (file -> verdicts in order of runs)."""

    def __init__(self, tmp, plan, lists, fails_at=None, suspects=(), touch=None, now=None, **kw):
        self.plan = {k: list(v) for k, v in plan.items()}
        self.lists, self._fails_at, self._suspects, self._touch = lists, fails_at or {}, list(suspects), touch or {}
        self.calls = []
        clock = now or (lambda: datetime(2026, 11, 9, 21, 0))
        super().__init__('2026-11-09', repo=tmp / 'repo', deadline=datetime(2026, 11, 10, 7, 0), now=clock,
                         out_dir=tmp / 'out', report_dir=tmp / 'reports', log=lambda m: None, **kw)

    def git(self, *args, cwd=None):
        self.calls.append(('git',) + args)
        return {'rev-parse': 'c' * 40}.get(args[0], '')

    def disk_ok(self):
        return True

    def tree(self, name, sha, venv=True):
        self.calls.append(('tree', name, sha))
        return Path('/nowhere') / name

    def drop_trees(self):
        self.calls.append(('drop',))

    def classify(self, root):
        return {k: list(v) for k, v in self.lists.items()}

    def jail_ok(self):
        return True, ''

    def _res(self, f):
        v = self.plan[f].pop(0)
        return {'file': f, 'verdict': v, 'new_failures': [f + '::test_n'] if v == 'NEW-FAILURES' else [],
                'output_tail': 'Connection refused' if v == 'BROKEN' else ''}

    def sandbox_exec(self, sha, files, tag):
        self.calls.append(('sandbox', tag, tuple(files)))
        return [self._res(f) for f in files]

    def run_pure_chunk(self, root, files, idx):
        self.calls.append(('pure', idx, tuple(files)))
        return [self._res(f) for f in files]

    def suspects(self, since, sha):
        return self._suspects

    def selects(self, root, sus):
        return self._touch

    def fails_at(self, rev, file, by_kind, tag):
        self.calls.append(('fails_at', rev, file))
        return self._fails_at.get(rev)


def test_a_test_the_merge_added_does_not_fail_before_it(tmp_path, monkeypatch):
    n = nt.Night('2026-11-09', repo=tmp_path, out_dir=tmp_path / 'o', report_dir=tmp_path / 'r', log=lambda m: None)
    monkeypatch.setattr(n, 'git', lambda *a, **k: 'p' * 40)
    monkeypatch.setattr(n, 'exists_at', lambda sha, f: False)
    monkeypatch.setattr(n, 'run_files', lambda *a: pytest.fail('ran a file that is not there'))
    assert n.fails_at('m^1', 'tests/test_new.py', {'pure': ['tests/test_new.py']}, 't1') is False


@pytest.fixture
def meminfo(tmp_path, monkeypatch):
    def put(mb):
        p = tmp_path / 'meminfo'
        p.write_text(f'MemAvailable: {mb * 1024} kB\n')
        monkeypatch.setattr(nt, 'MEMINFO', str(p))
    put(1000)
    return put


def test_a_green_night_after_one_rerun(tmp_path, meminfo):
    lists = {'pure': ['tests/test_p.py'], 'guarded': ['tests/test_g.py'], 'full': ['tests/test_f.py']}
    plan = {'tests/test_p.py': ['PASS'], 'tests/test_g.py': ['PASS'], 'tests/test_f.py': ['BROKEN', 'PASS']}
    n = FakeNight(tmp_path, plan, lists)
    night = n.run()
    assert night['verdict'] == 'green' and night['status'] == 'finished'
    assert night['reruns'] == ['tests/test_f.py'] and night['failures'] == []
    assert [c[1] for c in n.calls if c[0] == 'sandbox'] == ['1', 'r']
    assert ('drop',) in n.calls
    saved = json.loads((tmp_path / 'out' / '2026-11-09.json').read_text())
    assert saved['verdict'] == 'green' and saved['main_sha'] == 'c' * 40
    assert (tmp_path / 'reports' / '2026-11-09.md').read_text().startswith('# Night 2026-11-09: green')


def test_a_new_failure_is_traced_to_the_merge_that_brought_it(tmp_path, meminfo):
    lists = {'pure': ['tests/test_p.py'], 'guarded': [], 'full': []}
    sus = [{'merge': 'm1' * 20, 'subject': 'Merge a (A1, #1)', 'issue': '1'},
           {'merge': 'm2' * 20, 'subject': 'Merge b (B2, #2)', 'issue': '2'}]
    touch = {'m1' * 20: {'tests/test_p.py'}, 'm2' * 20: {'tests/test_p.py'}}
    fails_at = {'m1' * 20: False, 'm1' * 20 + '^1': False, 'm2' * 20: True, 'm2' * 20 + '^1': False}
    n = FakeNight(tmp_path, {'tests/test_p.py': ['NEW-FAILURES']}, lists, fails_at, sus, touch)
    night = n.run()
    f, = night['failures']
    assert night['verdict'] == 'new-failures' and f['new_tonight']
    assert f['nodes'] == ['tests/test_p.py::test_n']
    assert f['brought_by'] == {'merge': 'm2' * 20, 'subject': 'Merge b (B2, #2)', 'issue': '2'}
    assert len([c for c in n.calls if c[0] == 'fails_at']) == 4


def test_a_failure_no_merge_selects_is_reported_untraced(tmp_path, meminfo):
    lists = {'pure': ['tests/test_p.py'], 'guarded': [], 'full': []}
    sus = [{'merge': 'm1' * 20, 'subject': 's', 'issue': None}]
    n = FakeNight(tmp_path, {'tests/test_p.py': ['NEW-FAILURES']}, lists, {}, sus, {'m1' * 20: set()})
    f, = n.run()['failures']
    assert f['brought_by'] is None and 'selects it' in f['trace_note']
    assert not [c for c in n.calls if c[0] == 'fails_at']


def test_the_trace_stops_at_its_budget(tmp_path, meminfo, monkeypatch):
    monkeypatch.setattr(nt, 'MAX_TRACE_RUNS', 4)
    lists = {'pure': ['tests/test_p.py'], 'guarded': [], 'full': []}
    sus = [{'merge': f'{i}' * 40, 'subject': str(i), 'issue': None} for i in range(1, 6)]
    touch = {s['merge']: {'tests/test_p.py'} for s in sus}
    n = FakeNight(tmp_path, {'tests/test_p.py': ['NEW-FAILURES']}, lists, {}, sus, touch)
    f, = n.run()['failures']
    assert len([c for c in n.calls if c[0] == 'fails_at']) == 4 and f['trace_note'] == 'trace budget or deadline reached'


def test_past_the_deadline_nothing_starts_and_the_night_says_unfinished(tmp_path, meminfo):
    lists = {'pure': ['tests/test_p.py'], 'guarded': [], 'full': ['tests/test_f.py']}
    late = lambda: datetime(2026, 11, 10, 6, 58)  # noqa: E731
    n = FakeNight(tmp_path, {'tests/test_p.py': ['PASS'], 'tests/test_f.py': ['PASS']}, lists, now=late)
    night = n.run()
    assert night['verdict'] == 'unfinished'
    assert any('deadline' in u for u in night['unfinished'])
    assert not [c for c in n.calls if c[0] in ('pure', 'sandbox')]


def test_two_pure_chunks_run_at_once_only_with_memory(tmp_path, meminfo, monkeypatch):
    monkeypatch.setattr(nt, 'CHUNK', 1)
    files = [f'tests/test_{i}.py' for i in range(4)]
    lists = {'pure': files, 'guarded': [], 'full': []}
    n = FakeNight(tmp_path, {f: ['PASS'] for f in files}, lists)
    assert n.run()['suites']['pure']['summary'] == 'SUMMARY PASS=4 | files=4 | OK'
    assert len([c for c in n.calls if c[0] == 'pure']) == 4


def test_a_failed_jail_selfcheck_skips_the_pure_suite(tmp_path, meminfo):
    lists = {'pure': ['tests/test_p.py'], 'guarded': [], 'full': []}
    n = FakeNight(tmp_path, {'tests/test_p.py': ['PASS']}, lists)
    n.jail_ok = lambda: (False, 'jail: ✗ vault key visible')
    night = n.run()
    assert night['verdict'] == 'unfinished' and 'jail self-check failed' in night['unfinished'][0]
    assert not [c for c in n.calls if c[0] == 'pure']


def test_dry_run_classifies_and_runs_nothing(tmp_path, meminfo):
    lists = {'pure': ['tests/test_p.py'], 'guarded': [], 'full': ['tests/test_f.py']}
    n = FakeNight(tmp_path, {}, lists, dry_run=True)
    night = n.run()
    assert night['dry_run'] and night['counts'] == {'pure': 1, 'guarded': 0, 'full': 1}
    assert night['status'] == night['verdict'] == 'dry-run'  # never the baseline, never "done tonight"
    assert not [c for c in n.calls if c[0] in ('pure', 'sandbox')]


def test_a_crash_still_finishes_an_honest_night(tmp_path, meminfo):
    n = FakeNight(tmp_path, {}, {'pure': [], 'guarded': [], 'full': []})

    def boom(root):
        raise RuntimeError('classifier missing')
    n.classify = boom
    night = n.run()
    assert night['status'] == 'finished' and night['verdict'] == 'unfinished'
    assert 'crashed: RuntimeError: classifier missing' in night['unfinished'][0] and ('drop',) in n.calls


def test_the_last_finished_night_is_the_baseline(tmp_path, meminfo):
    out = tmp_path / 'out'
    out.mkdir()
    (out / '2026-11-07.json').write_text(json.dumps({'date': '2026-11-07', 'status': 'finished', 'main_sha': 'x',
                                                     'failures': [{'file': 'tests/test_p.py', 'since': '2026-11-06'}]}))
    (out / '2026-11-08.json').write_text(json.dumps({'date': '2026-11-08', 'status': 'running'}))
    lists = {'pure': ['tests/test_p.py'], 'guarded': [], 'full': []}
    n = FakeNight(tmp_path, {'tests/test_p.py': ['NEW-FAILURES']}, lists)
    night = n.run()
    f, = night['failures']
    assert night['last_night'] == '2026-11-07' and not f['new_tonight'] and f['since'] == '2026-11-06'
    assert night['verdict'] == 'failures-known'


def test_progress_lines_are_timestamped_and_flushed(monkeypatch):
    """The launcher sends stdout to the night's log; an unflushed print stays invisible until the night ends."""
    seen = []
    monkeypatch.setattr('builtins.print', lambda *a, **k: seen.append((a, k)))
    nt.say('sandbox: SUMMARY PASS=2')
    (msg,), kw = seen[0]
    assert re.match(r'^\d\d:\d\d:\d\d sandbox: SUMMARY PASS=2$', msg) and kw.get('flush') is True
    assert inspect.signature(nt.Night).parameters['log'].default is nt.say  # not bare print


def test_drop_trees_also_removes_tonights_test_temp_dir(tmp_path):
    """The scratch night left /tmp/ngn-<date> behind (11-09)."""
    n = nt.Night('scratch-x', repo=tmp_path, out_dir=tmp_path / 'o', report_dir=tmp_path / 'r', log=lambda m: None)
    n.tmp = tmp_path / 'ngn-scratch-x'
    (n.tmp / 'sub').mkdir(parents=True)
    (n.tmp / 'sub' / 'f.txt').write_text('x')
    n.drop_trees()
    assert not n.tmp.exists()


def test_the_morning_report_reads_a_real_night(tmp_path, meminfo):
    """CC29's prompt_morning reads `new_failures[{file, nodes, brought_by{merge, prompt}}]`; the night writes it."""
    import prompt_morning as pm
    lists = {'pure': ['tests/test_p.py', 'tests/test_q.py'], 'guarded': [], 'full': []}
    sus = [{'merge': 'm2' * 20, 'subject': 'Merge security-l20: x (L20, #916)', 'issue': '916'}]
    out = tmp_path / 'out'
    out.mkdir()
    (out / '2026-11-08.json').write_text(json.dumps({'date': '2026-11-08', 'status': 'finished',
                                                     'failures': [{'file': 'tests/test_q.py'}]}))
    n = FakeNight(tmp_path, {'tests/test_p.py': ['NEW-FAILURES'], 'tests/test_q.py': ['NEW-FAILURES']}, lists,
                  {'m2' * 20: True, 'm2' * 20 + '^1': False}, sus, {'m2' * 20: {'tests/test_p.py'}})
    n.run()
    night = json.loads((out / '2026-11-09.json').read_text())
    assert [f['file'] for f in night['new_failures']] == ['tests/test_p.py'] and night['known'] == ['tests/test_q.py']
    assert night['new_failures'][0]['brought_by']['prompt'] == 'L20'
    lines = pm.night_lines(night)
    assert lines[0].startswith('- Verdict **new-failures**')
    assert lines[1] == '- NEW failure `tests/test_p.py` (1 node): brought by L20 (merge `m2m2m2m2m`)'
    assert nt.prompt_of('Merge branch x') is None and nt.prompt_of('Merge a (CC29b, #985)') == 'CC29b'


def test_cc80_a_finished_night_runs_the_janitor_and_a_dry_one_does_not(tmp_path):
    """CC80: each night ends by removing finished test scratch (/var/tmp hit 99% on 11-29); a dry run removes none."""
    seen = []

    def janitor(do_apply):
        seen.append(do_apply)
        return {'freed': 5, 'rows': [{'action': 'remove'}, {'action': 'keep'}]}

    n = nt.Night('2026-11-09', repo=tmp_path, out_dir=tmp_path / 'o', report_dir=tmp_path / 'r', log=lambda m: None,
                 keep=True, janitor=janitor)
    night = n.finish()
    assert seen == [True]
    assert night['test_scratch'] == {'freed': 5, 'removed': 1, 'kept': 1}
    d = nt.Night('2026-11-10', repo=tmp_path, out_dir=tmp_path / 'o', report_dir=tmp_path / 'r', log=lambda m: None,
                 keep=True, dry_run=True, janitor=janitor)
    d.night['dry_run'] = True
    d.finish()
    assert seen == [True]


def test_cc80_a_janitor_failure_never_fails_the_night(tmp_path):
    def janitor(do_apply):
        raise OSError('boom')

    n = nt.Night('2026-11-09', repo=tmp_path, out_dir=tmp_path / 'o', report_dir=tmp_path / 'r', log=lambda m: None,
                 keep=True, janitor=janitor)
    assert n.finish()['test_scratch'] == {'error': 'boom'}
