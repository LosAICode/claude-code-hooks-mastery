"""CC29 (2026-11-09): the morning: one generated proof-sweep prompt a day, the fix-task and sweep lanes of ``top``,
the SessionStart summary and the morning report (``reports/morning/<date>.md``).

Pure builders over a ``command_center.View``; ``command_center.py proof-sweep`` / ``morning`` / ``night-fixes`` write
and commit. The night's results (CC27, ``/var/lib/neurogen-test/nightly/<evening>.json``) are read when they exist.
CC29b (#985): each NEW failure of a finished night becomes one fix prompt (``fix_for:``, ranked first by ``top``), and
the report's Deploys section reads CC28's window records and the deploy-run records of the last 24 h.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import prompt_center as pc

SWEEP_KIND = "proof-sweep"
NIGHTLY_DIR = "/var/lib/neurogen-test/nightly"
REPORTS_DIR = Path(__file__).resolve().parent.parent / "reports" / "morning"
SUMMARY_MAX_LINES = 8
NO_CLAIM = ("on-main", "deployed")  # CC46: never offered as a `run` (prompt_plan.WAITS_DEPLOY)
OWNER_QUOTE = ("ensure we don't skip any checks and balances and we don't rush through proofs, if I have to verify "
               "anything I will, or I have to make changes anywhere or updates I will")


def day_of(now: float) -> str:
    return datetime.fromtimestamp(now).strftime("%Y-%m-%d")


def sweep_id(date: str) -> str:
    return "PS" + date.replace("-", "")


def is_sweep(p: pc.Prompt) -> bool:
    return str(p.meta.get("kind") or "") == SWEEP_KIND


def sweep_date(p: pc.Prompt) -> str:
    return str(p.meta.get("sweep_date") or "")


def lane(p: pc.Prompt, status: str, today: str) -> tuple[int, str]:
    """The ``top`` lane in front of every other rule (CC29 Do 5): a fix task, then today's proof sweep, then the rest."""
    fix = str(p.meta.get("fix_for") or "").strip()
    if fix and status not in ("deployed",):
        return 0, f"fix: {fix}"
    if is_sweep(p) and sweep_date(p) == today and status == "pending":
        return 1, "today's proof sweep"
    return 2, ""


# --- the proof sweep (Do 4) --------------------------------------------------------------------------------


def _deployed_at(p: pc.Prompt) -> float | None:
    stages = p.meta.get("stages") if isinstance(p.meta.get("stages"), dict) else {}
    for v in (p.meta.get("deployed"), stages.get("deployed"), p.meta.get("proof_owed")):
        t = pc._parse_iso(v)
        if t is not None:
            return t
    return None


# CC37 Do 4: proofs were tracked from CC26's merge (hooks 9f25441): a prompt deployed before then with no `proof:`
# line and no `proof_owed` has no proof to find; the owner closes those in one batch (`proofs --legacy`)
TRACKED_SINCE = "2026-11-09T20:27:01-05:00"


def is_legacy(p: pc.Prompt) -> bool:
    """Deployed before proofs were tracked: deployed, no ``proof:``, no ``proof_owed``, and its deploy time unknown
    or before ``TRACKED_SINCE``."""
    if p.status != "deployed" or str(p.meta.get("proof") or "").strip() or p.meta.get("proof_owed"):
        return False
    at = _deployed_at(p)
    return at is None or at < (pc._parse_iso(TRACKED_SINCE) or 0)


# --- CC129: a sweep is a batch of at most 15 refs with a cursor (both kinds: proof and land) ----------------------

BATCH_MAX = 15  # what one session finishes under its context limit (CC129 assumption)
RESWEEP_DAYS = 7  # a ref whose outcome a sweep of the last 7 days wrote is not listed again (CC128's audit window)
_BODY_REF = re.compile(r"^- \*\*([\w.-]+/[\w.-]+)\*\*", re.MULTILINE)  # a legacy sweep's `- **module/ID**` lines


def _refs(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value] if value not in (None, "") else []
    return [s for s in (str(v).strip() for v in values) if s]


def batch_of(p: pc.Prompt) -> list[str]:
    """The refs a sweep owns: its ``batch:``, or a legacy sweep's (no ``batch:`` key) ``- **ref**`` body lines."""
    if "batch" in p.meta:
        return _refs(p.meta.get("batch"))
    import prompt_plan as pp

    return list(dict.fromkeys(_BODY_REF.findall(pp.body_of(p))))


def cursor_of(p: pc.Prompt) -> list[str]:
    """The refs whose outcome the sweep wrote (``set … --cursor <ref>``)."""
    return _refs(p.meta.get("cursor"))


def carried_out_of(p: pc.Prompt) -> list[str]:
    """The refs an older sweep handed to a newer one (``carried_out:``); they are not carried from it again."""
    return _refs(p.meta.get("carried_out"))


def unreached(p: pc.Prompt) -> list[str]:
    """``batch`` minus ``cursor`` minus ``carried_out``."""
    done = set(cursor_of(p)) | set(carried_out_of(p))
    return [r for r in batch_of(p) if r not in done]


def recently_swept(sweeps: list[pc.Prompt], date: str, days: int = RESWEEP_DAYS) -> set[str]:
    """Refs in the cursor of a sweep (of the kind given) dated within ``days`` before ``date``: their outcome stands."""
    try:
        since = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=days)).strftime("%Y-%m-%d")
    except ValueError:
        return set()
    return {r for p in sweeps if since <= str(p.meta.get("sweep_date") or "") <= date for r in cursor_of(p)}


