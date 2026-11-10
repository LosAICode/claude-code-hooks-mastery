"""CC29 (2026-11-09): the morning: one generated proof-sweep prompt a day, the fix-task and sweep lanes of ``top``,
the SessionStart summary and the morning report (``reports/morning/<date>.md``).

Pure builders over a ``command_center.View``; ``command_center.py proof-sweep`` / ``morning`` write and commit.
The night's results (CC27, ``/var/lib/neurogen-test/nightly/<date>.json``) are read when they exist; the fix prompts
made from night failures carry ``fix_for:`` and rank first (CC29b writes them).
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import prompt_center as pc

SWEEP_KIND = "proof-sweep"
NIGHTLY_DIR = "/var/lib/neurogen-test/nightly"
REPORTS_DIR = Path(__file__).resolve().parent.parent / "reports" / "morning"
SUMMARY_MAX_LINES = 8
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
                     "asks": _owner_ask(p)})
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
    if r["asks"]:
        head += f" **Waits on the owner:** {r['asks']}"
    if r["proof"]:
        return head + f" Proof on record: {r['proof']}"
    return head + " **No proof written down.** Write one from its `## Done when`."


def build_sweep(view: Any, date: str, issue: str | None = None) -> str:
    """The prompt text: PS1's rules (owner's conditions verbatim, 0 credits), one row per deployed prompt."""
    rows = sweep_rows(view)
    sid = sweep_id(date)
    rel = sweep_rel(view, date)
    meta = {"module": "ops", "id": sid, "kind": SWEEP_KIND, "sweep_date": date, "status": "pending",
            "needs_owner": "no",
            "cost": "session tokens only; 0 AI credits (a proof that would cost credits or send real mail, texts or "
                    "calls is not run, it goes to the owner)",
            "depends_on": [], "issue": issue or "",
            "proof": "every prompt listed below is done (proven live) or waits on a named owner question or fix "
                     "prompt; `command_center.py proofs` shows none left unexplained"}
    meta = {k: v for k, v in meta.items() if v != ""}
    owed = sum(1 for r in rows if r["owed"])
    bare = sum(1 for r in rows if not r["proof"])
    body = f"""# Ops {sid}: the morning proof sweep for {date} (generated)

Paste: `run {rel}`

Generated by `command_center.py proof-sweep` (CC29) on {date}. It replaces the hand-made PS1 snapshots: each morning
lists every `deployed` prompt (live, not proven yet), oldest first. {len(rows)} prompts, {owed} whose session was gone
at deploy, {bare} with no proof written down. `deployed` means the code is live in every unit it needs. It does not
mean finished: the live proof is still owed, and only `done` (proven) counts as completed (CC14). Work through
them **one at a time**, so each one ends `done` with a real proof or waits on a named owner question.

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
""" + ("\n".join(_row_line(r) for r in rows) if rows else "- none: no prompt is `deployed` this morning.") + f"""

## Do
For each prompt above, in order, one at a time:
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
5. PASS: `set <module>/<ID> done --proof "<what ran, when, result, cost>" --notes "<evidence>" --close`.
   Use `--dry-run` first to see what it would remove (worktrees, branches), and stop if it lists uncommitted edits.
6. FAIL or owner needed: follow the conditions above. After each prompt, `set ops/{sid} running --progress <n>/{len(rows)}`.
7. If the session's context passes ~300k before the list is done, stop at a clean prompt boundary and write the
   handoff (which are done, which wait, and why). The next session takes this prompt over (`claim ops/{sid}`).

## Done when
- Every prompt listed above is `done` with a recorded proof, or `deployed` with a `needs_owner` question or a filed
  fix prompt. None is left unexplained.
- The handoff (memory, `reports/STATUS.md`, this prompt's status and an issue comment) lists each prompt's outcome.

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


def night_lines(night: dict[str, Any] | None) -> list[str]:
    if night is None:
        return ["- No night run recorded for this date (CC27's nightly suites not live yet, or it did not run)."]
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


# --- the report (Do 1, the parts with data now) and the session start (Do 6) -----------------------------


def report_path(date: str) -> Path:
    return Path(os.environ.get("CC_MORNING_DIR") or REPORTS_DIR) / f"{date}.md"


def counts(view: Any, top: list[dict[str, Any]]) -> dict[str, int]:
    rows = sweep_rows(view)
    return {"owed": sum(1 for r in rows if r["owed"]), "deployed": len(rows),
            "fix": sum(1 for r in top if r.get("lane") == 0)}


def build_report(view: Any, date: str, top: list[dict[str, Any]], night: dict[str, Any] | None) -> str:
    rows = sweep_rows(view)
    repo = Path(str(view.spec["repo"]))
    sweep = repo / sweep_rel(view, date)
    lines = [f"# Morning report {date}", "",
             f"Generated {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')} by `command_center.py morning` (CC29).",
             "", "## Night", *night_lines(night), "",
             "## Deploys", "- Deploy-window results arrive with CC28/CC29b; `command_center.py requests --all` lists today's.",
             "", f"## Proofs owed ({len(rows)} deployed, {sum(1 for r in rows if r['owed'])} with no live holder)"]
    lines += [f"- {r['ref']}: deployed {r['deployed']}" + (f", {r['days']} d" if r["days"] is not None else "")
              + (" · owed" if r["owed"] else "") + ("" if r["proof"] else " · no proof written down") for r in rows] or ["- none"]
    lines += ["", "## Today's sweep",
              f"- `{sweep}`" + ("" if sweep.exists() else " (not generated yet: `command_center.py proof-sweep`)"),
              "", "## Today's queue (top 5)"]
    lines += [f"{r['rank']}. {r['module']}/{r['id'] or r['name']} ({r['status']}): {r['why']} · `run {repo / r['rel']}`"
              for r in top[:5]] or ["- nothing open"]
    return "\n".join(lines) + "\n"


def session_summary(view: Any, top: list[dict[str, Any]], date: str) -> str:
    """At most ``SUMMARY_MAX_LINES`` lines: the counts, today's report when it exists, the top 3 to claim."""
    c = counts(view, top)
    rp = report_path(date)
    head = (f"Morning {date}: {c['deployed']} proofs owed ({c['owed']} with no live holder) · {c['fix']} fix tasks"
            + (f" · report {rp}" if rp.exists() else ""))
    repo = Path(str(view.spec["repo"]))
    picks = [f"  {r['rank']}. run {repo / r['rel']}  ({r['why'][:70]})" for r in top[:3]]
    lines = [head, "Top 3 to claim (`run <path>` as your first message):", *picks] if picks else [head]
    return "\n".join(lines[:SUMMARY_MAX_LINES])


def header_line(view: Any) -> str | None:
    """The /cc card: one header line when today's report exists."""
    date = day_of(view.now)
    rp = report_path(date)
    if not rp.exists():
        return None
    rows = sweep_rows(view)
    return f"Morning {date} · {len(rows)} proofs owed · report {rp}"
