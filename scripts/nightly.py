#!/usr/bin/env python3
"""The night: full test suites on main's tip, report-only — the safety net behind the day gate (CC27, owner 11-09).

By day a session lands with its affected tests (`/opt/neurogenserver/scripts/affected_tests.py`); at night this runs
EVERY test file on main, so what the day gate could not see (wide modules, depth past one import) shows up the next
morning. It never gates a deploy, merges nothing, and touches no prompt: it writes a JSON and a report, and CC29
turns each new failure into a fix prompt.

    python3 scripts/nightly.py test [--date D] [--only FILE ...] [--deadline HH:MM] [--keep] [--dry-run]
    # a scratch night (no baseline): add --ref BRANCH --since SHA --out-dir DIR --report-dir DIR

Triggers: the root crontab at 21:00 and the owner's `/night-time` (both through scripts/night_launch.sh).

1. One night at a time (`/run/lock/neurogen-nightly.lock`). Disk: `/var/tmp` needs MIN_FREE_GB, else earlier
   `nightly-*` trees and `sbx-nightly-*` copies go first.
2. Worktree `/var/lib/neurogen-worktrees/nightly-<date>` at main's tip (+ venv link).
3. Classify (`scripts/classify_tests.py`, its own step) into pure / guarded / full.
4. Full-app files in the sandbox (frozen `/var/tmp/sbx-nightly-<date>-<n>`, under the wave lock), then pure + guarded
   files in chunks under the boot guard inside `nightly_jail.sh`, `nice -n 10`, two chunks at once only while
   MemAvailable ≥ 3 GB (10-31: parallel suites OOM-killed Celery).
5. BROKEN files and "Connection refused" failures rerun once (sandbox Postgres dying, 11-06): the sandbox's right
   after the sandbox suite, before the pure suite takes the rest of the night (CC103), the pure ones after it.
6. A failure not seen last night is traced to the first-parent merge that brought it: the merges since last night
   whose change selects that file (affected_tests' rule), oldest first; the file reruns at a merge and at its first
   parent, at most MAX_TRACE_RUNS per file.
7. Deadline (default 07:00): nothing new starts after it; the night says "unfinished" with what it has.

Out: `/var/lib/neurogen-test/nightly/<date>.json` (written as it goes, `status: running|finished`) and
`/opt/claude-code-hooks-mastery/reports/nightly/<date>.md`.
"""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

HOOKS = Path(__file__).resolve().parent.parent
REPO = Path('/opt/neurogenserver')
WORKTREES = Path('/var/lib/neurogen-worktrees')
SBX_ROOT = Path('/var/tmp')
OUT_DIR = Path('/var/lib/neurogen-test/nightly')
REPORT_DIR = HOOKS / 'reports' / 'nightly'
LOCK = '/run/lock/neurogen-nightly.lock'
WAVE_LOCK = '/run/lock/neurogen-wave-sandbox.lock'
JAIL = HOOKS / 'scripts' / 'nightly_jail.sh'
# The jail has no network and the night's TMPDIR is empty, so tiktoken (AG2 token counts) cannot fetch its encodings:
# the jail points TIKTOKEN_CACHE_DIR here and the night fills it first, outside the jail (NF20261110e, #991).
TIKTOKEN_CACHE = Path('/var/lib/neurogen-test/tiktoken-cache')
TIKTOKEN_ENCODINGS = ('cl100k_base', 'o200k_base')
MEMINFO = '/proc/meminfo'
MIN_FREE_GB = 4
TWO_CHUNKS_MB = 3072
CHUNK = 25
MAX_TRACE_RUNS = 5
DEFAULT_DEADLINE = '07:00'
BAD = ('NEW-FAILURES', 'BROKEN')
PURE_ENV = {'NEUROGEN_SKIP_EVENTLET_MONKEYPATCH': '1', 'NEUROGEN_TEST_NO_SHARED_REDIS': '1',
            'PYTEST_PLUGINS': '_no_app_boot'}


# --- pure decisions (unit-tested) ---------------------------------------------------------------------------------

