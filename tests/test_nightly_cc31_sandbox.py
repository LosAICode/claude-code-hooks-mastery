"""CC31 (2026-11-13): the night's sandbox half gave no results on 11-10, 11-11 and 11-12.

Cron's PATH (/usr/bin:/bin) has no /usr/sbin, so the sandbox's `ip link set lo up` failed with exit 127 before any
test ran, and `sandbox_exec` kept only stdout, so the "ip: command not found" never reached the report.
Pure: `subprocess.run` is faked; nothing here starts a sandbox.
"""
import json
import os
import shutil
import subprocess
from datetime import datetime

import pytest

import nightly as nt


@pytest.mark.skipif(not (os.path.exists('/usr/sbin/ip') and os.path.exists('/usr/sbin/runuser')),
                    reason='this box has no /usr/sbin/ip or /usr/sbin/runuser')
@pytest.mark.parametrize('tool', ['ip', 'runuser'])
def test_crons_path_finds_the_sandboxs_sbin_tools(tool):
    assert shutil.which(tool, path=nt.full_path('/usr/bin:/bin')) == f'/usr/sbin/{tool}'


def _night(tmp_path, monkeypatch, run):
    n = nt.Night('2026-11-09', repo=tmp_path / 'repo', deadline=datetime(2026, 11, 10, 7, 0),
                 now=lambda: datetime(2026, 11, 9, 21, 0), out_dir=tmp_path / 'out', report_dir=tmp_path / 'r',
                 log=lambda m: None)
    n.work.mkdir(parents=True)
    monkeypatch.setattr(n, 'tree', lambda name, sha, venv=True: tmp_path / name)
    monkeypatch.setattr(nt.subprocess, 'run', run)
    return n


def test_a_sandbox_that_dies_at_once_names_its_error_and_exit_code(tmp_path, monkeypatch):
    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 127, stdout=f'results: {tmp_path}/nowhere.txt\n',
                                           stderr='run_sandboxed_tests.sh: line 116: ip: command not found\n')

    n = _night(tmp_path, monkeypatch, run)
    assert n.sandbox_exec('c' * 40, ['tests/test_a.py'], '1') == []
    log = (n.work / 'sandbox-1.log').read_text()
    assert 'ip: command not found' in log
    assert f'results: {tmp_path}/nowhere.txt' in log
    [line] = n.night['unfinished']
    assert line.startswith('sandbox (1): no results, exit 127'), line


def test_a_sandbox_with_results_still_keeps_its_stderr(tmp_path, monkeypatch):
    res = tmp_path / 'res'
    res.mkdir()
    (res / 'r.json').write_text(json.dumps({'results': [{'file': 'tests/test_a.py', 'verdict': 'PASS'}]}))

    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout=f'PASS tests/test_a.py\nresults: {res}/r.txt\n',
                                           stderr='WARNING: a warning the run printed\n')

    n = _night(tmp_path, monkeypatch, run)
    assert n.sandbox_exec('c' * 40, ['tests/test_a.py'], '1') == [{'file': 'tests/test_a.py', 'verdict': 'PASS'}]
    log = (n.work / 'sandbox-1.log').read_text()
    assert 'PASS tests/test_a.py' in log and 'a warning the run printed' in log
    assert n.night['unfinished'] == []


def test_a_sandbox_stopped_at_the_deadline_keeps_its_partial_output(tmp_path, monkeypatch):
    def run(cmd, **kw):  # on POSIX, TimeoutExpired carries bytes even with text=True
        raise subprocess.TimeoutExpired(cmd, 60, output=b'PASS tests/test_a.py\n', stderr=b'partial stderr\n')

    n = _night(tmp_path, monkeypatch, run)
    assert n.sandbox_exec('c' * 40, ['tests/test_a.py', 'tests/test_b.py'], '1') == []
    log = (n.work / 'sandbox-1.log').read_text()
    assert 'PASS tests/test_a.py' in log and 'partial stderr' in log
    assert n.night['unfinished'][0] == 'sandbox (1): stopped at the deadline'
    assert n.night['unfinished'][1].startswith('sandbox (1): no results (see ')
