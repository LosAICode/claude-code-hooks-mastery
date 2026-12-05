#!/usr/bin/env python3
"""The morning after the night (CC29b Do 4, #985): fix prompts from the night, tidy, the proof sweep, the morning
report, then one line to the owner through ops_watch's ``send()`` (e-mail + the admin bell).

The night stays report-only (CC27: ``nightly.py`` writes no prompt), so this is its own script. ``night_launch.sh``
runs it as soon as ``nightly.py test`` ends; cron at 07:20 is the fallback. Once a day (``--again`` runs it once more);
while the night still runs it exits 3 and the night's own chain runs it.

    python3 scripts/morning_run.py [--date YYYY-MM-DD] [--again]
"""
from __future__ import annotations

import argparse
import fcntl
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

HOOKS = Path(__file__).resolve().parent.parent
REPO = Path('/opt/neurogenserver')
OUT_DIR = Path('/var/lib/neurogen-test/nightly')
LOCK = '/run/lock/neurogen-nightly.lock'

CC = HOOKS / 'scripts' / 'command_center.py'
OPS_WATCH = REPO / 'scripts' / 'ops_watch.py'
MORNING_DIR = HOOKS / 'reports' / 'morning'


def morning_steps(date: str) -> list[list[str]]:
    """What the morning runs, in order: fix prompts from the night, tidy, the proof sweep, the land sweep (CC55), the
    report (it reads all)."""
    return [['night-fixes', '--date', date], ['tidy'], ['proof-sweep', '--date', date], ['land-sweep', '--date', date],
            ['morning', '--date', date, '--write']]


def push_command(line: str, since: str) -> list[str]:
    """One line to the owner through ops_watch's ``send()`` (e-mail + the admin bell), under the vault (the bell
    needs DATABASE_URL), with NeuroGen's venv (psycopg2)."""
    code = ('import json, sys; sys.path.insert(0, %r); import ops_watch as o; '
            'print("; ".join(o.send([json.loads(sys.argv[1])], [], check_cmd=%r)))'
            % (str(OPS_WATCH.parent), f'{CC} morning'))
    alert = json.dumps({'level': 'ok', 'key': 'morning', 'why': line, 'since': since})
    return [str(REPO / 'scripts' / 'vault_exec.sh'), str(REPO / 'venv' / 'bin' / 'python'), '-I', '-c', code, alert]


def lock_held(path: str = LOCK) -> bool:
    try:
        fh = open(path)
    except OSError:
        return False
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        fh.close()
    return False


def night_verdict(date: str, out_dir: Path = OUT_DIR) -> str:
    """The verdict of the night a morning on ``date`` reads (``prompt_morning.night_for``: D first, then D-1)."""
    before = (datetime.strptime(date, '%Y-%m-%d') - timedelta(days=1)).strftime('%Y-%m-%d')
    for d in (date, before):
        try:
            n = json.loads((out_dir / f'{d}.json').read_text())
        except (OSError, ValueError):
            continue
        return f"{d} {n.get('verdict') or n.get('status') or '?'}"
    return 'none recorded'


def morning(date: str, run: Callable = subprocess.run, again: bool = False, report_dir: Path = MORNING_DIR,
            out_dir: Path = OUT_DIR, lock: str = LOCK, log: Callable[[str], None] = print,
            now: Callable[[], datetime] = datetime.now) -> int:
    """Run the morning steps and push one line. 0 all ran, 1 a step or the push failed (named in the line and the
    log), 3 the night still runs (it chains this itself when it ends). Once a day unless ``again``."""
    if lock_held(lock):
        log(f'the night still runs ({lock} held); it runs the morning when it ends')
        return 3
    if (report_dir / f'{date}.md').exists() and not again:
        log(f'the morning of {date} is written already ({report_dir / f"{date}.md"}); --again runs it once more')
        return 0
    failed = []
    for args in morning_steps(date):
        try:
            r = run([sys.executable, str(CC), *args], capture_output=True, text=True, timeout=1800)
            rc, out = r.returncode, (r.stdout or '') + (r.stderr or '')
        except (OSError, subprocess.SubprocessError) as e:
            rc, out = -1, f'{type(e).__name__}: {e}'
        log(f'[{now().isoformat(timespec="seconds")}] {args[0]}: exit {rc}\n' + out.rstrip())
        if rc != 0:
            failed.append(args[0])
    try:
        r = run([sys.executable, str(CC), 'morning', '--summary', '--date', date], capture_output=True, text=True,
                timeout=300)
        head = (r.stdout or '').splitlines()[0] if (r.stdout or '').strip() else f'Morning {date}'
    except (OSError, subprocess.SubprocessError):
        head = f'Morning {date}'
    line = f'{head} · night {night_verdict(date, out_dir)}' + (f" · FAILED: {', '.join(failed)}" if failed else '')
    try:
        r = run(push_command(line, now().isoformat(timespec='seconds')), capture_output=True, text=True, timeout=120)
        pushed = r.returncode == 0
        log(f'push: exit {r.returncode} {(r.stdout or r.stderr or "").strip()[:300]}')
    except (OSError, subprocess.SubprocessError) as e:
        pushed = False
        log(f'push FAILED: {type(e).__name__}')
    log(line)
    return 0 if not failed and pushed else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--date', default=datetime.now().strftime('%Y-%m-%d'), help='the morning (default today)')
    ap.add_argument('--again', action='store_true', help="run it although today's report is written")
    a = ap.parse_args(argv)
    import host_role  # CC110: the script's own folder is on sys.path
    host_role.require_server('morning_run.py')
    return morning(a.date, again=a.again)


if __name__ == '__main__':
    sys.exit(main())