def full_path(path: str) -> str:
    """``path`` with /usr/local/sbin and /usr/local/bin in front and /usr/sbin and /sbin at the end, when missing.

    The 21:00 cron runs with PATH=/usr/bin:/bin, where cPanel's ``php`` is php-cgi: it prints a Content-type
    header before the output, so the PHP harness tests failed only at night. /usr/local/bin holds the CLI
    (NF20261110ac, 2026-11-11). /usr/sbin holds ``ip`` and ``runuser``: without it the sandbox died at
    ``ip link set lo up`` and no full-app file ran at night 11-10..11-12 (CC31). Appended, so no name that
    resolved before resolves anew."""
    parts = [p for p in (path or '').split(':') if p]
    front = [p for p in ('/usr/local/sbin', '/usr/local/bin') if p not in parts]
    back = [p for p in ('/usr/sbin', '/sbin') if p not in parts]
    return ':'.join(front + parts + back)


def deadline_for(start: datetime, hhmm: str = DEFAULT_DEADLINE) -> datetime:
    """The next ``hhmm`` after ``start`` (a night started at 21:00 ends by 07:00 the next morning)."""
    h, m = (int(x) for x in hhmm.split(':'))
    d = start.replace(hour=h, minute=m, second=0, microsecond=0)
    return d if d > start else d + timedelta(days=1)


def night_date(now: datetime) -> str:
    """The evening a night belongs to: one started at 00:30 is the night before's (the 21:00 cron then skips it)."""
    return (now - timedelta(hours=12)).strftime('%Y-%m-%d')


def mem_available_mb(text: str) -> int:
    m = re.search(r'^MemAvailable:\s+(\d+)\s+kB', text, re.MULTILINE)
    return int(m.group(1)) // 1024 if m else 0


def chunk_slots(mem_mb: int) -> int:
    """How many pure chunks may run at once now."""
    return 2 if mem_mb >= TWO_CHUNKS_MB else 1


def chunks(files: list[str], size: int = CHUNK) -> list[list[str]]:
    return [files[i:i + size] for i in range(0, len(files), size)]


def needs_rerun(res: dict) -> bool:
    """BROKEN, or a failure whose output says the sandbox's Postgres/Redis went away."""
    if res.get('verdict') == 'BROKEN':
        return True
    return res.get('verdict') == 'NEW-FAILURES' and 'Connection refused' in (res.get('output_tail') or '')


def merge_results(first: list[dict], rerun: list[dict]) -> list[dict]:
    """Each rerun replaces its file's first result (marked ``rerun: true``)."""
    again = {r['file']: {**r, 'rerun': True} for r in rerun}
    return [again.get(r['file'], r) for r in first]


def tally(results: list[dict]) -> dict[str, int]:
    t: dict[str, int] = {}
    for r in results:
        t[r['verdict']] = t.get(r['verdict'], 0) + 1
    return t


def summary_line(results: list[dict]) -> str:
    t = tally(results)
    bad = sum(t.get(k, 0) for k in BAD)
    return ('SUMMARY ' + ', '.join(f'{k}={v}' for k, v in sorted(t.items())) +
            f' | files={len(results)} | {"FAIL" if bad else "OK"}')


def failures(results: list[dict], kind_of: dict[str, str]) -> list[dict]:
    return [{'file': r['file'], 'kind': kind_of.get(r['file'], '?'), 'verdict': r['verdict'],
             'nodes': r.get('new_failures') or [], 'tail': (r.get('output_tail') or '')[-1500:]}
            for r in results if r['verdict'] in BAD]


def _suite_ran(last: dict | None, kind: str | None) -> bool:
    """Did the last night's suite for ``kind`` produce any results? A night with no ``suites`` record counts as yes
    (older nights); one whose sandbox ran 0 files does not (11-10..11-12 died at `ip link set lo up`)."""
    suites = (last or {}).get('suites')
    if not isinstance(suites, dict):
        return True
    suite = suites.get('sandbox' if kind == 'full' else 'pure')
    return not isinstance(suite, dict) or bool(suite.get('files'))


def mark_new(fails: list[dict], last: dict | None) -> list[dict]:
    """``new_tonight`` = not failing in the last finished night (no last night: every failure is new).
    ``first_results`` = new, and the last night's suite for this file's kind produced no results at all, so the
    file cannot be said to have passed then (NF20261113km)."""
    before = {f['file']: f for f in (last or {}).get('failures') or []}
    out = []
    for f in fails:
        old = before.get(f['file'])
        out.append({**f, 'new_tonight': old is None,
                    'first_results': old is None and last is not None and not _suite_ran(last, f.get('kind')),
                    'since': (old.get('since') or last.get('date')) if old else None})
    return out


