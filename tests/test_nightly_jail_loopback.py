"""The night's jail keeps loopback working under cron's PATH (NF20261110ab, #1014).

The 21:00 cron line sets no PATH, so cron's /usr/bin:/bin hid /usr/sbin/ip; `ip link set lo up`
failed silently, lo stayed down, and every pure test with a 127.0.0.1 listener failed with
Errno 101 (11-10 night: webhook hub followups, ag2 history, api connection, s7-7). The self-check
passed anyway because it only checked that things were refused.

This file starts a real network + mount namespace (root only), unlike test_nightly_cc27.py.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

JAIL = Path(__file__).resolve().parent.parent / 'scripts' / 'nightly_jail.sh'
CRON_ENV = {'PATH': '/usr/bin:/bin', 'HOME': '/root'}

pytestmark = pytest.mark.skipif(os.geteuid() != 0 or not shutil.which('unshare'),
                                reason='the jail needs root and unshare')


def _jail(*args):
    return subprocess.run([str(JAIL), *args], env=CRON_ENV, capture_output=True, text=True, timeout=60)


def test_the_selfcheck_proves_loopback_under_crons_path():
    proc = _jail('--selfcheck')
    assert 'loopback up' in proc.stdout, proc.stdout + proc.stderr
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_a_command_in_the_jail_reaches_its_own_listener_under_crons_path():
    code = ('import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1); '
            'c = socket.create_connection(s.getsockname(), timeout=3); print("connected")')
    proc = _jail('--', '/usr/bin/python3', '-c', code)
    assert proc.returncode == 0 and 'connected' in proc.stdout, proc.stdout + proc.stderr