def plan_batch(eligible: list[str], carry_from: list[pc.Prompt], skip: set[str], cap: int = BATCH_MAX,
               first: list[str] | tuple[str, ...] = ()) -> tuple[list[str], dict[str, list[str]]]:
    """(batch, {sweep rel: its unreached refs that are in the batch}): ``first`` (a same-day rerun's carried refs),
    then the unreached, still-eligible refs of ``carry_from`` (oldest sweep first), then the other eligible refs in
    their order, up to ``cap``; ``skip`` never goes in (but for ``first``: already written as carried)."""
    ok = set(eligible)
    batch: list[str] = [r for r in dict.fromkeys(first) if r in ok][:cap]
    ordered = sorted(carry_from, key=lambda s: (str(s.meta.get("sweep_date") or ""), s.rel))
    for r in [*(r for p in ordered for r in unreached(p)), *eligible]:
        if len(batch) >= cap:
            break
        if r in ok and r not in skip and r not in batch:
            batch.append(r)
    inside = set(batch)
    return batch, {p.rel: [r for r in unreached(p) if r in inside] for p in ordered}


def still_to_carry(p: pc.Prompt, batch: list[str], eligible: list[str], resolved: set[str]) -> list[str]:
    """An older sweep's unreached refs that are neither in ``batch`` nor resolved (no longer eligible: closed, or a
    written outcome within ``RESWEEP_DAYS``): while any is left, the sweep stays pending."""
    ok, inside = set(eligible), set(batch)
    return [r for r in unreached(p) if r not in inside and r in ok and r not in resolved]