def brought_by(pairs: list[tuple[str, bool | None, bool | None]]) -> str | None:
    """``pairs`` = (merge, fails at the merge, fails at its first parent), oldest merge first. The merge that brought
    the failure: the first that fails while its parent passes. None = not traced (not run, or never flipped)."""
    for merge, at_merge, at_parent in pairs:
        if at_merge and at_parent is False:
            return merge
    return None


def issue_of(subject: str) -> str | None:
    m = re.findall(r'#(\d+)', subject)
    return m[-1] if m else None


def prompt_of(subject: str) -> str | None:
    """`Merge security-l20: … (L20, #916)` -> `L20`: the prompt id the house merge subjects end with."""
    m = re.findall(r'\(([A-Za-z][\w.-]*), #\d+\)', subject)
    return m[-1] if m else None


def readers_views(night: dict) -> dict:
    """The keys CC29's morning report reads (`prompt_morning.night_lines`): ``new_failures`` (tonight's new ones,
    ``brought_by`` with its ``prompt``), ``known`` (files still failing) and ``rerun``. ``failures`` stays the record."""
    fails = night.get('failures') or []
    new = []
    for f in fails:
        if f.get('new_tonight'):
            by = f.get('brought_by')
            new.append({**f, 'brought_by': {**by, 'prompt': prompt_of(by.get('subject') or '')} if by else None})
    return {'new_failures': new, 'known': [f['file'] for f in fails if not f.get('new_tonight')],
            'rerun': list(night.get('reruns') or [])}


def verdict_of(night: dict) -> str:
    if night.get('unfinished'):
        return 'unfinished'
    return 'new-failures' if any(f.get('new_tonight') for f in night.get('failures') or []) else \
        'failures-known' if night.get('failures') else 'green'


def parse_results_path(stdout: str) -> str | None:
    m = re.findall(r'^results: (\S+)\.txt$', stdout, re.MULTILINE)
    return m[-1] + '.json' if m else None


def render_report(night: dict) -> str:
    """The morning read: verdict first, then each failure with its nodes and who brought it."""
    v = night.get('verdict') or verdict_of(night)
    lines = [f"# Night {night['date']}: {v}", '',
             f"main `{(night.get('main_sha') or '?')[:9]}` · started {night.get('started', '?')} · "
             f"finished {night.get('finished') or 'not finished'} · deadline {night.get('deadline', '?')}", '']
    for why in night.get('unfinished') or []:
        lines.append(f'- **unfinished:** {why}')
    for name in ('sandbox', 'pure'):
        s = (night.get('suites') or {}).get(name)
        if s:
            lines.append(f"- {name}: {s.get('summary', 'not run')} ({s.get('seconds', 0) // 60} min)")
    lines.append('')
    fails = night.get('failures') or []
    new = [f for f in fails if f.get('new_tonight')]
    old = [f for f in fails if not f.get('new_tonight')]
    if new:
        lines += ['## New failures (fix prompts)', '']
        for f in new:
            by = f.get('brought_by')
            who = (f"brought by `{by['merge'][:9]}` {by['subject']}" if by else
                   f"not traced ({f.get('trace_note') or 'no suspect merge'})")
            lines.append(f"- `{f['file']}` ({f['kind']}, {f['verdict']}): {who}")
            for n in f['nodes'][:10]:
                lines.append(f'    - `{n}`')
    if old:
        lines += ['', '## Still failing (seen before)', '']
        for f in old:
            lines.append(f"- `{f['file']}` ({f['kind']}) since {f.get('since') or '?'}")
    if night.get('reruns'):
        lines += ['', f"Reran once: {', '.join('`' + r + '`' for r in night['reruns'])}"]
    if not fails and not night.get('unfinished'):
        lines.append('Every file passed or failed only on `tests/known_failures.txt` entries.')
    return '\n'.join(lines) + '\n'


# --- the run ------------------------------------------------------------------------------------------------------

def say(msg: str) -> None:
    """A timestamped progress line, flushed at once: the night's log is read while it runs."""
    print(f'{datetime.now():%H:%M:%S} {msg}', flush=True)


class Night:
    def __init__(self, date: str, repo: Path = REPO, deadline: datetime | None = None, only: list[str] | None = None,
                 keep: bool = False, dry_run: bool = False, out_dir: Path = OUT_DIR, report_dir: Path = REPORT_DIR,
                 now: Callable[[], datetime] = datetime.now, log: Callable[[str], None] = say, ref: str = 'main',
                 since: str | None = None, janitor: Callable[[bool], dict] | None = None):
        self.date, self.repo, self.only, self.keep, self.dry = date, repo, only, keep, dry_run
        self.janitor = janitor  # CC80: test_scratch_janitor.run, called at the end of a real night
        self.ref, self.since = ref, since
        self.now, self.log = now, log
        start = now()
        self.deadline = deadline or deadline_for(start)
        self.out = out_dir / f'{date}.json'
        self.work = out_dir / date
        self.report = report_dir / f'{date}.md'
        self.trees: list[Path] = []
        self.tmp = Path(f'/tmp/ngn-{date}')  # short: a long TMPDIR breaks the Redis socket path
        self.night: dict[str, Any] = {'date': date, 'status': 'running', 'started': start.isoformat(timespec='seconds'),
                                      'deadline': self.deadline.isoformat(timespec='minutes'), 'suites': {},
                                      'failures': [], 'reruns': [], 'unfinished': [], 'pid': os.getpid()}

    # helpers that touch the box ----------------------------------------------------------------------------------
    def left(self) -> int:
        return int((self.deadline - self.now()).total_seconds())

    def git(self, *args, cwd: Path | None = None) -> str:
        return subprocess.run(['git', '-C', str(cwd or self.repo), *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    def save(self) -> None:
        self.out.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.out.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.night, indent=1))
        os.replace(tmp, self.out)

    def tree(self, name: str, sha: str, venv: bool = True) -> Path:
        path = WORKTREES / name if not name.startswith('sbx-') else SBX_ROOT / name
        n = 1
        while path.exists():
            n += 1
            path = path.with_name(f'{name}-{n}')
        self.git('worktree', 'add', '--detach', str(path), sha)
        if venv:
            (path / 'venv').symlink_to(self.repo / 'venv')
        self.trees.append(path)
        return path

    def drop_trees(self) -> None:
        for t in reversed(self.trees):
            if t.exists():
                subprocess.run(['git', '-C', str(self.repo), 'worktree', 'remove', '--force', str(t)],
                               capture_output=True, check=False)
        subprocess.run(['git', '-C', str(self.repo), 'worktree', 'prune'], capture_output=True, check=False)
        shutil.rmtree(self.tmp, ignore_errors=True)  # the tests' own temp files, tonight's only

    def disk_ok(self) -> bool:
        if shutil.disk_usage(SBX_ROOT).free / 1e9 >= MIN_FREE_GB:
            return True
        for old in list(WORKTREES.glob('nightly-*')) + list(SBX_ROOT.glob('sbx-nightly-*')):
            if self.date not in old.name:
                self.log(f'disk: removing an earlier night\'s tree {old}')
                subprocess.run(['git', '-C', str(self.repo), 'worktree', 'remove', '--force', str(old)],
                               capture_output=True, check=False)
        subprocess.run(['git', '-C', str(self.repo), 'worktree', 'prune'], capture_output=True, check=False)
        return shutil.disk_usage(SBX_ROOT).free / 1e9 >= MIN_FREE_GB

    def classify(self, root: Path) -> dict[str, list[str]]:
        cls_dir = self.work / f'classes-{root.name}'
        subprocess.run([str(root / 'venv' / 'bin' / 'python'), str(root / 'scripts' / 'classify_tests.py'),
                        '--root', str(root), '--out-dir', str(cls_dir)], check=True, capture_output=True, text=True)
        lists = {k: [ln for ln in (cls_dir / f'{k}.txt').read_text().splitlines() if ln]
                 for k in ('pure', 'guarded', 'full')}
        if self.only:
            keep = set(self.only)
            lists = {k: [f for f in v if f in keep] for k, v in lists.items()}
        return lists

    def run_sandbox(self, root_sha: str, files: list[str], tag: str) -> list[dict]:
        if not files:
            return []
        if self.left() < 600:
            self.night['unfinished'].append(f'sandbox ({tag}): deadline reached before it started')
            return []
        return self.sandbox_exec(root_sha, files, tag)

    def sandbox_exec(self, root_sha: str, files: list[str], tag: str) -> list[dict]:
        sbx = self.tree(f'sbx-nightly-{self.date}-{tag}', root_sha, venv=False)
        cmd = ['flock', '-w', str(max(60, self.left() - 1800)), WAVE_LOCK,
               str(self.repo / 'scripts' / 'run_sandboxed_tests.sh'), f'--root={sbx}', *files]
        rc = None
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max(60, self.left()), check=False)
            stdout, stderr, rc = proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as e:  # on POSIX its output is bytes even with text=True
            stdout, stderr = (x.decode('utf-8', 'replace') if isinstance(x, bytes) else x for x in (e.stdout, e.stderr))
            self.night['unfinished'].append(f'sandbox ({tag}): stopped at the deadline')
        # CC31: stderr too, so a failure names itself (an `ip: command not found` was lost for three nights)
        (self.work / f'sandbox-{tag}.log').write_text((stdout or '') + '\n--- stderr ---\n' + (stderr or ''))
        path = parse_results_path(stdout or '')
        if not path or not Path(path).is_file():
            code = f', exit {rc}' if rc else ''
            self.night['unfinished'].append(f'sandbox ({tag}): no results{code} (see {self.work}/sandbox-{tag}.log)')
            return []
        return json.loads(Path(path).read_text()).get('results') or []

    def run_pure_chunk(self, root: Path, files: list[str], idx: str) -> list[dict]:
        lst = self.work / f'chunk-{idx}.list'
        out = self.work / f'chunk-{idx}.json'
        lst.write_text(''.join(f + '\n' for f in files))
        self.tmp.mkdir(exist_ok=True)
        env = {**os.environ, **PURE_ENV, 'PYTHONPATH': str(root / 'tests'), 'TMPDIR': str(self.tmp)}
        cmd = ['nice', '-n', '10', str(JAIL), '--', str(root / 'venv' / 'bin' / 'python'),
               str(root / 'scripts' / 'run_tests.py'), '--root', str(root), '--list', str(lst), '--out', str(out)]
        try:
            subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=max(60, self.left()), check=False)
        except subprocess.TimeoutExpired:
            pass
        if not out.is_file():  # killed at the deadline, or crashed before --out: these files count as not run
            return []
        return json.loads(out.read_text()).get('results') or []

    def run_pure(self, root: Path, files: list[str], tag: str) -> list[dict]:
        """CCLOAD: the night takes every test and build slot (slots.py) before its chunks, so no session's tests run
        beside it; the sandbox slot stays the wave lock its sandbox runs take. Its chunks inherit the hold."""
        if not files:
            return []
        import slots
        try:
            with slots.acquire_all(wait=max(0, self.left() - 900), classes=('test', 'build')):
                return self._run_pure(root, files, tag)
        except slots.SlotTimeout as e:
            self.night['unfinished'].append(f'pure ({tag}): no slots before the deadline ({e})')
            return []

    def _run_pure(self, root: Path, files: list[str], tag: str) -> list[dict]:
        """Chunks, one or two at a time by MemAvailable, until done or the deadline."""
        queue = chunks(files, CHUNK)
        results: list[dict] = []
        running: dict[Any, int] = {}
        n = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            while queue or running:
                mem = mem_available_mb(Path(MEMINFO).read_text())
                while queue and len(running) < chunk_slots(mem) and self.left() > 300:
                    n += 1
                    fut = pool.submit(self.run_pure_chunk, root, queue.pop(0), f'{tag}-{n}')
                    running[fut] = n
                    mem = 0  # recheck before a second one
                if not running:
                    break
                done, _ = wait(list(running), return_when=FIRST_COMPLETED)
                for fut in done:
                    running.pop(fut)
                    results += fut.result()
        if queue:
            left = sum(len(c) for c in queue)
            self.night['unfinished'].append(f'pure ({tag}): {left} files not run by the deadline')
        elif files and not results and self.left() <= 300:
            self.night['unfinished'].append(f'pure ({tag}): deadline reached before it started')
        return results

    def run_files(self, sha: str, root: Path | None, by_kind: dict[str, list[str]], tag: str) -> list[dict]:
        """Run files of each class on commit ``sha`` (tree ``root`` when given, else a fresh one)."""
        out = []
        if by_kind.get('full'):
            out += self.run_sandbox(sha, by_kind['full'], tag)
        pure = (by_kind.get('pure') or []) + (by_kind.get('guarded') or [])
        if pure:
            r = root or self.tree(f'nightly-{self.date}-{tag}', sha)
            out += self.run_pure(r, pure, tag)
        return out

    # the trace ---------------------------------------------------------------------------------------------------
    def suspects(self, since: str | None, sha: str) -> list[dict]:
        rng = f'{since}..{sha}' if since else '--since=36 hours ago'
        args = ['log', '--first-parent', '--merges', '--reverse', '--format=%H%x09%s']
        args += [rng, sha] if not since else [rng]
        rows = []
        for line in self.git(*args).splitlines():
            h, _, subj = line.partition('\t')
            if h:
                rows.append({'merge': h, 'subject': subj, 'issue': issue_of(subj)})
        return rows

    def trace(self, fails: list[dict], since: str | None, sha: str, root: Path) -> None:
        new = [f for f in fails if f['new_tonight']]
        if not new:
            return
        sus = self.suspects(since, sha)
        touch = self.selects(root, sus)
        for f in new:
            if f.get('first_results'):  # nothing ran the night before: no merge can be blamed or cleared
                f['brought_by'], f['trace_note'] = None, 'first night with results for this file'
                continue
            cands = [s for s in sus if f['file'] in touch.get(s['merge'], set())]
            if not cands:
                f['brought_by'], f['trace_note'] = None, f'no merge since {since[:9] if since else "36 h"} selects it'
                continue
            pairs, runs = [], 0
            for s in cands:
                if runs + 2 > MAX_TRACE_RUNS or self.left() < 900:
                    f['trace_note'] = 'trace budget or deadline reached'
                    break
                kind = {f['kind'] if f['kind'] != 'guarded' else 'pure': [f['file']]}
                at_m = self.fails_at(s['merge'], f['file'], kind, f"t{runs}")
                at_p = self.fails_at(f"{s['merge']}^1", f['file'], kind, f"t{runs + 1}")
                runs += 2
                pairs.append((s['merge'], at_m, at_p))
                if at_m and at_p is False:
                    break
            hit = brought_by(pairs)
            f['trace'] = [{'merge': m[:9], 'fails_at_merge': a, 'fails_at_parent': b} for m, a, b in pairs]
            f['brought_by'] = next(({'merge': s['merge'], 'subject': s['subject'], 'issue': s['issue']}
                                    for s in cands if s['merge'] == hit), None)
            if not hit and not f.get('trace_note'):
                f['trace_note'] = 'no suspect merge flipped it'
            self.log(f"trace {f['file']}: {hit[:9] if hit else f.get('trace_note')}")
            self.save()

    def selects(self, root: Path, sus: list[dict]) -> dict[str, set[str]]:
        """merge -> the test files its change selects (affected_tests' own rule, on tonight's tree)."""
        at = _load_from(root / 'scripts' / 'affected_tests.py', 'affected_tests')
        graph = at.Graph(root)
        touch = {}
        for s in sus:
            changed = self.git('diff', '--name-only', f"{s['merge']}^1", s['merge']).split()
            touch[s['merge']] = set(at.select(root, changed, graph=graph)['selected'])
        return touch

    def warm_tiktoken(self, root: Path) -> bool:
        """Fill TIKTOKEN_CACHE outside the jail (network on); cached files make it a no-op. Best effort: a failure
        is logged and AG2's token-count tests then fail inside the jail, as on 2026-11-10."""
        TIKTOKEN_CACHE.mkdir(parents=True, exist_ok=True)
        code = f'import tiktoken; [tiktoken.get_encoding(n) for n in {TIKTOKEN_ENCODINGS!r}]'
        try:
            res = subprocess.run([str(root / 'venv' / 'bin' / 'python'), '-c', code], capture_output=True, text=True,
                                 env={**os.environ, 'TIKTOKEN_CACHE_DIR': str(TIKTOKEN_CACHE)}, timeout=120,
                                 check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.log(f'tiktoken cache warm-up failed: {type(e).__name__}')
            return False
        if res.returncode != 0:
            self.log(f'tiktoken cache warm-up failed: {res.stderr.strip()[-300:]}')
        return res.returncode == 0

    def jail_ok(self) -> tuple[bool, str]:
        sel = subprocess.run([str(JAIL), '--selfcheck'], capture_output=True, text=True, check=False)
        return sel.returncode == 0, sel.stdout[-500:]

    def exists_at(self, sha: str, file: str) -> bool:
        return subprocess.run(['git', '-C', str(self.repo), 'cat-file', '-e', f'{sha}:{file}'],
                              capture_output=True, check=False).returncode == 0

    def fails_at(self, rev: str, file: str, by_kind: dict[str, list[str]], tag: str) -> bool | None:
        sha = self.git('rev-parse', rev)
        if not self.exists_at(sha, file):
            return False  # a test the merge added cannot fail before it
        res = self.run_files(sha, None, by_kind, tag)
        return None if not res else res[0]['verdict'] in BAD

    # the whole night ---------------------------------------------------------------------------------------------
    def last_night(self) -> dict | None:
        olds = sorted(p for p in self.out.parent.glob('*.json') if p.name < self.out.name)
        for p in reversed(olds):
            try:
                n = json.loads(p.read_text())
            except ValueError:
                continue
            if n.get('status') == 'finished':
                return n
        return None

    def run(self) -> dict:
        self.work.mkdir(parents=True, exist_ok=True)
        sha = self.git('rev-parse', self.ref)
        self.night['main_sha'] = sha
        if self.ref != 'main':
            self.night['ref'] = self.ref
        self.save()
        try:
            if not self.disk_ok():
                self.night['unfinished'].append(f'/var/tmp has under {MIN_FREE_GB} GB free after clean-up')
                return self.finish()
            root = self.tree(f'nightly-{self.date}', sha)
            lists = self.classify(root)
            kind_of = {f: k for k, v in lists.items() for f in v}
            self.night['counts'] = {k: len(v) for k, v in lists.items()}
            self.log(f"night {self.date}: main {sha[:9]}, pure {len(lists['pure'])}, guarded {len(lists['guarded'])}, "
                     f"full {len(lists['full'])}, deadline {self.deadline:%H:%M}")
            if self.dry:
                self.night['dry_run'] = True
                return self.finish()
            self.warm_tiktoken(root)
            ok, out = self.jail_ok()
            if not ok:
                self.night['unfinished'].append('jail self-check failed: pure suite not run\n' + out)
                lists['pure'], lists['guarded'] = [], []
            t0 = time.time()
            sb = self.run_sandbox(sha, lists['full'], '1')
            self.night['suites']['sandbox'] = {'summary': summary_line(sb), 'files': len(sb),
                                               'seconds': int(time.time() - t0)}
            self.save()
            self.log(f"sandbox: {self.night['suites']['sandbox']['summary']}")
            # CC103: rerun the sandbox's BROKEN files now; the pure suite runs to the deadline (12-02: no time left)
            again = [r['file'] for r in sb if needs_rerun(r)]
            if again and self.left() > 900:
                self.night['reruns'] += again
                sb = merge_results(sb, self.run_sandbox(sha, again, 'r'))
                self.save()
            t0 = time.time()
            pu = self.run_pure(root, lists['pure'] + lists['guarded'], 'p')
            self.night['suites']['pure'] = {'summary': summary_line(pu), 'files': len(pu),
                                            'seconds': int(time.time() - t0)}
            self.save()
            self.log(f"pure: {self.night['suites']['pure']['summary']}")
            again = [r['file'] for r in pu if needs_rerun(r)]
            if again and self.left() > 900:
                self.night['reruns'] += again
                pu = merge_results(pu, self.run_pure(root, again, 'r'))
            results = sb + pu
            (self.work / 'results.json').write_text(json.dumps({'results': results, 'tally': tally(results)}, indent=1))
            last = self.last_night()
            fails = mark_new(failures(results, kind_of), last)
            self.night['failures'] = fails
            self.night['last_night'] = (last or {}).get('date')
            self.save()
            self.trace(fails, self.since or (last or {}).get('main_sha'), sha, root)
            return self.finish()
        except Exception as e:  # a crash still leaves a finished, honest night
            self.night['unfinished'].append(f'nightly.py crashed: {type(e).__name__}: {e}')
            return self.finish()

    def clean_scratch(self) -> dict:
        """CC80: finished test scratch under /var/tmp goes at the end of each night; a failure never fails the night."""
        try:
            return _scratch_summary(self.janitor(True))
        except (Exception, SystemExit) as e:  # noqa: BLE001 - logged and recorded, the report still gets written
            self.log(f'test scratch: the janitor failed: {e}')
            return {'error': str(e)[:300]}

    def finish(self) -> dict:
        if not self.keep:
            self.drop_trees()
        if self.janitor and not (self.dry or self.night.get('dry_run')):
            self.night['test_scratch'] = self.clean_scratch()
        # a dry run is never a night: not the baseline, and the launcher does not call tonight done
        self.night['status'] = 'dry-run' if self.night.get('dry_run') else 'finished'
        self.night['finished'] = self.now().isoformat(timespec='seconds')
        self.night['verdict'] = 'dry-run' if self.night.get('dry_run') else verdict_of(self.night)
        self.night.update(readers_views(self.night))
        self.save()
        self.report.parent.mkdir(parents=True, exist_ok=True)
        self.report.write_text(render_report(self.night))
        self.log(f"night {self.date}: {self.night['verdict']} → {self.report}")
        return self.night


def _scratch_summary(res: dict) -> dict:
    rows = res.get('rows') or []
    return {'freed': res.get('freed', 0), 'removed': sum(r['action'] == 'remove' for r in rows),
            'kept': sum(r['action'] == 'keep' for r in rows)}


def _janitor(apply: bool) -> dict:
    """CC80: finished test scratch (test_scratch_janitor.py); another session's sandbox holding the wave lock keeps
    every sandbox copy."""
    import test_scratch_janitor as tsj
    return tsj.run(apply, say=say)


def _load_from(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def take_lock(path: str = LOCK):
    fh = open(path, 'a')
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    t = sub.add_parser('test', help='run the full suites on main (report-only)')
    t.add_argument('--date', default=night_date(datetime.now()))
    t.add_argument('--only', nargs='+', metavar='FILE', help='only these test files (a scratch night)')
    t.add_argument('--deadline', default=DEFAULT_DEADLINE, metavar='HH:MM')
    t.add_argument('--keep', action='store_true', help='keep the worktrees')
    t.add_argument('--dry-run', action='store_true', help='classify and print the plan; run no test')
    t.add_argument('--repo', default=str(REPO))
    t.add_argument('--out-dir', default=str(OUT_DIR), help='a scratch night writes elsewhere, so it is no baseline')
    t.add_argument('--report-dir', default=str(REPORT_DIR))
    t.add_argument('--ref', default='main', help='the commit to test (a scratch night only; real nights test main)')
    t.add_argument('--since', help='trace merges after this commit (default: the last finished night\'s main)')
    a = ap.parse_args(argv)
    import host_role  # CC110: the script's own folder is on sys.path
    host_role.require_server('nightly.py')
    os.environ['PATH'] = full_path(os.environ.get('PATH', ''))  # cron's PATH finds the CGI php (NF20261110ac)
    if os.geteuid() != 0:
        print('nightly.py: run as root (the jail and the sandbox need namespaces)', file=sys.stderr)
        return 2
    lock = take_lock()
    if lock is None:
        print(f'nightly.py: a night is already running ({LOCK} is held)', file=sys.stderr)
        return 3
    try:
        night = Night(a.date, Path(a.repo), deadline_for(datetime.now(), a.deadline), a.only, a.keep, a.dry_run,
                      Path(a.out_dir), Path(a.report_dir), ref=a.ref, since=a.since, janitor=_janitor).run()
    finally:
        lock.close()
    return 0 if night['verdict'] in ('green', 'failures-known') else 1


if __name__ == '__main__':
    sys.exit(main())