def sweep_rows(view: Any) -> list[dict[str, Any]]:
    """Every deployed prompt, each once, oldest deploy first; ``owed`` when CC26 recorded ``proof_owed``."""
    import prompt_plan as pp

    rows = []
    for p in view.prompts:
        if p.status != "deployed" or is_sweep(p) or not p.has_frontmatter:
            continue
        pr = pp.proof_row(p)
        at = _deployed_at(p)
        rows.append({"ref": f"{p.module}/{p.id or p.name}", "rel": p.rel, "at": at,
                     "deployed": str(p.meta.get("deployed") or (datetime.fromtimestamp(at).isoformat() if at else "?")),
                     "days": max(0, int((view.now - at) // 86400)) if at else None,
                     "owed": bool(p.meta.get("proof_owed")), "proof": pr["proof"] if pr["source"] == "proof" else "",
                     "asks": _owner_ask(p), "legacy": is_legacy(p), "rank": pr.get("rank", ""),
                     "carry": bool(pr.get("carry")), "class": pr.get("class", "")})
    return sorted(rows, key=lambda r: (r["at"] is None, r["at"] or 0, r["rel"]))


def _owner_ask(p: pc.Prompt) -> str:
    ask = str(p.meta.get("needs_owner") or "").strip()
    return "" if ask.lower() in ("", "no", "none", "false") else ask


def sweep_rel(view: Any, date: str) -> str:
    spec = view.spec
    root = Path(str(spec["root"]))
    folder = pc.module_folder(spec, "ops")
    base = folder.relative_to(Path(str(spec["repo"]))) if folder else root / "Ops"
    if spec.get("status_folders"):
        base = base / pc.PENDING_FOLDER
    # the id, not the date, ends the name: scan() takes a trailing `-10-29` for a dated twin of the same prompt
    return str(base / f"Ops-{sweep_id(date)}-Proof-Sweep.md")


def _row_line(r: dict[str, Any]) -> str:
    age = f" ({r['days']} d)" if r["days"] is not None else ""
    head = f"- **{r['ref']}**: `{r['rel']}`; deployed `{r['deployed']}`{age}"
    head += "; its session was gone at deploy (proof owed)." if r["owed"] else "."
    if r.get("rank"):  # CC46: proved (ready to close; `--carry` when an owner item is left), free, …, owner
        head += f" Rank: **{r['rank']}**" + (" (carry candidate: `set … done --carry`)." if r.get("carry") else ".")
    if r["asks"]:
        head += f" **Waits on the owner:** {r['asks']}"
    if r["proof"]:
        return head + f" Proof on record: {r['proof']}"
    return head + " **No proof written down.** Write one from its `## Done when`."


def eligible_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """CC129: what a proof sweep attempts: the ``free-hand`` proofs (free-cmd ones run by themselves, CC128; owner,
    paid and event ones are never attempted by a sweep)."""
    return [r for r in rows if r.get("class") == "free-hand"]


def not_in_batch_line(rows: list[dict[str, Any]]) -> str:
    """``Not in this batch: 31 owner, 12 paid, …: see `command_center.py proofs``` (the classes a sweep never runs)."""
    import prompt_plan as pp

    n = {c: sum(1 for r in rows if r.get("class") == c) for c in pp.PROOF_CLASSES if c != "free-hand"}
    parts = ", ".join(f"{k} {c}" for c, k in sorted(n.items(), key=lambda x: -x[1]) if k) or "none"
    return f"Not in this batch: {parts}: see `command_center.py proofs`."


def build_sweep(view: Any, date: str, issue: str | None = None, batch: list[str] | None = None,
                carried: int = 0) -> str:
    """The prompt text: PS1's rules (owner's conditions verbatim, 0 credits), one row per ref of the batch (CC129:
    at most ``BATCH_MAX`` free-hand proofs; ``batch`` None = the oldest ones)."""
    rows = sweep_rows(view)
    if batch is None:
        batch = [r["ref"] for r in eligible_rows(rows)][:BATCH_MAX]
    by_ref = {r["ref"]: r for r in rows}
    listed = [by_ref[ref] for ref in batch if ref in by_ref]
    sid = sweep_id(date)
    rel = sweep_rel(view, date)
    meta = {"module": "ops", "id": sid, "kind": SWEEP_KIND, "sweep_date": date, "status": "pending",
            "needs_owner": "no",
            "cost": "session tokens only; 0 AI credits (a proof that would cost credits or send real mail, texts or "
                    "calls is not run, it goes to the owner)",
            "depends_on": [], "issue": issue or "",
            "proof": "every prompt in the batch has its outcome written (cursor = batch): done, a fix prompt named, "
                     "an owner question named, or marked for a paid proof",
            "batch": list(batch), "cursor": [], "carried": str(carried)}
    meta = {k: v for k, v in meta.items() if v != ""}
    owed = sum(1 for r in listed if r["owed"])
    bare = sum(1 for r in listed if not r["proof"])
    free = len(eligible_rows(rows))
    body = f"""# Ops {sid}: the morning proof sweep for {date} (generated)

Paste: `run {rel}`

Generated by `command_center.py proof-sweep` (CC29, batches CC129) on {date}. A batch of at most {BATCH_MAX}
`deployed` prompts whose proof is free and done by hand (class `free-hand`), oldest first; refs an unfinished sweep
did not reach come first. {len(listed)} prompts ({carried} carried), {owed} whose session was gone at deploy, {bare}
with no proof written down; {free} free-hand proofs are owed in all, {len(rows)} deployed.

{not_in_batch_line(rows)}

`deployed` means the code is live in every unit it needs. It does not mean finished: the live proof is still owed,
and only `done` (proven) counts as completed (CC14). Work through them **one at a time**, so each one ends with
its outcome written before the next starts.

**Model:** Opus (Fable sessions plan and verify only). No code changes and no restarts in this prompt. A proof that
fails becomes a new fix prompt, not a fix made here.

## Owner's conditions (2026-11-06, in the owner's words: "{OWNER_QUOTE}")
- **No check is skipped and no proof is rushed.** Each prompt is proven against its own `## Done when`, every
  bullet, after the deploy that shipped it (compare with its `deployed:` time). Copying a proof without running it
  doesn't count, and neither does "same as before", "the tests passed" or "it looks fine".
- **Anything the owner must verify, change or update** goes to the owner and the prompt waits. That covers a paid
  check, a real email, text or call, a provider dashboard, a domain, an app review or a key: run
  `set <module>/<ID> deployed --needs-owner "<the exact question, with its price>"`. Never work around it.
- **A proof that fails:** the prompt stays `deployed`. Write the failure in its `--notes`, write a fix prompt from the
  template in `Documentation/Prompts/README.md` with its own issue, and go on to the next one.

## The prompts
""" + ("\n".join(_row_line(r) for r in listed) if listed else "- none: no free-hand proof is owed this morning.") + f"""

## Do
For each prompt above, in order, one at a time (`cursor:` in this prompt's frontmatter lists the ones whose outcome
is written; start at the first one not in it):
1. Read the prompt's frontmatter, `## Done when` and its `commits:` (`git show --stat <sha>`). Check that it is
   really live: every commit is in main, and the units it needs started after its landing (`command_center.py
   deploy-check`). A web change needs the web units to be newer than the commit. If it isn't live, say so in
   `--notes` and leave it at `deployed`.
2. **Proof on record:** check it ran after the `deployed:` time, that it covers every `## Done when` bullet, and that
   it is still true today. Re-run it if it is cheap and free. A recorded PASS that misses a bullet is not enough:
   prove the missing bullet.
3. **No proof written down:** write the smallest free check that covers every `## Done when` bullet. Use a browser
   walk or an HTTPS call as probe users 318, 321 or 322, read-only SQL, or an in-process call on
   `channel_listeners_server.build_app()`. Before you run it, read every route it calls and confirm it costs
   0 credits (memory: add-page billed auto SEO).
4. Run it and keep the evidence: status codes, row ids, screenshots. Clean up what it created (test data as
   `*@neurogen.invalid`; say so if something can't be cleaned up).
5. Write exactly ONE of these four outcomes with `set` before the next prompt starts:
   - **done**: `set <module>/<ID> done --proof "<what ran, when, result, cost>" --notes "<evidence>" --close`. Use
     `--dry-run` first to see what it would remove (worktrees, branches), and stop if it lists uncommitted edits.
   - **fix prompt named**: the proof fails. Write a fix prompt from the template in `Documentation/Prompts/README.md`
     with its own issue, then `set <module>/<ID> deployed --notes "{sid}: fails <what>; fix prompt <module/ID> #<issue>"`.
   - **owner step named**: `set <module>/<ID> deployed --needs-owner "<the exact question, with its price>"`.
   - **needs a paid proof**: `set <module>/<ID> deployed --proof-class paid --notes "<what it would cost, and why>"`.
6. Then move the cursor: `set ops/{sid} running --cursor <ref>` (the ref as listed above, e.g. `agents/A3`). It
   refuses a ref that is not in this batch; `progress:` becomes n/{len(batch)}.
7. If the session's context passes ~250k before the batch is done, stop at a ref boundary (the last outcome and its
   cursor written) and `set ops/{sid} pending`: the cursor is the handoff, and the next session or tomorrow's batch
   starts at the first ref not in it; never `blocked` for a context limit.

## Done when
- The cursor lists every ref of the batch (each with one of the four outcomes written); then `set ops/{sid} done
  --no-deploy "ops sweep" --proof "cursor = batch ({len(batch)} refs)" --close`.
- The handoff (memory, `reports/STATUS.md`, an issue comment) lists each prompt's outcome.

## Rules that bite here
- CLAUDE.md §1: never `create_app()`, never run full-app tests bare, never print a secret's value, never start a
  NeuroGen AI build (canary budget), and never delete user files.
- No paid AI call, real email, text, call or Stripe charge without the owner's OK. Tests and probes can write to prod
  Redis, so prefer read-only checks.
- Unit start times prove a deploy; `pgrep` or `is-active` at the end of a chained command proves nothing.
- Commit only your own paths (`git diff HEAD -- <file>` first, `git commit -- <files>`), never `--amend`.
"""
    return pc.dump_frontmatter(meta) + body


def open_sweeps(view: Any) -> list[pc.Prompt]:
    return [p for p in view.prompts if is_sweep(p) and p.status not in pc.CLOSED]


# --- the night (CC27's results) ---------------------------------------------------------------------------


def load_nightly(date: str) -> dict[str, Any] | None:
    path = Path(os.environ.get("NIGHTLY_RESULTS_DIR") or NIGHTLY_DIR) / f"{date}.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def night_for(date: str) -> tuple[str, dict[str, Any] | None]:
    """The night a report on ``date`` reads. A night is named for the evening it started (``nightly.night_date``), so
    the morning of D reads D-1's; a night named D exists only once one started after noon on D (an evening report, or
    a short night that ended before midnight), and then it is the newer one. (night date, JSON)."""
    before = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    for d in (date, before):
        got = load_nightly(d)
        if got is not None:
            return d, got
    return before, None


def is_real_night(night: dict[str, Any] | None) -> bool:
    """Only a finished night counts (CC27: a dry run ends ``status: dry-run``; a running one is not over)."""
    return bool(night) and night.get("status") == "finished" and not night.get("dry_run")


def night_lines(night: dict[str, Any] | None) -> list[str]:
    if night is None:
        return ["- No night run recorded for this date (CC27's nightly suites not live yet, or it did not run)."]
    status = str(night.get("status") or "")
    if status == "dry-run" or night.get("dry_run"):
        return [f"- Night {night.get('date') or '?'} was a dry run (`--dry-run`): no test ran, so it is no night."]
    if status == "running":
        return [f"- Night {night.get('date') or '?'} is still running (started {night.get('started') or '?'}); "
                "its results land when it ends."]
    verdict = str(night.get("verdict") or "?")
    lines = [f"- Verdict **{verdict}** on main `{str(night.get('main_sha') or '?')[:9]}`"
             + (f", {night.get('started')} → {night.get('finished')}" if night.get("started") else "") + "."]
    for f in night.get("new_failures") or []:
        if not isinstance(f, dict):
            continue
        by = f.get("brought_by") if isinstance(f.get("brought_by"), dict) else None
        who = f"brought by {by.get('prompt') or '?'} (merge `{str(by.get('merge') or '?')[:9]}`)" if by else "cause not traced"
        nodes = f.get("nodes") or []
        lines.append(f"- NEW failure `{f.get('file')}` ({len(nodes)} node{'s' if len(nodes) != 1 else ''}): {who}")
    return lines


# --- CC46 Do 4: the night closes the fixes it proves ------------------------------------------------------

_TEST_FILE = re.compile(r"(?<![\w/])tests/[\w./-]*?\w\.py\b")


def night_rows(date: str) -> dict[str, dict[str, Any]] | None:
    """{test file: its result row} of the night ``date`` (``<NIGHTLY_DIR>/<date>/results.json``: ``verdict`` PASS,
    EMPTY, KNOWN-FAILURES, NEW-FAILURES, with ``new_failures`` and ``known_failures`` node lists), or None."""
    path = Path(os.environ.get("NIGHTLY_RESULTS_DIR") or NIGHTLY_DIR) / date / "results.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    return {str(r["file"]): r for r in rows if isinstance(r, dict) and r.get("file")}


def night_verdicts(date: str) -> dict[str, str] | None:
    """{test file: verdict} of the night ``date``, or None when it has none."""
    rows = night_rows(date)
    return None if rows is None else {f: str(r.get("verdict") or "") for f, r in rows.items()}


def proof_files(p: pc.Prompt) -> list[str]:
    """The test files a fix prompt's proof names (``tests/….py`` in ``proof:``), else its ``fix_for:`` file."""
    got = list(dict.fromkeys(m.split("::", 1)[0] for m in _TEST_FILE.findall(str(p.meta.get("proof") or ""))))
    return got or ([fix_file(p)] if fix_file(p) else [])


def _git(repo: str, *args: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None


def is_ancestor(repo: str, sha: str, of: str) -> bool:
    r = _git(repo, "merge-base", "--is-ancestor", sha, of)
    return bool(r) and r.returncode == 0


def changed_files(repo: str, sha: str) -> list[str] | None:
    """What a commit changed (a merge: against its first parent), or None when git cannot say."""
    r = _git(repo, "diff", "--name-only", f"{sha}^1", sha)
    if not r or r.returncode != 0:
        r = _git(repo, "show", "--name-only", "--format=", sha)  # a root commit has no parent
    return [x for x in r.stdout.splitlines() if x.strip()] if r and r.returncode == 0 else None


def test_only(repo: str, commits: list[str]) -> bool:
    """Every commit changes only files under ``tests/`` (nothing any unit runs)."""
    for sha in commits:
        files = changed_files(repo, sha)
        if not files or any(not f.startswith("tests/") for f in files):
            return False
    return True


def _nodes_of(p: pc.Prompt, file: str) -> set[str]:
    nodes = p.meta.get("nodes")
    nodes = nodes.split() if isinstance(nodes, str) else nodes if isinstance(nodes, list) else []
    return {str(n) for n in nodes if str(n).split("::", 1)[0] == file}


def file_passed(row: dict[str, Any] | None, nodes: set[str]) -> bool:
    """CC55: PASS, or KNOWN-FAILURES with no new failure where the prompt names its nodes in that file and none of
    them is a known failure (live 11-23: NF20261120a's file carries another test's known failure, so its file was
    never PASS while its own nodes passed every night)."""
    verdict = str((row or {}).get("verdict") or "")
    if verdict == "PASS":
        return True
    known = {str(n) for n in (row or {}).get("known_failures") or []}
    return (verdict == "KNOWN-FAILURES" and not (row or {}).get("new_failures") and bool(nodes)
            and not nodes & known)


def unit_needs(view: Any, repo: str, commits: list[str]) -> tuple[set[str] | None, list[str] | None]:
    """CC55: (the units the commits need by the project's unit map, the map's unit order); (None, None) without a
    map. A commit git cannot list counts as needing a unit (``?``), never as none."""
    try:
        umap = view.unit_map() if hasattr(view, "unit_map") else None
    except (OSError, ValueError):
        umap = None
    if not umap:
        return None, None
    import prompt_deploy as pd

    units: set[str] = set()
    for sha in commits:
        files = changed_files(repo, sha)
        units |= pd.needs(files, umap)[0] if files else {"?"}
    return units, pd.compact(sorted(units, key=lambda u: (umap["order"].index(u) if u in umap["order"]
                                                          else len(umap["order"]), u)), umap)


def _nights_back(night_date: str, night: dict[str, Any] | None, since: float | None) -> list[tuple[str, dict]]:
    """The night ``night_date`` (as given), then each older night on disk named on or after the day of ``since``,
    newest first. No ``since``: the given night only."""
    out: list[tuple[str, dict]] = [(night_date, night or {})]
    if since is None:
        return out
    first = datetime.fromtimestamp(since).strftime("%Y-%m-%d")
    folder = Path(os.environ.get("NIGHTLY_RESULTS_DIR") or NIGHTLY_DIR)
    try:
        names = sorted((f.stem for f in folder.glob("????-??-??.json")), reverse=True)
    except OSError:
        names = []
    for d in names:
        if first <= d < night_date:
            got = load_nightly(d)
            if got is not None:
                out.append((d, got))
    return out


def _judge(repo: str, p: pc.Prompt, files: list[str], commits: list[str], date: str,
           night: dict[str, Any]) -> tuple[bool | None, str, str]:
    """(True: proves it / False: decides against it / None: cannot judge it, why, main sha) for one night."""
    sha = str(night.get("main_sha") or "")
    if not is_real_night(night):
        return None, f"no finished night {date}", sha
    rows = night_rows(date)
    if rows is None:
        return None, f"night {date} has no per-file results", sha
    if not commits:
        return None, "no commits: listed", sha
    miss = next((c for c in commits if not sha or not is_ancestor(repo, c, sha)), None)
    if miss:
        return None, f"its commit {miss[:9]} is not in the night's main {sha[:9] or '?'}", sha
    bad = [f"{f} {(rows.get(f) or {}).get('verdict') or 'not run'}" for f in files
           if not file_passed(rows.get(f), _nodes_of(p, f))]
    return (False, "; ".join(bad), sha) if bad else (True, "", sha)


def night_closes(view: Any, night_date: str, night: dict[str, Any] | None,
                 holder: Any = None) -> list[dict[str, Any]]:
    """CC46 Do 4 (owner 11-16: auto): each fix prompt (``kind: night-fix`` or ``fix_for:``) the night can close or
    must keep, with why. It closes when a real night whose main holds every commit of the prompt passes each test
    file its proof names; a deployed one with ``set done --proof "night <date> <sha>: PASS <files>" --close``, an
    on-main one that no unit runs the same way with ``--no-deploy``. A FAIL, an EMPTY or a missing file keeps it open.
    CC55: no unit runs it = the unit map names no unit for its commits (``tests/`` only without a map); an on-main
    one that needs units is listed as waiting on them (it was skipped silently); a file passes node by node
    (``file_passed``); and the newest finished night since its stage that holds its commits decides (an unfinished
    or missed night no longer holds a proven fix another day). ``holder(p)``: the live session holding it, if any
    (its session closes it). Reads only."""
    repo = str(view.spec["repo"])
    out: list[dict[str, Any]] = []
    for p in view.prompts:
        if p.legacy or not p.has_frontmatter or p.status not in ("deployed", "on-main"):
            continue
        if str(p.meta.get("kind") or "") != FIX_KIND and not p.meta.get("fix_for"):
            continue
        ref = f"{p.module}/{p.id or p.name}"
        files = proof_files(p)
        commits = pc.commits_of(p.meta)
        row: dict[str, Any] = {"ref": ref, "rel": p.rel, "status": p.status, "files": files, "close": False}
        no_deploy = ""
        if p.status == "on-main":
            units, shown = unit_needs(view, repo, commits) if commits else (None, None)
            if units is None:
                if not (commits and test_only(repo, commits)):
                    row["why"] = "waits deploy (it changes code a unit runs)"
                    out.append(row)
                    continue
                no_deploy = "test-only change"
            elif units:
                row["why"] = f"waits deploy of {', '.join(shown or sorted(units))}"
                out.append(row)
                continue
            else:
                no_deploy = "no unit runs it"
        stages = p.meta.get("stages") if isinstance(p.meta.get("stages"), dict) else {}
        since = pc._parse_iso(stages.get("on-main")) or pc._parse_iso(stages.get(p.status))
        why, proved = "", None
        if not files:
            why = "its proof names no test file"
        else:
            first_why = None
            for date, night in _nights_back(night_date, night, since):
                verdict, w, sha = _judge(repo, p, files, commits, date, night)
                first_why = w if first_why is None else first_why
                if verdict is None:
                    continue
                if verdict:
                    proved = (date, sha)
                else:
                    why = w
                break
            if proved is None and not why:
                why = first_why or f"no finished night {night_date}"
        live = holder(p) if holder and not why else None
        if live:
            why = f"held by live {str(live)[:8]}: its session closes it"
        if why:
            row["why"] = why
        else:
            date, sha = proved
            proof = f"night {date} {sha[:9]}: PASS {' '.join(files)}"
            row.update(close=True, proof=proof, why=no_deploy,
                       args=["set", ref, "done", "--proof", proof, "--close", "--expect-status", p.status]
                       + (["--no-deploy", no_deploy] if no_deploy else []))
        out.append(row)
    return sorted(out, key=lambda r: (not r["close"], r["ref"]))


def night_close_lines(rows: list[dict[str, Any]], done: dict[str, str] | None = None) -> list[str]:
    """The report's lines: what the night closed (or would), and what it keeps open, with why."""
    lines = []
    for r in rows:
        if r["close"]:
            verb = (done or {}).get(r["ref"], "would close")
            lines.append(f"- {verb} `{r['ref']}` ({r['status']}{', ' + r['why'] if r['why'] else ''}): {r['proof']}")
        else:
            lines.append(f"- keeps `{r['ref']}` open ({r['status']}): {r['why']}")
    return lines


# --- CC29b Do 1: one fix prompt per NEW night failure -----------------------------------------------------

FIX_KIND = "night-fix"


def fix_file(p: pc.Prompt) -> str:
    """The test file a fix prompt is for: the last word of ``fix_for: "nightly <date> <file>"`` minus any ``::node``."""
    words = str(p.meta.get("fix_for") or "").split()
    return words[-1].split("::", 1)[0] if words else ""


def open_fix_files(view: Any) -> dict[str, str]:
    """{test file: ``module/ID``} for each fix prompt nobody has closed (done, skipped, superseded)."""
    return {fix_file(p): f"{p.module}/{p.id or p.name}" for p in view.prompts
            if p.meta.get("fix_for") and p.status not in pc.CLOSED and fix_file(p)}


def _prompt_module(view: Any, pid: str | None) -> str | None:
    """The module of the prompt a merge subject names (``(L20, #916)`` → ``security``), when exactly one has that id."""
    if not pid:
        return None
    hits = {p.module for p in view.prompts if (p.id or "").lower() == pid.lower()}
    return hits.pop() if len(hits) == 1 else None


def fix_id(date: str, n: int) -> str:
    """``NF<yyyymmdd><a|b|…>``: no trailing ``-NN`` (``scan()`` reads that as a dated twin of another prompt)."""
    letters, k = "", n
    while True:
        letters = chr(ord("a") + k % 26) + letters
        k = k // 26 - 1
        if k < 0:
            return "NF" + date.replace("-", "") + letters


def _taken_ids(view: Any) -> set[str]:
    return {(p.id or "").lower() for p in view.prompts}


def fix_rows(view: Any, night: dict[str, Any] | None, night_date: str) -> tuple[list[dict[str, Any]], list[str]]:
    """(the fix prompts to write, the skipped files with why). One per ``new_failures[]`` entry of a finished night;
    a file that already has an open fix prompt is not filed twice (also within one night)."""
    if not is_real_night(night):
        return [], []
    have = open_fix_files(view)
    taken = _taken_ids(view)
    rows, skipped, n = [], [], 0
    for f in night.get("new_failures") or []:  # type: ignore[union-attr]
        if not isinstance(f, dict) or not f.get("file"):
            continue
        file = str(f["file"])
        if file in have:
            skipped.append(f"{file}: already has an open fix prompt ({have[file]})")
            continue
        while fix_id(night_date, n).lower() in taken:
            n += 1
        fid = fix_id(night_date, n)
        taken.add(fid.lower())
        by = f.get("brought_by") if isinstance(f.get("brought_by"), dict) else None
        module = _prompt_module(view, (by or {}).get("prompt")) or "ops"
        rows.append({"id": fid, "module": module, "file": file, "night": night_date, "failure": f, "brought_by": by,
                     "main_sha": str(night.get("main_sha") or ""), "rel": fix_rel(view, module, fid, file),
                     "first_night": "last_night" in night and not night["last_night"]})  # type: ignore[index]
        have[file] = f"{module}/{fid}"
    return rows, skipped


def fix_rel(view: Any, module: str, fid: str, file: str) -> str:
    spec = view.spec
    folder = pc.module_folder(spec, module) or pc.module_folder(spec, "ops")
    repo = Path(str(spec["repo"]))
    base = folder.relative_to(repo) if folder else Path(str(spec["root"])) / "Ops"
    if spec.get("status_folders"):
        base = base / pc.PENDING_FOLDER
    stem = "".join(c if c.isalnum() else "-" for c in Path(file).stem).strip("-")[:48] or "test"
    return str(base / f"{base.parent.name if spec.get('status_folders') else base.name}-{fid}-Fix-{stem}.md")


def build_fix(row: dict[str, Any], issue: str | None = None) -> str:
    f, by = row["failure"], row["brought_by"]
    nodes = [str(x) for x in f.get("nodes") or []]
    origin = by.get("prompt") if by else None
    meta = {"module": row["module"], "id": row["id"], "kind": FIX_KIND, "status": "pending", "needs_owner": "no",
            "cost": "session tokens only", "depends_on": [], "issue": issue or "",
            "fix_for": f"nightly {row['night']} {row['file']}", "nodes": nodes[:20],
            "brought_by": {k: str(v) for k, v in (by or {}).items() if v} or "",
            "proof": f"{row['file']} passes on main (run_tests.py or the sandbox, compared with tests/known_failures.txt)"
                     " and the next finished night does not list it"}
    meta = {k: v for k, v in meta.items() if v != ""}
    # a night with no night before it cannot say the file passed then (2026-11-10, the first night: CC30)
    first = bool(row.get("first_night"))
    # the night before ran no results for this file's suite (NF20261113km: the sandbox died 11-10..11-12)
    first_results = not first and bool(f.get("first_results"))
    if by:
        cause = (f"the first-parent merge `{str(by.get('merge') or '?')[:9]}` ({by.get('subject') or '?'})"
                 + (f", prompt {origin}" if origin else "") + (f", issue #{by['issue']}" if by.get("issue") else ""))
    elif first:
        cause = "not traced (no night before this one to compare with)"
    elif first_results:
        cause = "not traced (first night with results for this file)"
    else:
        cause = "not traced (no merge since the last green night made it fail)"
    since = ("there was no night before it, so this is a failure not in `tests/known_failures.txt`, not a change"
             " since yesterday" if first else
             "this is the first night with results for this file (the night before ran none for its suite), so"
             " this is a failure not in `tests/known_failures.txt`, not a change since yesterday" if first_results
             else "this file failed there and had passed the night before")
    tail = str(f.get("tail") or "").strip()
    trace = str(f.get("trace_note") or f.get("trace") or "").strip()
    node_lines = "\n".join(f"- `{x}`" for x in nodes[:40]) or "- (no node ids recorded: the whole file failed)"
    if len(nodes) > 40:
        node_lines += f"\n- … and {len(nodes) - 40} more (the night's JSON has them all)"
    body = f"""# {row['module'].title()} {row['id']}: fix `{row['file']}` (new failure, night {row['night']}) (generated)

Paste: `run {row['rel']}`

Generated by `command_center.py night-fixes` (CC29b) from the night of {row['night']} (main
`{row['main_sha'][:9] or '?'}`, report `reports/nightly/{row['night']}.md`). The night runs the full suites on main,
report-only; {since}.

## What failed
- File `{row['file']}` ({f.get('kind') or '?'}), verdict {f.get('verdict') or '?'}.
- Brought by: {cause}.
{node_lines}
""" + (f"\nTail:\n```\n{tail[-1500:]}\n```\n" if tail else "") + (f"\nTrace: {trace}\n" if trace else "") + f"""
## Do
1. Reproduce on main in a worktree (CLAUDE.md §2): a pure file through `scripts/run_tests.py --list`, a full-app file
   through `scripts/run_sandboxed_tests.sh --root=<command_center.py sbx-path {row['module']}/{row['id']}>`. Never bare.
   It may pass now: say so with the run's results and `set … done --no-deploy "<why>"` after checking the night's tail.
2. Find the cause (the merge above is the first suspect; read its diff for this file's imports). Fix the code, not the
   test, unless the test asserted the old behaviour on purpose (then say why in `--notes`).
3. A test that fails first, then passes; `scripts/affected_tests.py --run` on the fix; land with `git merge --no-ff`.
4. If the fix needs a restart: `command_center.py request` as usual.

## Done when
- `{row['file']}` passes on main (results file), and the next finished night does not list it as failing.
- Handoff: memory, `reports/STATUS.md`, `command_center.py set {row['module']}/{row['id']} …`, a comment on the issue.
"""
    return pc.dump_frontmatter(meta) + body


# --- CC29b Do 2: the deploy windows and deploy runs of the last 24 h -----------------------------------------


def _deploy_dirs() -> tuple[Path, Path]:
    import prompt_run as prun

    base = prun.tracker_deploys()
    return base, Path(os.environ.get("CC_WINDOW_RECORDS") or base / "windows")


def _ts(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return pc._parse_iso(v)


def _unit_starts(step: dict[str, Any]) -> list[str]:
    out = []
    for pr in step.get("proofs") or []:
        if "ActiveEnterTimestamp" in str(pr.get("cmd") or ""):
            unit = str(pr.get("cmd")).rsplit(" ", 1)[-1]
            out.append(f"{unit} {str(pr.get('out') or '?').replace('started ', '')}")
    return out


def deploy_records(now: float, hours: float = 24) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(window records, deploy-run records) that started in the ``hours`` before ``now``, oldest first."""
    runs_dir, win_dir = _deploy_dirs()
    since = now - hours * 3600

    def load(d: Path, key: str) -> list[dict[str, Any]]:
        out = []
        for f in sorted(d.glob("2*.json")) if d.is_dir() else []:
            try:
                rec = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            t = _ts(rec.get(key)) if isinstance(rec, dict) else None
            if t is not None and since <= t <= now:
                out.append({**rec, "_t": t})
        return sorted(out, key=lambda r: r["_t"])

    return load(win_dir, "start"), load(runs_dir, "started")


def deploy_lines(now: float, hours: float = 24) -> list[str]:
    """Each window (shipped with its units' start times, or what it waited on and why) and each deploy run that no
    window started (the owner's ``/deploy``)."""
    wins, runs = deploy_records(now, hours)
    lines = []
    used = set()
    for w in wins:
        when = datetime.fromtimestamp(w["_t"]).strftime("%m-%d %H:%M")
        res = str(w.get("result") or "?")
        line = f"- {when} window {w.get('window') or '?'}: **{res}**: {w.get('why') or ''}".rstrip(": ")
        if res == "shipped":
            run = next((r for r in runs if str(r.get("session") or "") == f"window {w.get('window')}"
                        and r["_t"] >= w["_t"] - 60 and id(r) not in used), None)
            if run is not None:
                used.add(id(run))
                starts = [s for st in run.get("steps") or [] for s in _unit_starts(st)]
                line += f"; deploy {run.get('id')} {run.get('result') or '?'}" + (": " + ", ".join(starts) if starts else "")
            if w.get("prompts"):
                line += f"; prompts {', '.join(map(str, w['prompts']))}"
        elif w.get("needs"):
            line += f" (needs: {w['needs']})"
        lines.append(line)
    for r in runs:
        if id(r) in used or str(r.get("session") or "").startswith("window "):
            continue
        when = datetime.fromtimestamp(r["_t"]).strftime("%m-%d %H:%M")
        plan = r.get("plan") if isinstance(r.get("plan"), dict) else {}
        starts = [s for st in r.get("steps") or [] for s in _unit_starts(st)]
        line = f"- {when} `/deploy` {r.get('id')} ({str(r.get('session') or '?')[:8]}): **{r.get('result') or '?'}**"
        line += (": " + ", ".join(starts)) if starts else ""
        if plan.get("prompts"):
            line += f"; prompts {', '.join(map(str, plan['prompts']))}"
        lines.append(line)
    return lines or [f"- No deploy window or deploy run in the last {int(hours)} h."]


# --- the report (Do 1, the parts with data now) and the session start (Do 6) -----------------------------


def report_path(date: str) -> Path:
    return Path(os.environ.get("CC_MORNING_DIR") or REPORTS_DIR) / f"{date}.md"


def report_rel(date: str, root: Path | None = None) -> str | None:
    """CC39: today's report as a path relative to ``root`` (this repo), else to ``~``, else absolute; None when
    there is none."""
    rp = report_path(date)
    if not rp.exists():
        return None
    for base, lead in ((root or Path(__file__).resolve().parent.parent, ""), (Path.home(), "~/")):
        try:
            return lead + str(rp.resolve().relative_to(base.resolve()))
        except ValueError:
            continue
    return str(rp)


def counts(view: Any, top: list[dict[str, Any]]) -> dict[str, int]:
    rows = sweep_rows(view)
    return {"owed": sum(1 for r in rows if r["owed"]), "deployed": len(rows),
            "fix": sum(1 for r in top if r.get("lane") == 0), "legacy": sum(1 for r in rows if r["legacy"])}


def _proof_row_line(r: dict[str, Any]) -> str:
    return (f"- {r['ref']}: deployed {r['deployed']}" + (f", {r['days']} d" if r["days"] is not None else "")
            + (" · owed" if r["owed"] else "") + ("" if r["proof"] else " · no proof written down"))


def deploy_request_lines(requests: list[dict[str, Any]]) -> list[str]:
    """CC37 Do 3: ``- <id> <prompt> · <age> · <units> · <facts> · answered|open [· stale: …]``."""
    return [" · ".join(x for x in (f"- {r['id']} {r['prompt']}", r["age"], r["units"], r["facts"], r["state"], r["stale"]) if x)
            for r in requests] or ["- none"]


def decision_lines(decisions: list[dict[str, Any]]) -> list[str]:
    """CC37 Do 2: ``- <ref> (<age>): <question> → `set <ref> --needs-owner "answered: <your words>"` `` (its Needs you
    action: ``answer in session <sid8>`` when a live session holds the prompt)."""
    return [f"- {d['ref']} ({age_of(d['age_s'])}): {_cut(d['detail'], DECISION_CHARS)} → `{d['action']}`"
            for d in decisions] or ["- none"]


DECISION_CHARS = 240  # the report's question; `inbox` has each one whole


def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def age_of(seconds: int | None) -> str:
    return "?" if seconds is None else f"{max(0, int(seconds)) // 86400}d"


def swap_lines(pct: float | None = None) -> list[str]:
    """CCLOAD: one line when swap is over 80 % used (the box runs out of memory before cores)."""
    if pct is None:
        try:
            import slots
            pct = slots.swap_used_pct()
        except Exception:  # noqa: BLE001 - the report still writes without it
            return []
    if pct <= 80:
        return []
    return ["", "## Box",
            f"- swap {pct:.0f} % used: heavy work queues on `slots.py status`; the real fix is RAM or a second box"]


def build_report(view: Any, date: str, top: list[dict[str, Any]], night: dict[str, Any] | None,
                 fixes: list[str] | None = None, requests: list[dict[str, Any]] | None = None,
                 decisions: list[dict[str, Any]] | None = None) -> str:
    rows = sweep_rows(view)
    tracked, legacy = [r for r in rows if not r["legacy"]], [r for r in rows if r["legacy"]]
    repo = Path(str(view.spec["repo"]))
    sweep = repo / sweep_rel(view, date)
    requests, decisions = requests or [], decisions or []
    lines = [f"# Morning report {date}", "",
             f"Generated {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')} by `command_center.py morning` (CC29).",
             "", f"## Open deploy requests ({len(requests)})", *deploy_request_lines(requests),
             "", f"## Decisions over 7 days ({len(decisions)})", *decision_lines(decisions),
             "", "## Night", *night_lines(night), *(fixes or []), "",
             "## Deploys (last 24 h)", *deploy_lines(view.now), *swap_lines(),
             "", f"## Proofs owed ({len(rows)} deployed, {sum(1 for r in rows if r['owed'])} with no live holder"
                 + (f", {len(legacy)} before proofs were tracked" if legacy else "") + ")"]
    lines += [_proof_row_line(r) for r in tracked] or ["- none"]
    if legacy:
        lines += ["", f"### Deployed before proofs were tracked ({len(legacy)})",
                  "Deployed before CC26 (2026-11-09) with no `proof:`: `command_center.py proofs --legacy` lists them "
                  "with the one command the owner OKs to close them."]
        lines += [_proof_row_line(r) for r in legacy]
    words = batch_words(view, date)
    lines += ["", "## Today's sweep",
              f"- `{sweep}`" + (f": {words}" if words else "")
              + ("" if sweep.exists() else " (not generated yet: `command_center.py proof-sweep`)"),
              "", "## Today's queue (top 5)"]
    lines += [f"{r['rank']}. {r['module']}/{r['id'] or r['name']} ({r['status']}): {r['why']}"
              + ("" if r["status"] in NO_CLAIM else f" · `run {repo / r['rel']}`")  # CC46: nothing to run there
              for r in top[:5]] or ["- nothing open"]
    return "\n".join(lines) + "\n"


def batch_words(view: Any, date: str) -> str:
    """CC129: ``sweep PS<date>: 15 refs, 3 carried`` (+ ``, 4 written`` once its cursor moved) for the day's proof
    sweep; "" when there is none."""
    p = next((p for p in view.prompts if is_sweep(p) and sweep_date(p) == date), None)
    if p is None:
        return ""
    try:
        carried = int(str(p.meta.get("carried") or 0))
    except ValueError:
        carried = 0
    written = len(cursor_of(p))
    return (f"sweep {p.id or sweep_id(date)}: {len(batch_of(p))} refs, {carried} carried"
            + (f", {written} written" if written else ""))


def session_summary(view: Any, top: list[dict[str, Any]], date: str) -> str:
    """At most ``SUMMARY_MAX_LINES`` lines: the counts, then the top 3 to claim (repo-relative paths, CC39)."""
    c = counts(view, top)
    sweep = batch_words(view, date)
    head = (f"Morning {date}: {c['deployed']} proofs owed ({c['owed']} with no live holder"
            + (f", {c['legacy']} before tracking" if c["legacy"] else "") + f") · {c['fix']} fix tasks"
            + (f" · {sweep}" if sweep else ""))
    # CC39 Do 10: repo-relative paths (`run` resolves them, CC35); the report path is /cc's first landing of the day
    # CC46: an on-main or deployed prompt waits on a deploy or its proof; a `run` there finds nothing to do
    picks = [f"  {r['rank']}. run {r['rel']}  ({r['why'][:70]})" for r in top if r["status"] not in NO_CLAIM][:3]
    lines = [head, "Top 3 to claim (`run <path>` as your first message):", *picks] if picks else [head]
    return "\n".join(lines[:SUMMARY_MAX_LINES])


def header_line(view: Any) -> str | None:
    """The /cc card: one header line when today's report exists."""
    date = day_of(view.now)
    rp = report_path(date)
    if not rp.exists():
        return None
    rows = sweep_rows(view)
    legacy = sum(1 for r in rows if r["legacy"])
    sweep = batch_words(view, date)
    return (f"Morning {date} · {len(rows)} proofs owed" + (f" ({legacy} before tracking)" if legacy else "")
            + (f" · {sweep}" if sweep else "") + f" · report {report_rel(date) or rp}")
