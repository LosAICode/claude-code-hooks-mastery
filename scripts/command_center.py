#!/usr/bin/env python3
"""Prompt command center: every session prompt per module, its status, and who is running it.

Reads the prompt files (frontmatter status) and the session tracker files, and joins them.

    python3 scripts/command_center.py                     # Needs you, Sessions, Work queue, Modules (120 columns)
    python3 scripts/command_center.py --module funnels    # every prompt of one module
    python3 scripts/command_center.py --all               # every prompt of every module
    python3 scripts/command_center.py --json
    python3 scripts/command_center.py --board             # regenerate the module README tables + the root board
    python3 scripts/command_center.py --html              # write the HTML dashboard, print its path
    python3 scripts/command_center.py set <id|module/id|file> <status> [--commit SHA] [--deployed TS]
                                          [--notes TEXT] [--needs-owner TEXT] [--comment] [--close] [--no-commit]
                                          running: [--progress 3/6 text]
                                          done: [--proof TEXT] [--no-deploy WHY] [--dry-run] [--keep-worktree]
    python3 scripts/command_center.py issues [--module M] [--fix [--no-commit]]  # prompts × GitHub issues
    python3 scripts/command_center.py audit [--module M]       # exit 1 when it finds something
    python3 scripts/command_center.py map-check [--unit U] [--map FILE] [--json]  # imports no unit-map rule covers (exit 1)
    python3 scripts/command_center.py board-check             # the hand-written Status Board vs the prompts (read-only)
    python3 scripts/command_center.py board-markers [--no-commit]   # once: a generated Prompts: line per module row
    python3 scripts/command_center.py run <path|module/ID> [--no-commit]  # claim it for this session (CC35)
    python3 scripts/command_center.py claim <ref> [--session SID] [--no-commit]  # attach a live session (or take over an on-main one)
    python3 scripts/command_center.py sbx-path [module/ID]                # /var/tmp/sbx-<module>-<ID>-<n> for a frozen sandbox copy
    python3 scripts/command_center.py park <worktree> [--archive]         # commits + edits + stray files -> archive, then remove
    python3 scripts/command_center.py deploy-check [--module M] [--json] [--apply [--no-commit]]
    python3 scripts/command_center.py inbox [--module M] [--json]        # every open owner ask, by kind, oldest first
    python3 scripts/command_center.py deploy-plan [--module M] [--json]  # guards, migrations, restart order, proofs (prints only)
    python3 scripts/command_center.py deploy-ready [--module M] [--json] # is a deploy safe now (reads only; exit 1 = WAIT)
    python3 scripts/command_center.py deploy-run --owner-ok "<quote>" [--only STEP] [--dry-run]  # the restarts, proven
    python3 scripts/command_center.py proofs [--module M] [--json]       # deployed prompts and what proves them, free first
    python3 scripts/command_center.py next [module] [--parallel] [--json]  # pending prompts that can start now, and why not the rest
    python3 scripts/command_center.py top [N] [module] [--json]         # the most important open prompts, with why
    python3 scripts/command_center.py proof-sweep [--date D] [--dry-run] [--no-issue] [--no-commit]  # today's generated proof sweep (CC29)
    python3 scripts/command_center.py night-fixes [--date D|--night D] [--dry-run] [--no-issue] [--no-commit]  # fix prompts from the night (CC29b)
    python3 scripts/command_center.py tidy [--dry-run] [--no-commit]  # sort, landed worktrees, night sbx copies, stale requests (CC29b)
    python3 scripts/command_center.py morning [--date D] [--write | --summary]  # the morning report / session-start text (CC29)
    python3 scripts/command_center.py migrate [--module M] [--dry-run] [--force]
    python3 scripts/command_center.py hold <module/ID> --owner "<quote>" [--no-commit]  # deploy-ready WAITs, deploy-run refuses
    python3 scripts/command_center.py unhold <module/ID> [--no-commit]
    python3 scripts/command_center.py request <module/ID> --verify PASS|none|diff-only --proof-cost N [--note TEXT]
                                                                         # a peer asks for a deploy; message who it names
    python3 scripts/command_center.py requests [--all] [--json] [--close-stale]  # deploy requests (--all: done too)
    python3 scripts/command_center.py deploy-ready --answer <request id>  # records the verdict on that request

Writes (set, claim, run, request) write and commit first and print ``written: …``; then each tail step (GitHub,
stale requests, clean-up, the page) runs bounded and says how it went. What a killed tail still owes is kept in
``<tracker>/cc-tails/``: re-run the same command to finish it (CC35).

Config: the ``prompts`` block of the session tracker config (see docs/command-center.md).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import html
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "utils"))
import prompt_center as pc  # noqa: E402
import prompt_issues as pi  # noqa: E402
from session_tracker import _second_claim_warning, attach_prompt, load_config, release_prompt, tracker_dir  # noqa: E402

BEGIN, END = "<!-- status:begin -->", "<!-- status:end -->"
# CC18 Do 10: 114 columns + 6 single-space gaps = 120; the owner's ask, commits and notes go on a second line
COLUMNS = [("#", 4), ("id", 6), ("status", 16), ("session", 15), ("updated", 10), ("issue", 5), ("title", 58)]
TABLE_HEADER = "| # | Prompt | Status | Owner | Commit | Issue | Updated | Notes |\n|---|---|---|---|---|---|---|---|\n"
BOARD_HEADER = "| Module | Done | Progress | Running | Pending | Blocked |\n|---|---|---|---|---|---|\n"


# --- helpers ---------------------------------------------------------------------------------------


def age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def fit(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


WIDTH = 120  # CC18: the owner's terminal


def wrap(line: str, width: int = WIDTH) -> list[str]:
    """``line`` as lines of at most ``width``: an overflow continues on a line indented 4 past the first, cut at a
    word (mid-word only when one word is wider than the room)."""
    if len(line) <= width:
        return [line]
    lead = len(line) - len(line.lstrip(" "))
    pad = " " * min(lead + 4, width // 3)
    out, rest, floor = [], line, lead
    while len(rest) > width:
        cut = rest.rfind(" ", floor + 1, width + 1)
        if cut <= floor:
            cut = width
        out.append(rest[:cut].rstrip())
        rest, floor = pad + rest[cut:].lstrip(), len(pad)
    return out + [rest]


def wrap_text(text: str, width: int = WIDTH) -> str:
    return "\n".join(part for line in text.split("\n") for part in wrap(line, width))


def col_widths(view: Any) -> tuple[int, int]:
    """CC18 Do 1: (module column, ``module/ID`` column) sized to the longest key: at least 14, the ref at most 28."""
    mods = [str(p.module) for p in view.prompts] or [""]
    refs = [f"{p.module}/{p.id or p.name}" for p in view.prompts] or [""]
    return max(14, max(map(len, mods)) + 1), min(28, max(map(len, refs)) + 1)


def meta_str(p: pc.Prompt, key: str) -> str:
    v = p.meta.get(key)
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return str(v or "")


def commit_cell(p: pc.Prompt) -> str:
    """The ``commits`` list, else the older ``commit`` text as written."""
    return meta_str(p, "commits") or meta_str(p, "commit")


def run_cell(runs: list[dict[str, Any]]) -> str:
    live = [r for r in runs if r.get("live")]
    if live:
        return f"{live[0]['sid8']} {age(live[0]['age_s'])}"
    return f"{runs[0]['sid8']} {runs[0]['state']}" if runs else ""


class View:
    """Everything the renderers need, loaded once."""

    def __init__(self, cfg: dict[str, Any], now: float) -> None:
        self.cfg, self.now = cfg, now
        self.spec = pc.prompts_cfg(cfg)
        self.prompts = pc.scan(cfg)
        d = tracker_dir()
        self.sessions = pc.load_sessions(d) if d.is_dir() else []
        self.runs = pc.join(self.prompts, self.sessions, cfg, now)
        self.modules = pc.progress(self.prompts, self.runs)

    def runs_of(self, p: pc.Prompt) -> list[dict[str, Any]]:
        return self.runs.get(p.rel, [])

    def status_of(self, p: pc.Prompt) -> str:
        return pc.effective_status(p, self.runs_of(p))


# --- terminal ----------------------------------------------------------------------------------------


def bar(done: int, total: int, cells: int = 10) -> str:
    """CC18 Do 11: ``[██████░░░░]``, a cell per tenth, rounded half up."""
    full = min(cells, int(done * cells / total + 0.5)) if total else 0
    return "[" + "█" * full + "░" * (cells - full) + "]"


def module_line(m: dict[str, Any], mod_w: int = 14) -> str:
    c = m["counts"]
    parts = [f"{bar(m['finished'], m['total'])} {m['finished']}/{m['total']} done"]
    if c.get("on-main"):
        parts.append(f"{c['on-main']} on main (held)")
    if c.get("on-branch"):
        parts.append(f"{c['on-branch']} on branch")
    if m["running"]:
        # CC33 Do 7: which prompt each session holds (live 11-13: "8d837ce4, 17m, 8d837ce4, 17m" hid HF14 and HF16)
        who = ", ".join(f"{p.id or p.name}@{r['sid8']} {age(r['age_s'])}" if r else f"{p.id or p.name}@?"
                        for p, r in m["running"])
        sids = [r["sid8"] for _, r in m["running"] if r]
        twice = "".join(f" ⚠ {sid}: {sids.count(sid)} prompts" for sid in dict.fromkeys(sids) if sids.count(sid) > 1)
        parts.append(f"{len(m['running'])} running ({who}){twice}")
    if m.get("active"):
        who = ", ".join(f"{r['sid8']}, {age(r['age_s'])}" for _, r in m["active"])
        parts.append(f"{len(m['active'])} active ({who})")
    if c.get("pending"):
        parts.append(f"{c['pending']} pending")
    if c.get("blocked"):
        parts.append(f"{c['blocked']} blocked")
    if c.get("stalled"):
        parts.append(f"{c['stalled']} stalled")
    return f"{m['module']:<{mod_w}}" + " · ".join(parts)


def _row(module: str, p: pc.Prompt, tail: str, mod_w: int = 14) -> str:
    return f"  {module:<{mod_w}}{(p.id or ''):<7}{fit(p.title or p.name, 36):<36}  {tail}".rstrip()


def session_rows(view: View) -> list[dict[str, Any]]:
    """One row per live session, WAITING ON YOU first, then newest activity first (CC8: every live session is on the
    command center, whatever its prompt's status, or with a hint to claim one)."""
    alive = pc.alive_session_ids()
    live = pc.live_session_ids(view.sessions, view.now, alive=alive)
    by_rel = {p.rel: p for p in view.prompts}
    prompt_of: dict[str, pc.Prompt] = {}
    for p in view.prompts:
        for r in view.runs_of(p):
            prompt_of.setdefault(r["sid"], p)
    rows = []
    for s in view.sessions:
        sid = str(s["session_id"])
        if sid not in live:
            continue
        own = str(s.get("prompt_file") or "")  # its claimed prompt first, when the join kept it
        p = by_rel[own] if any(r["sid"] == sid for r in view.runs.get(own, [])) else prompt_of.get(sid)
        state = pc.session_display_state(s, view.now, alive=alive)
        seen = pc._parse_iso(s.get("last_seen")) or view.now
        reason = str(s.get("waiting_reason") or "").strip()
        row: dict[str, Any] = {
            "sid": sid, "sid8": sid[:8], "state": state, "age_s": max(0, int(view.now - seen)),
            # CC18 Do 6: the generic text says no more than WAITING ON YOU; the row shows `on: <last_tool>` instead
            "waiting_on": reason if state == "WAITING ON YOU" and reason and reason != GENERIC_WAIT else None,
            "last_tool": s.get("last_tool"), "prompt": None, "unclaimed": None, "branch": s.get("branch"), "worktree": s.get("worktree"),
            "last_commit": s.get("last_commit"), "task": s.get("task")}
        if p:
            row["prompt"] = {"module": p.module, "id": p.id, "rel": p.rel, "title": p.title or p.name,
                             "status": view.status_of(p), "progress": p.meta.get("progress")}
        else:
            rel = s.get("prompt_mentioned")
            rel = rel if rel in by_rel else pc.resolve_prompt(str(s.get("task") or ""), view.cfg, view.prompts)
            q = by_rel.get(rel) if rel else None
            if q and q.status in ("pending", "blocked") and rel not in (s.get("released_prompts") or []):
                ref = f"{q.module}/{q.id}" if q.id else q.name
                row["unclaimed"] = {"module": q.module, "id": q.id, "rel": q.rel,
                                    "claim": f"command_center.py claim {ref} --session {sid[:8]}"}
        rows.append(row)
    rows.sort(key=lambda r: r["age_s"])
    rows.sort(key=lambda r: r["state"] != "WAITING ON YOU")
    return rows


def session_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    return {"live": len(rows), "working": sum(r["state"] == "working" for r in rows),
            "waiting": sum(r["state"] == "WAITING ON YOU" for r in rows), "idle": sum(r["state"] == "idle" for r in rows),
            "no_prompt": sum(r["prompt"] is None for r in rows)}


def session_what(r: dict[str, Any]) -> str:
    """The prompt part of a Sessions row: the prompt and its status, the claim to paste, or ``no prompt``."""
    p, u = r["prompt"], r["unclaimed"]
    if p:
        tail = f" {p['progress']}" if p.get("progress") else ""
        return f"{p['module']} {p['id'] or p['rel'].rsplit('/', 1)[-1]} {fit(p['title'], 36)} · {p['status']}{tail}"
    if u:
        ref = f"{u['module']}/{u['id']}" if u["id"] else u["rel"].rsplit("/", 1)[-1]
        return f"unclaimed: {ref} → {u['claim']}"
    return "no prompt" + (f" · {fit(str(r['task']), 40)}" if r.get("task") else "")


GENERIC_WAIT = "Claude is waiting for your input"  # says no more than the row's WAITING ON YOU


def doing(r: dict[str, Any]) -> str:
    """What a WAITING session was doing: its last tool without the ``Tool: `` prefix, cut at 60 (CC18 Do 6)."""
    tool = str(r.get("last_tool") or "").strip()
    return fit(re.sub(r"^[\w.-]+:\s+", "", tool), 60) if tool else ""


def model_short(model: str) -> str:
    """``claude-opus-5-5`` → ``opus``; anything else as it is."""
    m = re.match(r"claude-([a-z]+)", str(model or ""))
    return m.group(1) if m else str(model or "")


def usage_parts(u: dict[str, Any] | None) -> list[str]:
    """CC24: ``ctx 182k``, ``opus``, ``$74`` from the usage cache's row, then the flags: past 300k of context (the
    existing hand-off rule), and a Fable session that touched code (an Edit/Write on a non-doc path) this turn."""
    import usage_cache as uc

    if not u:
        return []
    parts, ctx, model = [], u.get("ctx"), str(u.get("model") or "")
    if isinstance(ctx, int):
        parts.append(f"ctx {ctx / 1000:.0f}k")
    if model:
        parts.append(model_short(model))
    if isinstance(u.get("cost_today"), (int, float)):
        parts.append(f"${u['cost_today']:,.0f}")
    if isinstance(ctx, int) and ctx > uc.PAST_CONTEXT:
        parts.append("⚠ past 300k: hand off and start fresh")
    if "fable" in model.lower() and u.get("code_edits"):
        parts.append("⚠ Fable editing code")
    return parts


def session_line(r: dict[str, Any]) -> str:
    where = r.get("branch") or os.path.basename(str(r.get("worktree") or "")) or ""
    real = r.get("waiting_on") and r["waiting_on"] != GENERIC_WAIT
    on = doing(r) if r.get("state") == "WAITING ON YOU" and not real else ""
    extras = [*usage_parts(r.get("usage")),
              f"waits on: {r['waiting_on']}" if real else (f"on: {on}" if on else ""), f"@{where}" if where else "",
              f"last {str(r['last_commit']).split()[0]}" if str(r.get("last_commit") or "").strip() else ""]
    return f"  {r['sid8']}  {r['state']} {age(r['age_s'])}  {session_what(r)}" + "".join(f" · {x}" for x in extras if x)


PARKED_AFTER_S = 24 * 3600
STALE_BRANCH_S = 3 * 86400  # CC15 Do 5: on-branch this long with no session = Stalled, "land or park"


def parked(view: View) -> list[tuple[str, pc.Prompt, str, int]]:
    """The idle on-branch prompts not yet stale (24 h to 3 days); the older ones are ``stale_branches``."""
    return [row for row in idle_branches(view) if row[3] < STALE_BRANCH_S]


def stale_branches(view: View) -> list[tuple[str, pc.Prompt, str, int]]:
    return [row for row in idle_branches(view) if row[3] >= STALE_BRANCH_S]


def idle_branches(view: View) -> list[tuple[str, pc.Prompt, str, int]]:
    """(module, prompt, branch tip, age) per on-branch prompt no live session holds, unmoved for 24 h (report only)."""
    out = []
    for m in view.modules:
        for p, status in m["prompts"]:
            if status != "on-branch" or any(r.get("live") for r in view.runs_of(p)):
                continue
            since = pc._parse_iso(p.meta.get("updated"))
            if since is None:
                try:
                    since = p.path.stat().st_mtime
                except OSError:
                    continue
            if view.now - since >= PARKED_AFTER_S:
                out.append((m["module"], p, (pc.commits_of(p.meta) or ["-"])[-1], int(view.now - since)))
    return sorted(out, key=lambda x: -x[3])


def _since(p: pc.Prompt) -> float | None:
    """When the prompt last moved: its ``updated:``, else the file's mtime."""
    since = pc._parse_iso(p.meta.get("updated"))
    if since is None:
        try:
            since = p.path.stat().st_mtime
        except OSError:
            pass
    return since


def ref_of(p: pc.Prompt) -> str:
    return f"{p.module}/{p.id or p.name}"


def stale_requests(view: View) -> dict[str, str]:
    """CC18 Do 5: {request id: prompt status} for each open or answered request whose prompt is now deployed or done
    (answered by the status; only ``close_stale`` or ``deploy-run`` closes it)."""
    import prompt_requests as pq

    status = {ref_of(p).lower(): str(p.meta.get("status") or p.status) for p in view.prompts}
    out = {}
    for r in pq.load():
        st = status.get(str(r.get("prompt") or "").lower())
        if r.get("state") in ("open", "answered") and st in ("deployed", "done"):
            out[r["id"]] = st
    return out


def open_requests(view: View) -> list[dict[str, Any]]:
    """The deploy requests still waiting on the owner: open and not stale, oldest first."""
    import prompt_requests as pq

    stale = stale_requests(view)
    return [r for r in pq.load() if r.get("state") == "open" and r["id"] not in stale]


ANSWER_STALE_S = 86400  # CC37 Do 3: an answered request this old was never run
DECISION_ESCALATE_S = 7 * 86400  # CC37 Do 2: a decision this old rises above the waiting sessions


def stale_answer(r: dict[str, Any], now: float) -> str | None:
    """CC37 Do 3: ``stale: answered 2026-11-08, never run`` for an answered request over 24 h old; None otherwise."""
    at = pc._parse_iso(r.get("answered_at"))
    if r.get("state") != "answered" or at is None or now - at < ANSWER_STALE_S:
        return None
    return f"stale: answered {datetime.fromtimestamp(at).strftime('%Y-%m-%d')}, never run"


def answered_stale(view: View) -> list[dict[str, Any]]:
    """CC37 Do 3: the answered requests nobody ran (over 24 h), oldest first, each with its ``stale`` text; a request
    whose prompt is deployed or done is CC18's stale kind instead (``--close-stale`` closes it)."""
    import prompt_requests as pq

    by_status = stale_requests(view)
    out = []
    for r in pq.load():
        why = stale_answer(r, view.now)
        if why and r["id"] not in by_status:
            out.append({**r, "stale": why})
    return out


def request_rows(view: View) -> list[dict[str, Any]]:
    """CC37 Do 3: the morning report's open deploy requests: every open and answered one whose prompt is not deployed
    or done yet, oldest first, with its age, the units its prompt waits on, its facts and its stale text."""
    import prompt_deploy as pd
    import prompt_plan as pp
    import prompt_requests as pq

    by_status = stale_requests(view)
    reqs = [r for r in pq.load() if r.get("state") in ("open", "answered") and r["id"] not in by_status]
    waits: dict[str, list[str]] | None = None
    if reqs:
        try:
            umap = pd.load_map(view.spec)
            if umap is not None:
                asked = {str(r.get("prompt") or "").lower() for r in reqs}
                only = {p.rel for p in view.prompts if ref_of(p).lower() in asked}
                plan = pp.deploy_plan(view.prompts, umap, pd.history_for(view.spec), repo=str(view.spec["repo"]), only=only)
                waits = {f"{e['module']}/{e['id'] or e['name']}".lower(): [short_unit(u, umap) for u in e["waits"]]
                         for e in plan["prompts"]}
        except (OSError, ValueError, KeyError):
            waits = None
    out = []
    for r in reqs:
        since = pc._parse_iso(r.get("ts"))
        units = ("units unknown" if waits is None
                 else ", ".join(waits.get(str(r.get("prompt") or "").lower()) or []) or "nothing to restart")
        out.append({"id": r["id"], "prompt": r.get("prompt"), "state": r.get("state"), "units": units,
                    "age": age(view.now - since) if since is not None else "?", "facts": request_facts(r),
                    "stale": stale_answer(r, view.now)})
    return out


def memory_item(view: View) -> dict[str, Any] | None:
    """CC37 Do 5: MEMORY.md over its cap (the usage cache's measure) as a Needs you item. Report only: nothing here
    ever writes a memory file."""
    import usage_cache as uc

    ucfg = view.spec.get("usage")
    if not isinstance(ucfg, dict):
        return None
    try:
        over = uc.memory_over(uc.load(str(ucfg.get("cache") or uc.DEFAULT_CACHE)), ucfg)
    except (TypeError, ValueError, AttributeError):
        return None
    if over is None:
        return None
    kb, cap = over
    return {"kind": "memory", "ref": "MEMORY.md", "rel": None, "age_s": None,
            "detail": f'MEMORY.md {kb:.0f} KB > {cap:.0f} KB: move the oldest "Current work" lines to memory_index_more.md',
            "action": "a session moves them (/cc never edits memory)"}


def _cost(c: Any) -> str:
    return f"{round(float(c), 4):g}"


def _is_cost(c: Any) -> bool:
    return isinstance(c, (int, float)) and not isinstance(c, bool)


def request_facts(r: dict[str, Any]) -> str:
    """CC20: ``verify PASS · proof 0.05 cr`` (what the owner needs before an OK); a request from before CC20 says so."""
    v = r.get("verify")
    c = r.get("proof_cost")
    big = " (over 5 cr: needs its own owner OK)" if _is_cost(c) and float(c) > OWN_OK_CREDITS else ""
    return " · ".join((f"verify {v}" if v else "verify not given",
                       f"proof {_cost(c)} cr{big}" if _is_cost(c) else "proof cost not given"))


OWN_OK_CREDITS = 5  # CC36 Do 6: a proof dearer than this is a separate build or run: it needs its own owner OK


def proof_total(rows: list[dict[str, Any]]) -> str | None:
    """CC20 Do 3: ``proofs: 4, 0.05 credits in all`` over the queued requests (None when there are none). CC36 Do 6:
    one proof per prompt (its latest request), and a cost over 5 credits is not this deploy's proof: it is left out
    of the sum and named (``<prompt> 51 cr: needs its own owner OK``)."""
    if not rows:
        return None
    latest: dict[Any, dict[str, Any]] = {}
    for i, r in sorted(enumerate(rows), key=lambda ir: str(ir[1].get("id") or "")):
        latest[r.get("prompt") or r.get("id") or f"#{i}"] = r
    costs = [(k, r.get("proof_cost")) for k, r in latest.items()]
    big = [(k, float(c)) for k, c in costs if _is_cost(c) and float(c) > OWN_OK_CREDITS]
    known = [float(c) for _, c in costs if _is_cost(c) and float(c) <= OWN_OK_CREDITS]
    missing = sum(1 for _, c in costs if not _is_cost(c))
    return (f"proofs: {len(latest)}, {_cost(sum(known))} credits in all"
            + (f", {missing} without a cost" if missing else "")
            + "".join(f"; {k} {_cost(c)} cr: needs its own owner OK" for k, c in big))


def request_lines(queued: list[dict[str, Any]], req: dict[str, Any] | None) -> list[str]:
    """deploy-ready: the answered request's facts, then the total over the queued ones."""
    out = [f"request {req['id']} ({req.get('prompt')}): {request_facts(req)}"] if req else []
    total = proof_total(queued)
    return out + ([total] if total else [])


def session_names() -> dict[str, str]:
    """{session id: the name SendMessage addresses it by} for each Claude Code session whose process is alive."""
    return {str(d["sessionId"]): str(d["name"]) for d in pc.claude_sessions() if d.get("name")}


def who(sid: str, names: dict[str, str], by_sid: dict[str, dict[str, Any]]) -> str:
    """CC26 Do 1: a session as SendMessage addresses it: its Claude Code name, else the tracker's, else ``[sid8]``."""
    return names.get(sid) or str((by_sid.get(sid) or {}).get("name") or "") or f"[{sid[:8]}]"


def cc_holder(view: View, exclude: str | None) -> dict[str, str] | None:
    """CC20 Do 1: the live session that holds /cc: the newest to run /cc, ``deploy-ready`` or ``deploy-run``
    (``cc_at``, set by the session tracker), alive and addressable, never the requester. None: nobody holds it.
    CC26 Do 4: ``prompts.deploy_coordinator`` (a session name), when set and live, holds it; the requester is
    ``exclude`` and every session this process runs under (its pid an ancestor), not only the env var's."""
    import prompt_ready as pr

    live = pc.live_session_ids(view.sessions, view.now)
    names = session_names()
    mine = pr.own_session_ids() | ({exclude} if exclude else set())
    coord = str(view.spec.get("deploy_coordinator") or "").strip()
    if coord:
        for sid, name in sorted(names.items()):
            if name == coord and sid not in mine:
                return {"session": sid, "name": name}
    best = None
    for s in view.sessions:
        sid = str(s.get("session_id") or "")
        at = pc._parse_iso(s.get("cc_at"))
        if not sid or at is None or sid not in live or sid in mine or sid not in names:
            continue
        if best is None or at > best[0]:
            best = (at, {"session": sid, "name": names[sid]})
    return best[1] if best else None


def close_stale(view: View, ref: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
    """``requests --close-stale`` and ``deploy-check --apply``: every stale request → done, ``deploy: "by status"``.
    CC22 Do 3: with ``ref`` (``set <ref> deployed|done|skipped|superseded``), that prompt's open and answered
    requests → done, ``deploy: "by set <status>"``; a held one stays held (only the owner unholds)."""
    import prompt_requests as pq

    if ref is not None:
        done = pq.update(lambda r: str(r.get("prompt") or "").lower() == ref.lower()
                         and r.get("state") in ("open", "answered"),
                         {"state": "done", "deploy": f"by set {status}", "done_at": _iso(time.time())})
        if done:
            print("deploy requests closed by `set`: " + ", ".join(f"{r['id']} ({r.get('prompt')})" for r in done))
        return done
    stale = stale_requests(view)
    if not stale:
        return []
    done = pq.update(lambda r: r["id"] in stale and r.get("state") in ("open", "answered"),
                     {"state": "done", "deploy": "by status", "done_at": _iso(time.time())})
    if done:
        print("stale deploy requests closed (prompt deployed or done): "
              + ", ".join(f"{r['id']} ({r.get('prompt')})" for r in done))
    return done


def live_sid(view: View, p: pc.Prompt, live: set[str]) -> str | None:
    """The live session holding the prompt (sid8), if any."""
    for r in view.runs_of(p):
        if r.get("live"):
            return str(r["sid8"])
    sid = str(p.meta.get("session_id") or "")
    return sid[:8] if sid and sid in live else None


DECISIONS_SHOWN = 10  # the view lists this many decisions; `inbox` lists every one


def short_unit(name: str, umap: dict[str, Any]) -> str:
    """``neurogenserver-celery-beat`` → ``celery-beat`` when ``neurogenserver`` is itself a unit (a web member)."""
    head, _, rest = name.partition("-")
    units = {u for ms in (umap.get("groups") or {}).values() for u in ms}
    return rest if rest and head in units else name


def restart_plan_item(view: View, reqs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """CC22 Do 2: the open requests as ONE Needs you item (the merged plan, its paste line, its proofs); None when
    the unit map is missing or unreadable (the caller falls back to one row per request)."""
    import prompt_deploy as pd
    import prompt_plan as pp

    try:
        umap = pd.load_map(view.spec)
        if umap is None:
            return None
        # CC32: plan only what the item shows, the requested prompts and every on-main one (deploy-run ships all of
        # main: "also ships"); deploy-plan/-ready/-run keep the full check
        asked = {str(r.get("prompt") or "").lower() for r in reqs}
        only = {p.rel for p in view.prompts if p.status == "on-main" or f"{p.module}/{p.id or p.name}".lower() in asked}
        plan = pp.deploy_plan(view.prompts, umap, pd.history_for(view.spec), repo=str(view.spec["repo"]), only=only)
    except (OSError, ValueError, KeyError):
        return None
    m = pp.merged_plan(reqs, plan)
    n = len(reqs)
    names = ", ".join(short_unit(u, umap) for u in m["units"]) or "nothing to restart"
    detail = " · ".join(x for x in (
        f"{n} request{'s' if n != 1 else ''} → {names}",
        m["also_ships"] and "also ships: " + ", ".join(short_unit(u, umap) for u in m["also_ships"]),
        m["no_restart"] and "no restart for " + ", ".join(m["no_restart"]),
        *(f"guard first: {g['name']}" for g in m["guards"])) if x)
    since = min((s for s in (pc._parse_iso(r.get("ts")) for r in reqs) if s is not None), default=None)

    def asked(ref: str) -> str:  # who asked and what they need: `requests` has each note whole
        mine = [r for r in reqs if str(r.get("prompt") or "") == ref]
        who = ", ".join(dict.fromkeys(str(r.get("session") or "-")[:8] for r in mine))
        notes = " / ".join(fit(str(r["note"]), 100) for r in mine if r.get("note"))
        return f" · asked by {who}" + (f" · {notes}" if notes else "")

    return {"kind": "restart plan", "ref": ", ".join(m["prompts"]), "rel": None, "detail": detail,
            "action": 'deploy-run --owner-ok "<your words>"', "requests": m["requests"], "units": m["units"],
            "proofs": [f"{x['prompt']}: {x['proof'] or '(no proof line)'}"
                       + (f" · {_cost(x['proof_cost'])} cr" if _is_cost(x["proof_cost"]) else "") + asked(x["prompt"])
                       for x in m["proofs"]],
            "age_s": int(view.now - since) if since is not None else None}


def needs_you(view: View, rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """CC18 Do 2: what only the owner can move, in order: open deploy requests, WAITING sessions, owner holds, blocked
    prompts, decisions (an open prompt's ``needs_owner`` of kind decision, not yet answered). A prompt shows once.
    CC37: answered requests nobody ran come after the open ones; a decision past 7 days (``escalated``) rises above
    the waiting sessions; a MEMORY.md over its cap is the last item."""
    import prompt_ready as pr

    rows = session_rows(view) if rows is None else rows
    live = pc.live_session_ids(view.sessions, view.now)
    items: list[dict[str, Any]] = []

    def add(kind: str, ref: str, detail: str, action: str, since: float | None, rel: str | None = None) -> None:
        items.append({"kind": kind, "ref": ref, "rel": rel, "detail": detail, "action": action,
                      "age_s": int(view.now - since) if since is not None else None})

    gap = _verify_gap(view)
    if gap:  # CC21 Do 3: the one step that unblocks every queued restart, so it comes first
        add("verify", "main", pr.gap_summary(gap),
            'run /verify, then python3 /opt/claude-code-hooks-mastery/scripts/verify_record.py --summary "<verify result>"', None)
    reqs = open_requests(view)
    merged = restart_plan_item(view, reqs) if reqs else None
    if merged:
        items.append(merged)
    for r in [] if merged else reqs:
        note = str(r.get("note") or "")
        since = pc._parse_iso(r.get("ts"))
        cut = fit(note, 100) + (" (`requests` has it whole)" if len(note) > 100 else "")
        detail = " · ".join(x for x in (str(r.get("session") or "-")[:8],
                                        f"{age(view.now - since)} ago" if since is not None else "",
                                        request_facts(r), cut) if x)
        add("deploy request", str(r.get("prompt")), detail, f"deploy-ready --answer {r['id']}", since)
    for r in answered_stale(view):  # CC37 Do 3: an answer nobody ran drops out of every other list
        add("stale request", str(r.get("prompt")), f"{r['id']} · {r['stale']} · {request_facts(r)}",
            f'requests --close {r["id"]} --owner "<your words>"', pc._parse_iso(r.get("ts")))
    waiting_at = len(items)
    for r in rows:
        if r["state"] != "WAITING ON YOU":
            continue
        q = r["prompt"]
        ref = f"{q['module']}/{q['id'] or q['rel'].rsplit('/', 1)[-1]}" if q else "(no prompt)"
        what = f"waits on: {r['waiting_on']}" if r.get("waiting_on") else (f"on: {doing(r)}" if doing(r) else "waits for your answer")
        add("waiting", ref, f"{r['sid8']} · {what}", f"answer in session {r['sid8']}", view.now - r["age_s"],
            q["rel"] if q else None)
    open_ps = [p for p in view.prompts if p.status not in pc.CLOSED]
    seen: set[str] = set()
    for p in open_ps:
        quote = pr.hold_quote(p.meta)
        if quote is not None:
            seen.add(p.rel)
            add("held", ref_of(p), f'held by the owner ("{quote}")', f"unhold {ref_of(p)}", _since(p), p.rel)
    for m in view.modules:
        for p in m["blocked"]:
            if p.rel in seen:
                continue
            seen.add(p.rel)
            sid = live_sid(view, p, live)
            add("blocked", ref_of(p), owner_ask(p) or meta_str(p, "notes") or "no reason given",
                f"answer in session {sid}" if sid else f"run {p.rel} (after your OK)", _since(p), p.rel)
    decisions = []
    for p in open_ps:
        ask = owner_ask(p)
        if p.rel in seen or not ask or ANSWERED.match(ask) or ask_kind(ask) != "decision":
            continue
        st, sid = view.status_of(p), live_sid(view, p, live)
        since = _since(p)
        old = since is not None and view.now - since >= DECISION_ESCALATE_S
        decisions.append((st == "deployed", -(view.now - since if since is not None else 0), {
            "kind": "decision", "ref": ref_of(p), "rel": p.rel, "detail": (f"({st}) " if st != "pending" else "") + ask,
            "action": f"answer in session {sid}" if sid else f'set {ref_of(p)} --needs-owner "answered: <your words>"',
            "age_s": int(view.now - since) if since is not None else None, "escalated": old}))
    ordered = [d for _, _, d in sorted(decisions, key=lambda x: x[:2])]
    # CC37 Do 2: a decision past 7 days rises above the waiting sessions (oldest first), the rest stay last
    items[waiting_at:waiting_at] = [d for d in ordered if d["escalated"]]
    items += [d for d in ordered if not d["escalated"]]
    mem = memory_item(view)
    if mem:  # CC37 Do 5: report only; /cc never edits memory
        items.append(mem)
    return items


def item_label(it: dict[str, Any]) -> str:
    """``waiting 5m``, ``decision 2d``; CC37 Do 2: a decision past 7 days reads ``decision ⏰ 8d``."""
    if it["kind"] not in ("waiting", "decision") or it["age_s"] is None:
        return it["kind"]
    return it["kind"] + (" ⏰" if it.get("escalated") else "") + f" {age(it['age_s'])}"


def needs_you_lines(items: list[dict[str, Any]], ref_w: int, total: str | None = None) -> list[str]:
    """The numbered Needs you block: one line per item, then its action (``→ …``); ``total`` (CC20: the queued
    requests' proof cost) under the heading."""
    if not items:
        return []
    out = ["", f"Needs you ({len(items)})"] + ([f"  {total}"] if total else [])
    shown = hidden = 0
    for n, it in enumerate(items, 1):
        if it["kind"] == "decision":
            shown += 1
            if shown > DECISIONS_SHOWN:
                hidden += 1
                continue
        label = item_label(it)
        head = f"  {n:>2}  {label:<15} " + ("" if it["kind"] == "restart plan"  # its detail and proofs name each prompt
                                             else f"{it['ref']:<{ref_w}} ")
        detail = it["detail"] if it["kind"] in ("deploy request", "restart plan") else fit(it["detail"], max(20, WIDTH - len(head)))
        out += [head + detail, f"       → {it['action']}"]  # a request note is cut at 100 already; it wraps
        out += [f"         proof: {x}" for x in it.get("proofs") or []]
    if hidden:
        out.append(f"  + {hidden} more decision{'s' if hidden != 1 else ''}: `inbox` lists every one")
    return out


def _next(view: View) -> dict[str, list[dict[str, Any]]]:
    """``next_prompts`` (first per module), with the unit map when one loads."""
    import prompt_deploy as pd
    import prompt_plan as pp

    try:
        umap = pd.load_map(view.spec)
    except (OSError, ValueError):
        umap = None
    return pp.next_prompts(view, umap, False)


def work_queue(view: View, startable: int | None = None) -> dict[str, int]:
    """CC18 Do 8: what sessions do: running, stalled (incl. on-branch 3 d+), parked, proofs owed, startable."""
    import prompt_plan as pp

    return {"running": sum(len(m["running"]) for m in view.modules),
            "stalled": sum(len(m["stalled"]) for m in view.modules) + len(stale_branches(view)),
            "parked": len(parked(view)), "proofs_owed": len(pp.proofs(view.prompts)),
            "startable": len(_next(view)["start"]) if startable is None else startable}


def _counted(pairs: list[tuple[int, str, str]]) -> str:
    return " · ".join(f"{n} {one if n == 1 else many}" for n, one, many in pairs if n)


def header_lines(view: View, items: list[dict[str, Any]], sessions: dict[str, int], queue: dict[str, int],
                 today_cost: float | None = None) -> list[str]:
    """CC18: the stamp; what needs the owner (exactly the Needs you items, by kind); the sessions; the work queue.
    A count of zero says nothing."""
    k = {kind: sum(it["kind"] == kind for it in items)
         for kind in ("verify", "restart plan", "deploy request", "stale request", "waiting", "held", "blocked",
                      "decision", "memory")}
    needs = _counted([(k["verify"], "verify to run", "verify to run"),
                      (k["restart plan"], "restart plan", "restart plans"),
                      (k["deploy request"], "deploy request", "deploy requests"), (k["waiting"], "waiting", "waiting"),
                      (k["held"], "held", "held"), (k["blocked"], "blocked", "blocked"),
                      (k["decision"], "decision", "decisions"), (k["stale request"], "stale request", "stale requests"),
                      (k["memory"], "MEMORY.md over cap", "MEMORY.md over cap")])
    live = _counted([(sessions["live"], "live", "live"), (sessions["working"], "working", "working"),
                     (sessions["idle"], "idle", "idle"), (sessions["no_prompt"], "without a prompt", "without a prompt")])
    work = _counted([(queue["running"], "running", "running"), (queue["stalled"], "stalled", "stalled"),
                     (queue["parked"], "parked", "parked"), (queue["proofs_owed"], "proof owed", "proofs owed"),
                     (queue["startable"], "startable", "startable")])
    stamp = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d %H:%M")
    today = f" · today ${today_cost:,.0f}" if isinstance(today_cost, (int, float)) else ""  # CC24, from the cache
    return [f"Command center · {stamp}", f"Needs you: {needs}" if needs else "Nothing needs you",
            f"Sessions: {live or 'none live'}{today}", f"Work queue: {work or 'empty'}"]


def _top_rows(view: View, module: str | None = None) -> dict[str, Any]:
    import prompt_plan as pp
    import prompt_requests as pq

    # a request for a deployed prompt still lifts it here (CC16; `top_prompts` drops one answered OK): only the
    # Needs you count leaves stale requests out (CC18 Do 5)
    return pp.top_prompts(view, [r for r in pq.load() if r.get("state") not in pq.CLOSED], owner_only_ask, module)


def top_line(r: dict[str, Any], ref_w: int = 21) -> str:
    ref = r["module"] + "/" + (r["id"] or r["name"])
    head = f"{r['rank']:>3}  {fit(ref, ref_w - 1):<{ref_w}}{pc.MARKS.get(r['status'], '?')} {r['status']:<10}"
    return head + f"{fit(r['title'] or r['name'], 36):<37}" + fit(r["why"], max(30, WIDTH - 2 - len(head) - 37))


def stalled_action(view: View, p: pc.Prompt, on_branch: bool = False) -> str:
    """CC18 Do 7: what a session does with a stalled row."""
    ref = ref_of(p)
    wt = next((str(r["worktree"]) for r in view.runs_of(p) if r.get("worktree")), None)
    if on_branch:
        # only a linked worktree (its .git is a file) is ever named: a session that worked in the live tree records
        # that tree, and `park` must never be pointed at it (live 11-06: "park /opt/neurogenserver --archive")
        linked = wt if wt and os.path.isfile(os.path.join(wt, ".git")) else None
        return f"land it (merge --no-ff) or park {linked or '<worktree>'} --archive"
    work = prompt_work(view, p, wt)
    held = [w for w in work if w["ahead"] is None or w["edits"] is None or w["ahead"] or w["edits"]]
    if not held and not pc.commits_of(p.meta):
        return f"set {ref} pending"
    # CC33: never `pending` over work (live 11-13: AE1 had 7 edits, HF20 a branch 3 ahead); name what is there
    linked = next((w["path"] for w in held if w["path"] and os.path.isfile(os.path.join(w["path"], ".git"))), None)
    act = f"claim {ref} --session <yours> to resume, or " + (f"park {linked} --archive" if linked
                                                             else f"set {ref} on-branch")
    return act + "".join(f" · {_work_text(w)}" for w in held)


def _work_text(w: dict[str, Any]) -> str:
    if w["ahead"] is None or w["edits"] is None:
        return f"{w['name']} commits: unreadable ⚠"
    bits = ([f"+{w['ahead']}"] if w["ahead"] else []) + (
        [f"{w['edits']} edit{'s' if w['edits'] != 1 else ''}"] if w["edits"] else [])
    return f"{w['name']} " + ", ".join(bits)


def _repo_trees(view: View) -> list[tuple[str, list[dict[str, Any]], list[str]]]:
    """(repo, worktrees, branch names) of the prompts repo and each ``prompts.repos`` entry, read once per view."""
    import prompt_cleanup as pcl

    got = getattr(view, "_cc33_trees", None)
    if got is None:
        got = []
        repos = [str(view.spec["repo"])] + [str(r["path"]) for r in view.spec.get("repos") or [] if r.get("path")]
        for repo in dict.fromkeys(repos):
            if not os.path.isdir(repo):
                continue
            refs = pcl.git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").stdout.split()
            got.append((repo, pcl.worktrees(repo), refs))
        view._cc33_trees = got
    return got


def prompt_work(view: View, p: pc.Prompt, recorded: str | None = None) -> list[dict[str, Any]]:
    """CC33 Do 2: the prompt's worktrees and branches in every configured repo, found by name (``<module>-<id>-*``),
    frontmatter ``branch``/``worktree`` or the worktree its session recorded, each with what it holds
    (``prompt_cleanup.tree_work``: ``ahead``, ``edits``; None = git could not answer)."""
    import prompt_cleanup as pcl

    main = str(view.spec.get("main_branch") or "main")
    pid, fm_branch, fm_wt = str(p.id or p.name), p.meta.get("branch"), p.meta.get("worktree")
    out = []
    for repo, trees, refs in _repo_trees(view):
        on_tree = set()
        for wt in trees:
            if wt.get("branch"):
                on_tree.add(wt["branch"])
            if wt.get("main"):
                continue
            if not (pcl.is_prompts_tree(wt, p.module, pid, fm_branch, fm_wt)
                    or (recorded and wt["path"].rstrip("/") == recorded.rstrip("/"))):
                continue
            out.append({"path": wt["path"], "name": wt.get("branch") or os.path.basename(wt["path"]),
                        **pcl.tree_work(repo, wt, main)})
        for b in refs:
            if b in on_tree or b == main or not pcl.is_prompts_tree({"path": "", "branch": b}, p.module, pid, fm_branch):
                continue
            count = pcl.git(repo, "rev-list", "--count", f"{main}..{b}")
            out.append({"path": None, "name": b, "edits": 0,
                        "ahead": int(count.stdout) if count.returncode == 0 and count.stdout.strip().isdigit() else None})
    return out


def next_flag(p: pc.Prompt) -> str:
    """The Next up tail: ⚑ for what the owner must answer, ``waits on …`` for a dependency note (CC18 Do 3)."""
    ask = owner_ask(p)
    if not ask:
        return ""
    kind = ask_kind(ask)
    if kind == "dependency":
        return f"⚑ {ask}" if ask.lower().startswith("waits on") else f"⚑ waits on: {ask}"
    return f"⚑ proof: {ask}" if kind == "proof" else f"⚑ needs owner: {ask}"


def view_sections(view: View) -> dict[str, Any]:
    """CC19 Do 1: every section of the view, built once. ``render_terminal``, ``render_json`` and ``render_html``
    only format it, so the three never drift."""
    rows = session_rows(view)
    items = needs_you(view, rows)
    queue = work_queue(view)
    counts = session_counts(rows)
    rep = disk_report(view)
    usage = usage_view(view)
    for r in rows:  # CC24: context, model and cost today, as the refresher measured them
        r["usage"] = ((usage or {}).get("sessions") or {}).get(r["sid"])
    today_cost = ((usage or {}).get("summary") or {}).get("today_cost")
    mods = view.modules
    stalled = [{"module": m["module"], "prompt": p, "tail": _last_run(view.runs_of(p), p), "on_branch": False}
               for m in mods for p in m["stalled"]]
    stalled += [{"module": mod, "prompt": p, "tail": f"on-branch {secs // 86400}d, land or park · tip {tip}",
                 "on_branch": True} for mod, p, tip, secs in stale_branches(view)]
    for s in stalled:
        s["action"] = stalled_action(view, s["prompt"], s["on_branch"])
    top = _top_rows(view)
    nxt = sorted(((m, owner_only_ask(m["next"])) for m in mods if m["next"]), key=lambda mo: bool(mo[1]))
    groups, total = parked_disk(rep) if rep else ([], 0)
    open_mods = [m for m in mods if m["finished"] < m["total"] or m["running"] or m.get("active")]
    hyg = usage["hygiene"] if usage else []
    return {
        "header": {"lines": header_lines(view, items, counts, queue, today_cost), "deploy": deploy_line(view),
                   "plan": usage["line"] if usage else None,
                   "disk": disk_header(rep, view.now, hyg) if rep else ("Disk · " + " · ".join(hyg) if hyg else None),
                   "morning": morning_header(view)},
        "needs_you": items,
        "proof_total": proof_total(open_requests(view)),
        "sessions": rows,
        "session_counts": counts,
        "work_queue": {
            "counts": queue, "stalled": stalled, "top": top["top"][:5], "top_total": top["total"],
            "next": [{"module": m["module"], "prompt": m["next"], "flag": next_flag(m["next"])} for m, _ in nxt],
            "parked": [{"module": mod, "prompt": p, "tip": tip, "age_s": secs} for mod, p, tip, secs in parked(view)],
            "proofs_owed": queue["proofs_owed"], "owed": owed_rows(view),
            "disk": {"groups": groups, "total": total}},
        "modules": {"open": open_mods, "finished": [m for m in mods if m not in open_mods]},
        "disk_report": rep,
        "usage": usage,
    }


def owed_rows(view: View) -> list[dict[str, Any]]:
    """CC26 Do 2: each deployed prompt with ``proof_owed`` (its holder was gone at deploy), oldest first, age in days."""
    import prompt_plan as pp

    rows = []
    for p in view.prompts:
        at = pc._parse_iso(p.meta.get("proof_owed"))
        if p.status == "deployed" and at is not None:
            rows.append({"module": p.module, "prompt": p.id or p.name, "days": max(0, int((view.now - at) // 86400)),
                         "proof": pp.proof_row(p)["proof"] or "(no proof: line)", "at": at})
    return sorted(rows, key=lambda r: r["at"])


def work_queue_lines(s: dict[str, Any], mod_w: int, ref_w: int) -> list[str]:
    """The Work queue: Stalled (each with its action), Top 5, Next up, Parked, Proofs owed, Parked GB."""
    q = s["work_queue"]
    blocks: list[list[str]] = []
    if q["stalled"]:
        blocks.append([f"  Stalled ({len(q['stalled'])}): running with its session gone, or on-branch 3 d+ with none"]
                      + [x for r in q["stalled"]
                         for x in ("  " + _row(r["module"], r["prompt"], r["tail"], mod_w), f"         → {r['action']}")])
    if q["top"]:
        blocks.append([f"  Top 5 of {q['top_total']} open prompts (`/cc-top` for more)"]
                      + ["  " + top_line(r, ref_w) for r in q["top"]])
    if q["next"]:
        blocks.append([f"  Next up ({q['counts']['startable']} startable; `next` says why the rest wait)"]
                      + ["  " + _row(r["module"], r["prompt"], r["flag"], mod_w) for r in q["next"]])
    if q["parked"]:
        blocks.append(["  Parked (on-branch, no live session, unmoved 24 h+)"]
                      + ["  " + _row(r["module"], r["prompt"], f"tip {r['tip']} · {age(r['age_s'])}", mod_w)
                         for r in q["parked"]])
    if q["proofs_owed"]:
        n = q["proofs_owed"]
        blocks.append([f"  Proofs owed: {n} deployed prompt{'s' if n != 1 else ''} (`proofs`)"]
                      + [f"    {r['module']}/{r['prompt']} · {r['days']} d · no live session · owes: {fit(r['proof'], 90)}"
                         for r in q.get("owed") or []])
    groups, total = q["disk"]["groups"], q["disk"]["total"]
    if groups:
        block = [f"  Parked, {total / 1e9:.1f} GB (worktrees with unmerged commits, untouched {PARKED_DISK_DAYS} d+; "
                 "`park <path> --archive` = patch file, then remove)"]
        for prompt, rows in groups:
            block.append(f"    {os.path.basename(prompt) if prompt else '(no prompt names it)'}")
            block += [f"      {r['age_days']:>5.0f} d  {(r['size'] or 0) / 1e9:5.2f} GB  {r['path']}"
                      + (f" ({r['branch']}, {r['unmerged']} unmerged)" if r.get("branch") else f" ({r['unmerged']} unmerged)")
                      for r in rows]
        blocks.append(block)
    out: list[str] = []
    for i, block in enumerate(blocks):
        out += ([""] if i else []) + block
    return out


def render_terminal(view: View) -> str:
    s = view_sections(view)
    mod_w, ref_w = col_widths(view)
    lines = list(s["header"]["lines"])
    lines += [x for x in (s["header"]["deploy"], s["header"]["plan"], s["header"]["disk"], s["header"].get("morning")) if x]
    lines += needs_you_lines(s["needs_you"], ref_w, s["proof_total"])
    if s["sessions"]:
        lines += ["", "Sessions"] + [session_line(r) for r in s["sessions"]]
    queue_lines = work_queue_lines(s, mod_w, ref_w)
    if queue_lines:
        lines += ["", "Work queue"] + queue_lines
    closed = s["modules"]["finished"]
    lines += ["", "Modules"] + [module_line(m, mod_w) for m in s["modules"]["open"]]
    if closed:
        lines.append("Finished: " + " · ".join(f"{m['module']} {m['total']}" for m in closed))
    if not view.modules:
        lines.append("(no prompts found; check the prompts block of the tracker config)")
    return wrap_text("\n".join(lines))


PARKED_DISK_DAYS = 7
DISK_WARN = {"/": 85, "/tmp": 90}


def disk_report(view: View) -> dict[str, Any] | None:
    """CC14 Do 2: the nightly report cleanup_dev_copies.py writes (``prompts.disk_report``), or None."""
    path = view.spec.get("disk_report")
    if not path:
        return None
    try:
        with open(str(path)) as f:
            rep = json.load(f)
    except (OSError, ValueError):
        return None
    return rep if isinstance(rep, dict) else None


def usage_view(view: View) -> dict[str, Any] | None:
    """CC23: the plan-room line and the hygiene parts from the usage cache (``prompts.usage``), or None without the
    key. Reads the cache only: ccusage and the size walk run in ``usage_cache.py refresh`` (cron)."""
    import usage_cache as uc

    ucfg = view.spec.get("usage")
    if not isinstance(ucfg, dict):
        return None
    cache = uc.load(str(ucfg.get("cache") or uc.DEFAULT_CACHE))
    try:
        out = {"line": uc.plan_line(cache, ucfg, view.now), "hygiene": uc.hygiene_parts(cache, ucfg),
               "summary": uc.summary(cache, ucfg, view.now)}
    except (TypeError, ValueError, AttributeError):  # a bad config value or a hand-edited cache never breaks /cc
        return {"line": "Plan week: unreadable usage cache or prompts.usage config ⚠", "hygiene": [], "summary": None}
    out["sessions"] = session_usage_rows(cache, view.now)
    if ucfg.get("digest"):  # CC25: the hourly digest, for the --html card only
        d = uc.load(str(ucfg["digest"]))
        if d:
            out["digest"] = d
            out["digest_text"] = str(uc.digest_text_path(str(ucfg["digest"])))
    return out


def session_usage_rows(cache: dict[str, Any] | None, now: float) -> dict[str, dict[str, Any]]:
    """CC24: the cache's per-session rows, flat (``ctx``, ``model``, ``cost_today``, ``code_edits``). A cache from
    another day keeps the context and model but drops the cost, which was yesterday's."""
    rows = (cache or {}).get("sessions")
    if not isinstance(rows, dict):
        return {}
    same_day = (cache or {}).get("today") == datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    out = {}
    for sid, s in rows.items():
        if not isinstance(s, dict):
            continue
        last = s.get("last") if isinstance(s.get("last"), dict) else {}
        out[str(sid)] = {"ctx": last.get("ctx"), "model": last.get("model"),
                         "cost_today": s.get("cost_today") if same_day else None,
                         "code_edits": list(s.get("code_edits") or [])}
    return out


def disk_header(rep: dict[str, Any], now: float, extra: list[str] | None = None) -> str:
    """``Disk · / 74% · /tmp 96% ⚠ · report 04:30`` (⚠ at / >= 85 %, /tmp >= 90 %; a report older than 36 h says so),
    then CC23's hygiene parts (MEMORY.md, ~/.claude/projects) from the usage cache."""
    parts = []
    for mount, warn in DISK_WARN.items():
        d = (rep.get("df") or {}).get(mount)
        if d:
            parts.append(f"{mount} {d['pct']:.0f}%" + (" ⚠" if d["pct"] >= warn else ""))
    when = pc._parse_iso(str(rep.get("generated") or ""))
    stamp = datetime.fromtimestamp(when).strftime("%m-%d %H:%M") if when else "?"
    stale = " (stale: the 04:30 clean-up did not run)" if when and now - when > 36 * 3600 else ""
    return "Disk · " + " · ".join(parts) + f" · report {stamp}{stale}" + "".join(f" · {x}" for x in extra or [])


def parked_disk(rep: dict[str, Any]) -> tuple[list[tuple[str | None, list[dict[str, Any]]]], int]:
    """Worktrees with unmerged commits untouched for PARKED_DISK_DAYS+, by prompt; groups and rows oldest first."""
    rows = [r for r in rep.get("kept") or [] if r.get("kind") == "worktree" and (r.get("unmerged") or 0) > 0
            and (r.get("age_days") or 0) >= PARKED_DISK_DAYS]
    by: dict[str | None, list[dict[str, Any]]] = {}
    for r in sorted(rows, key=lambda r: -(r.get("age_days") or 0)):
        by.setdefault(r.get("prompt"), []).append(r)
    groups = sorted(by.items(), key=lambda kv: -(kv[1][0].get("age_days") or 0))
    return groups, sum(r.get("size") or 0 for r in rows)


def deploy_line(view: View) -> str | None:
    """``Deploy: OK | WAIT (<first reason>) · last deploy <age>`` from the cheap checks only (freeze file, locks,
    merge state, memory): the view runs no psql and no systemctl. None without a unit map."""
    import prompt_deploy as pd
    import prompt_ready as pr
    import prompt_run as prun

    try:
        umap = pd.load_map(view.spec)
    except (OSError, ValueError):
        return None
    if umap is None:
        return None
    checks = pr.cheap(umap, str(view.spec["repo"]))
    ok, waits = pr.verdict(checks)
    last = prun.last_deploy()
    q = next((c for c in checks if c["name"] == "sandbox lock" and c.get("path")), None)
    queue = (f" · sandbox lock held by {(q.get('holder') or {}).get('prompt') or 'another process'}, "
             f"{len(q.get('waiters') or [])} queued" if q else "")
    return ("Deploy: OK" if ok else f"Deploy: WAIT ({waits[0]})") + queue + (
        f" · last deploy {age(view.now - last)} ago" if last else " · last deploy never")


def owner_ask(p: pc.Prompt) -> str:
    """What the prompt waits on the owner for, or "" when it needs nothing (``no``, empty, absent)."""
    v = meta_str(p, "needs_owner").strip()
    return "" if v.lower() in ("", "no", "none", "false", "-", "—") else v


# CC18 Do 3: what a ``needs_owner`` text asks for. A question, a named decision, an owner action ("by you", "your
# own") or any other "<x> OK" is a decision, checked first: "1 question + deploy OK" still needs the owner after the
# deploy. Anything no rule names is a decision too (the safe default: it stays in front of the owner).
_DECISION = re.compile(r"\?|\bdecisions?\b|\bquestions?\b|\bwhich\b|\bsign-?off\b|\bby you\b|\byour own\b"
                       r"|\b(?!deploy\b|restart\b)\w+ OK\b", re.IGNORECASE)
_DEPLOY_OK = re.compile(r"\b(?:deploy|restart)\s+OK\b|\bOK\b[^.;]{0,40}\b(?:restart|deploy)\b", re.IGNORECASE)
_DEPENDENCY = re.compile(r"\bwaits?\s+on\b|\bafter\b[^.;]{0,60}\blands?\b|\bdeployed first\b"
                         r"|\bonce\b[^.;]{0,60}\bis done\b", re.IGNORECASE)
_PROOF = re.compile(r"\bproofs?\b|\bprov(?:e|en|ing)\b", re.IGNORECASE)
ASK_KINDS = ("decision", "deploy-ok", "dependency", "proof")


def ask_kind(text: str) -> str:
    """``decision`` | ``deploy-ok`` | ``dependency`` | ``proof`` (only a decision or a deploy OK is the owner's)."""
    if _DECISION.search(text):
        return "decision"
    if _DEPLOY_OK.search(text):
        return "deploy-ok"
    if _DEPENDENCY.search(text):
        return "dependency"
    return "proof" if _PROOF.search(text) else "decision"


def owner_only_ask(p: pc.Prompt) -> str:
    """``owner_ask`` without the dependency and proof notes (those are session work, not the owner's)."""
    ask = owner_ask(p)
    return ask if ask and ask_kind(ask) in ("decision", "deploy-ok") else ""


def _last_run(runs: list[dict[str, Any]], p: pc.Prompt) -> str:
    if runs:
        r = runs[0]
        return f"{r['sid8']}  {r['state']} {age(r['age_s'])} ago"
    return f"{str(p.meta.get('session_id') or '')[:8]}  no tracker file"


def render_module(view: View, modules: list[dict[str, Any]], show_all: bool) -> str:
    out = []
    mod_w = col_widths(view)[0]
    for m in modules:
        out += [module_line(m, mod_w), ""]
        out.append(" ".join(name.ljust(w) for name, w in COLUMNS).rstrip())
        for p, status in m["prompts"]:
            if status in pc.NOT_COUNTED and not show_all:
                continue
            issues = ", ".join(str(n) for n in pi.issues_of(p.meta))
            cells = [p.order or "", p.id or "", status + progress_tail(p).replace("  ", " "), run_cell(view.runs_of(p)),
                     meta_str(p, "updated")[:10], issues, p.title or p.name]
            out.append(" ".join(fit(c, w).ljust(w) for c, (_, w) in zip(cells, COLUMNS)).rstrip())
            wide = issues if len(issues) > dict(COLUMNS)["issue"] else ""  # two issues: whole on the second line
            more = [f"{label}{fit(text, 110)}" for label, text in (("⚑ owner: ", owner_ask(p)), ("commits: ", commit_cell(p)),
                                                                  ("notes: ", meta_str(p, "notes")), ("issues: ", wide)) if text]
            if more:
                out.append("      " + " · ".join(more))
        out.append("")
    return wrap_text("\n".join(out).rstrip()) + "\n"


def render_json(view: View, with_prompts: bool = False) -> str:
    mods = view.modules
    s = view_sections(view)

    live = pc.live_session_ids(view.sessions, view.now)

    def brief(p: pc.Prompt) -> dict[str, Any]:
        sid = p.meta.get("session_id")
        return {"module": p.module, "id": p.id, "name": p.name, "rel": p.rel, "session_id": sid,
                "session_live": bool(sid) and str(sid) in live, "updated": p.meta.get("updated"),
                "progress": p.meta.get("progress")}

    data = {
        "now": datetime.fromtimestamp(view.now).astimezone().isoformat(timespec="seconds"),
        "modules": [{"module": m["module"], "total": m["total"], "finished": m["finished"], "counts": m["counts"],
                     "next": m["next"].id if m["next"] else None} for m in mods],
        "running": [{**brief(p), "session": r["sid8"] if r else None, "state": r["state"] if r else None,
                     "age_s": r["age_s"] if r else None} for m in mods for p, r in m["running"]],
        "stalled": [brief(p) for m in mods for p in m["stalled"]],
        "blocked": [{**brief(p), "needs_owner": meta_str(p, "needs_owner")} for m in mods for p in m["blocked"]],
        "sessions": s["sessions"],
        "parked": [{**brief(r["prompt"]), "tip": r["tip"], "age_s": r["age_s"]} for r in s["work_queue"]["parked"]],
        "stale_branches": [{**brief(p), "tip": tip, "age_s": secs} for _, p, tip, secs in stale_branches(view)],
    }
    data["session_counts"] = s["session_counts"]
    data["needs_you"] = s["needs_you"]  # CC18: new keys only; every CC17 key above stays
    data["work_queue"] = s["work_queue"]["counts"]
    rep = s["disk_report"]
    if rep:
        groups, total = s["work_queue"]["disk"]["groups"], s["work_queue"]["disk"]["total"]
        data["disk"] = {"df": rep.get("df"), "generated": rep.get("generated"), "parked_bytes": total,
                        "parked": [r for _, rows in groups for r in rows]}
    if s["usage"] and s["usage"]["summary"]:
        data["usage"] = s["usage"]["summary"]  # CC23
    if with_prompts:
        data["prompts"] = [{"module": p.module, "id": p.id, "name": p.name, "rel": p.rel, "title": p.title,
                            "status": p.status, "effective": view.status_of(p), "legacy": bool(p.legacy),
                            "meta": p.meta} for p in view.prompts]
    return json.dumps(data, indent=1, default=str)


# --- markdown: module README tables + the root board ---------------------------------------------------


def replace_between_markers(text: str, block: str) -> str | None:
    """The text with everything between the markers replaced, or None when the markers are missing."""
    a, b = text.find(BEGIN), text.find(END)
    if a == -1 or b == -1 or b < a:
        return None
    return text[: a + len(BEGIN)] + "\n" + block.rstrip("\n") + "\n" + text[b:]


def render_module_table(view: View, m: dict[str, Any]) -> str:
    rows = [TABLE_HEADER.rstrip("\n")]
    for p, status in m["prompts"]:
        runs = view.runs_of(p)
        live = [r for r in runs if r.get("live")]
        st = f"{pc.MARKS.get(status, '')} {status}".strip()
        if status in ("running", "stalled"):
            who = live[0]["sid8"] if live else str(p.meta.get("session_id") or (runs[0]["sid8"] if runs else ""))[:8]
            st += f" ({who})" if who else ""
        st += progress_tail(p).replace("  ", " ")
        commit = commit_cell(p)
        cells = [p.order or "", f"`{p.name}`", st, meta_str(p, "needs_owner"), f"`{commit}`" if commit else "",
                 ", ".join(f"#{n}" for n in pi.issues_of(p.meta)), meta_str(p, "updated")[:10], _cell(meta_str(p, "notes") + (" · todo: confirm" if p.meta.get("todo") else ""))]
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows) + "\n"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip(" ·")


def module_readme(view: View, module: str) -> Path | None:
    folder = pc.module_folder(view.spec, module)
    if folder is None:
        return None
    for path in sorted(folder.iterdir()):
        if pc.INDEX_NAME.match(path.name) and path.is_file():
            return path
    return None


def render_board(view: View) -> str:
    stamp = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d %H:%M")
    lines = [f"Updated {stamp} by `command_center.py --board`. Status marks: " +
             " ".join(f"{pc.MARKS[s]} {s}" for s in ("pending", "running", "on-branch", "on-main", "deployed", "done", "blocked")) + ".",
             "", BOARD_HEADER.rstrip("\n")]
    board_dir = (Path(str(view.spec["repo"])) / str(view.spec.get("board") or "")).parent
    for m in view.modules:
        readme = module_readme(view, m["module"])
        name = m["module"]
        if readme:
            try:
                name = f"[{m['module']}]({os.path.relpath(readme, board_dir)})"
            except ValueError:
                pass
        pct = int(round(100 * m["finished"] / m["total"])) if m["total"] else 0
        bar = "█" * (pct // 20) + "░" * (5 - pct // 20)
        running = ", ".join(f"{r['sid8']} {p.id or p.name}" if r else (p.id or p.name) for p, r in m["running"])
        stalled = ", ".join(f"⚠ {p.id or p.name}" for p in m["stalled"])
        blocked = ", ".join(p.id or p.name for p in m["blocked"])
        cells = [name, f"{m['finished']}/{m['total']}", f"{bar} {pct}%", " · ".join(x for x in (running, stalled) if x),
                 str(m["counts"].get("pending", 0)) + (f" (next {m['next'].id})" if m["next"] and m["next"].id else ""), blocked]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def write_if_changed(path: Path, text: str) -> bool:
    try:
        if path.read_text() == text:
            return False
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
    return True


def regenerate(view: View, modules: list[str] | None = None) -> tuple[list[Path], list[str]]:
    """Rewrite the status block of each module README (and the board). Returns (changed paths, notes)."""
    changed, notes = [], []
    for m in view.modules:
        if modules and m["module"] not in modules:
            continue
        readme = module_readme(view, m["module"])
        if not readme:
            continue
        new = replace_between_markers(readme.read_text(), render_module_table(view, m))
        if new is None:
            notes.append(f"{readme.name}: no status markers ({BEGIN} … {END}); left alone")
        elif write_if_changed(readme, new):
            changed.append(readme)
    board = view.spec.get("board")
    if board:
        path = Path(str(view.spec["repo"])) / str(board)
        if path.is_file():
            new = replace_between_markers(path.read_text(), render_board(view))
            if new is None:
                notes.append(f"{path.name}: no status markers; left alone")
            elif write_if_changed(path, new):
                changed.append(path)
        else:
            notes.append(f"{board}: missing (create it with the markers to get the board)")
    sb, note = refresh_status_board(view)
    changed += [sb] if sb else []
    notes += [note] if note else []
    return changed, notes


# --- html ----------------------------------------------------------------------------------------------

_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1b1f24;--muted:#6b7280;--line:#e5e7eb;--bar:#e5e7eb;
--done:#15803d;--deployed:#ca8a04;--onmain:#2563eb;--onbranch:#7c3aed;--running:#0891b2;--pending:#9ca3af;--blocked:#dc2626;--stalled:#ea580c}
@media(prefers-color-scheme:dark){:root{--bg:#0f1115;--card:#171a21;--ink:#e6e8ec;--muted:#9aa3b2;--line:#2a2f3a;--bar:#2a2f3a}}
*{box-sizing:border-box}body{margin:0;padding:16px;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,sans-serif}
h1{font-size:20px;margin:0 0 4px}.sub{color:var(--muted);margin:0 0 16px}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(320px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
.card h2{font-size:16px;margin:0 0 6px;display:flex;justify-content:space-between}.card h2 small{color:var(--muted);font-weight:400}
.progress{height:8px;background:var(--bar);border-radius:4px;overflow:hidden;margin:6px 0 10px}.progress i{display:block;height:100%;background:var(--done)}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{text-align:left;padding:3px 6px;border-top:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:500;border-top:0}.s{white-space:nowrap;font-weight:600}
.s-done{color:var(--done)}.s-deployed{color:var(--deployed)}.s-on-main{color:var(--onmain)}.s-on-branch{color:var(--onbranch)}
.s-running{color:var(--running)}.s-pending{color:var(--pending)}.s-blocked{color:var(--blocked)}.s-stalled{color:var(--stalled)}
.s-skipped,.s-superseded{color:var(--muted);text-decoration:line-through}.muted{color:var(--muted)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 16px}.chip{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:3px 10px;font-size:13px}
.chip.warn{border-color:var(--blocked)}.wide{grid-column:1/-1}.card h3{font-size:14px;margin:10px 0 4px}
ol.ny{margin:0;padding-left:28px}ol.ny li{margin:0 0 8px}.kind{font-weight:600}.kind-decision{color:var(--onbranch)}
.kind-blocked,.kind-held{color:var(--blocked)}.kind-waiting{color:var(--running)}.kind-deploy-request{color:var(--deployed)}
code{font:12px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;overflow-wrap:anywhere}code.act{display:block;margin-top:2px;padding:3px 6px;background:var(--bg);border-radius:6px}
.tablewrap{overflow-x:auto}
@media(max-width:520px){body{padding:12px}.grid{grid-template-columns:1fr}td,th{padding:3px 4px}}
"""


HTML_REFRESH_S = 120  # CC19 Do 4: the open page reloads itself this often


def _h_prompt(p: pc.Prompt, module: str | None = None) -> str:
    e = html.escape
    return (f"{e(module) + ' ' if module else ''}<b>{e(p.id or '')}</b> {e(p.title or p.name)}")


def usage_card(usage: dict[str, Any] | None) -> str:
    """CC25: "Usage this week" from the hourly digest (``prompts.usage.digest``), with a link to its full text;
    "" without a digest. A hand-edited digest that does not format is left out, never breaks the page."""
    d = (usage or {}).get("digest")
    if not isinstance(d, dict):
        return ""
    e = html.escape
    try:
        rows = [("calls", f"{d['calls']:,}"),
                ("context per call", f"avg {d['avg_context'] / 1e3:.0f}k · largest {d['max_context'] / 1e3:.0f}k"),
                ("calls over 300k / 400k", f"{d['pct_calls_over_300k']:.1f}% / {d['pct_calls_over_400k']:.1f}%"),
                ("sessions past 300k", f"{d['sessions_past_300k']} of {d['sessions']}"),
                ("helper-agent share of cache reads", f"{d['helper_share_of_cache_reads']:.0f}%")]
        if d.get("cost") is not None:
            rows.append(("cost", f"${d['cost']:,.0f} ≈ {d['plan_pct']:.0f}% of the plan week"))
            if d.get("dollars_per_1m_output") is not None:
                rows.append(("$ per 1M output", f"${d['dollars_per_1m_output']:,.0f}"))
            rows += [(m, f"${c:,.2f}") for m, c in (d.get("cost_by_model") or {}).items()]
        else:
            rows.append(("cost", "not in the usage cache"))
        sub = f"week of {d['week_start']} · as of {d['generated']}"
    except (KeyError, TypeError, ValueError, AttributeError):
        return ""
    link = usage.get("digest_text")
    more = f"<p><a href='file://{e(link)}'>full text</a> <code>{e(link)}</code></p>" if link else ""
    return _h_card("Usage this week", _h_table([f"<tr><td>{e(k)}</td><td>{e(v)}</td></tr>" for k, v in rows]) + more, sub)


def _h_card(title: str, body: str, sub: str = "", cls: str = "") -> str:
    small = f" <small>{html.escape(sub)}</small>" if sub else ""
    return f"<section class='card{(' ' + cls) if cls else ''}'><h2>{html.escape(title)}{small}</h2>{body}</section>"


def _h_table(rows: list[str]) -> str:
    return "<div class=tablewrap><table>" + "".join(rows) + "</table></div>"


def render_html(view: View) -> str:
    """CC19 Do 2: the page at parity with /cc, from the same ``view_sections``: chips, Needs you (numbered, each action
    in <code>), Sessions, Work queue, modules last (finished ones in one card). No external asset."""
    e = html.escape
    s = view_sections(view)
    hdr = s["header"]
    stamp = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d %H:%M")
    chip_lines = hdr["lines"][1:] + [x for x in (hdr["deploy"], hdr["plan"], hdr["disk"], hdr.get("morning")) if x]
    chips = "".join(f"<span class='chip{' warn' if ('WAIT' in x or '⚠' in x) else ''}'>{e(x)}</span>" for x in chip_lines)
    cards: list[str] = []

    items, lis, shown, hidden = s["needs_you"], [], 0, 0
    for n, it in enumerate(items, 1):
        if it["kind"] == "decision":
            shown += 1
            if shown > DECISIONS_SHOWN:
                hidden += 1
                continue
        lis.append(f"<li value={n} data-ref='{e(it['ref'])}'><span class='kind kind-{e(it['kind'].replace(' ', '-'))}'>"
                   f"{e(item_label(it))}</span> <b>{e(it['ref'])}</b> <span class=muted>{e(it['detail'])}</span>"
                   f"<code class=act>{e(it['action'])}</code>"
                   + "".join(f"<div class=muted>proof: {e(x)}</div>" for x in it.get("proofs") or []) + "</li>")
    more = (f"<p class=muted>+ {hidden} more decision{'s' if hidden != 1 else ''}: <code>inbox</code> lists every one</p>"
            if hidden else "")
    body = f"<ol class=ny>{''.join(lis)}</ol>{more}" if lis else "<p class=muted>Nothing needs you.</p>"
    total = f"<p class=muted>{e(s['proof_total'])}</p>" if s["proof_total"] else ""
    cards.append(f"<section class='card needs wide'><h2>Needs you <small>{len(items)}</small></h2>{total}{body}</section>")

    if s["sessions"]:
        cards.append(_h_card("Sessions", _h_table([
            f"<tr><td><code>{e(r['sid8'])}</code></td><td class=s>{e(r['state'])} {e(age(r['age_s']))}</td>"
            f"<td>{e(session_what(r))}</td><td>{e(' · '.join(usage_parts(r.get('usage'))))}</td>"
            f"<td>{e(r.get('waiting_on') or (doing(r) if r['state'] == 'WAITING ON YOU' else ''))}</td>"
            f"<td>{e(r.get('branch') or '')}</td><td><code>{e(str(r.get('last_commit') or '').split(' ')[0])}</code></td></tr>"
            for r in s["sessions"]]), "waiting on you first", "wide"))

    q, parts = s["work_queue"], []
    if q["stalled"]:
        parts.append(f"<h3>Stalled ({len(q['stalled'])})</h3><p class=muted>running with its session gone, or on-branch "
                     "3 d+ with none</p>" + _h_table([
                         f"<tr><td>{_h_prompt(r['prompt'], r['module'])}<br><span class=muted>{e(r['tail'])}</span>"
                         f"<code class=act>{e(r['action'])}</code></td></tr>" for r in q["stalled"]]))
    if q["top"]:
        parts.append(f"<h3>Top 5 of {q['top_total']} open prompts</h3>" + _h_table([
            f"<tr><td class=muted>{r['rank']}</td><td>{e(r['module'])} <b>{e(r['id'] or r['name'])}</b> "
            f"{e(r['title'] or r['name'])}</td><td class='s s-{e(r['status'])}'>{e(pc.MARKS.get(r['status'], ''))} "
            f"{e(r['status'])}</td><td class=muted>{e(r['why'])}</td></tr>" for r in q["top"]]))
    if q["next"]:
        parts.append(f"<h3>Next up ({q['counts']['startable']} startable)</h3>" + _h_table([
            f"<tr><td>{_h_prompt(r['prompt'], r['module'])}</td><td>{e(r['flag'])}</td></tr>" for r in q["next"]]))
    if q["parked"]:
        parts.append("<h3>Parked</h3><p class=muted>on-branch, no live session, unmoved 24 h+</p>" + _h_table([
            f"<tr><td>{_h_prompt(r['prompt'], r['module'])}</td><td><code>{e(r['tip'])}</code></td>"
            f"<td>{e(age(r['age_s']))}</td></tr>" for r in q["parked"]]))
    if q["proofs_owed"]:
        n = q["proofs_owed"]
        parts.append(f"<h3>Proofs owed</h3><p>{n} deployed prompt{'s' if n != 1 else ''} (<code>proofs</code>)</p>"
                     + (_h_table([f"<tr><td>{e(r['module'])} <b>{e(r['prompt'])}</b></td><td>{r['days']} d</td>"
                                  f"<td>{e(r['proof'])}</td></tr>" for r in q.get("owed") or []])
                        if q.get("owed") else ""))
    if q["disk"]["groups"]:
        parts.append(f"<h3>Parked, {q['disk']['total'] / 1e9:.1f} GB</h3><p class=muted>worktrees with unmerged commits, "
                     f"untouched {PARKED_DISK_DAYS} d+; <code>park &lt;path&gt; --archive</code></p>" + _h_table([
                         f"<tr><td>{e(os.path.basename(prompt) if prompt else '(no prompt names it)')}</td>"
                         f"<td>{r['age_days']:.0f} d</td><td>{(r['size'] or 0) / 1e9:.2f} GB</td><td><code>{e(r['path'])}</code></td></tr>"
                         for prompt, rows in q["disk"]["groups"] for r in rows]))
    if parts:
        cards.append(_h_card("Work queue", "".join(parts), cls="wide"))

    card = usage_card(s["usage"])
    if card:
        cards.append(card)

    for m in s["modules"]["open"]:
        pct = int(round(100 * m["finished"] / m["total"])) if m["total"] else 0
        rows = []
        for p, status in m["prompts"]:
            if status in pc.NOT_COUNTED:
                continue
            who = run_cell(view.runs_of(p))
            if status == "stalled" and not who:
                who = str(p.meta.get("session_id") or "")[:8]
            rows.append(
                f"<tr><td class=muted>{e(p.order or '')}</td><td>{_h_prompt(p)}</td>"
                f"<td class='s s-{e(status)}'>{e(pc.MARKS.get(status, ''))} {e(status)}{e(progress_tail(p).replace('  ', ' '))}</td>"
                f"<td>{e(who)}</td><td>{e(owner_ask(p))}</td><td><code>{e(commit_cell(p))}</code></td></tr>")
        cards.append(
            f"<section class='card mod'><h2>{e(m['module'])} <small>{m['finished']}/{m['total']} done · {pct}%</small></h2>"
            f"<div class=progress role=progressbar aria-valuenow='{pct}' aria-valuemin=0 aria-valuemax=100><i style='width:{pct}%'></i></div>"
            f"<p class=muted>{e(module_line(m, 0)[len(m['module']):].split(' ', 1)[-1])}</p>"
            + (_h_table(["<tr><th>#</th><th>Prompt</th><th>Status</th><th>Session</th><th>Owner</th><th>Commit</th></tr>"] + rows)
               if rows else "") + "</section>")
    closed = s["modules"]["finished"]
    if closed:
        cards.append("<section class='card mod finished'><h2>Finished <small>"
                     f"{len(closed)} module{'s' if len(closed) != 1 else ''}</small></h2><p>"
                     + " · ".join(f"{e(m['module'])} {m['total']}" for m in closed) + "</p></section>")
    if not view.modules:
        cards.append("<p class=muted>(no prompts found; check the prompts block of the tracker config)</p>")
    return ("<!doctype html>\n<html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<meta http-equiv=refresh content={HTML_REFRESH_S}>"
            f"<title>Command center</title><style>{_CSS}</style></head><body>"
            f"<h1>Command center</h1><p class=sub>{e(stamp)} · {len(view.prompts)} prompts · {len(view.modules)} modules · "
            f"reloads every {HTML_REFRESH_S // 60} min · rewritten by <code>set</code>, <code>claim</code>, <code>hold</code>, "
            f"<code>request</code>, deploys and each session turn</p><div class=chips>{chips}</div>"
            f"<div class=grid>{''.join(cards)}</div></body></html>\n")



# --- set ------------------------------------------------------------------------------------------------


def find_prompt(view: View, ref: str) -> pc.Prompt:
    """By ``module/ID``, ``ID``, file name or path (CC35: absolute, repo-relative, or a path from before the prompt
    moved: ``_moved.json``, then its file name). Raises LookupError (unknown or ambiguous)."""
    ref = ref.strip().strip("`").strip("'\"")
    if ref.endswith(".md") and "/" in ref:
        repo = Path(str(view.spec["repo"]))
        rel = ref
        with contextlib.suppress(ValueError, OSError):
            rel = str(Path(ref).resolve().relative_to(repo.resolve())) if Path(ref).is_absolute() else ref
        rel = pc.moved_map(view.spec).get(rel, rel)
        hits = [p for p in view.prompts if p.rel == rel] or [p for p in view.prompts if p.name == Path(ref).name]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise LookupError(f"{ref!r} is ambiguous: " + ", ".join(p.rel for p in hits) + " (use module/ID)")
        raise LookupError(f"no prompt matches {ref!r} (use module/ID, the file name or its path)")
    module = None
    if "/" in ref and not ref.endswith(".md"):
        module, ref = ref.split("/", 1)
        module = pc._alias(module, view.spec.get("module_aliases") or {}) or module.lower()
    hits = [p for p in view.prompts if (p.name == ref or p.rel == ref or (p.id or "").lower() == ref.lower())
            and (module is None or p.module == module)]
    if not hits:
        raise LookupError(f"no prompt matches {ref!r} (use module/ID or the file name)")
    if len(hits) > 1:
        raise LookupError(f"{ref!r} is ambiguous: " + ", ".join(f"{p.module}/{p.id}" for p in hits) + " (use module/ID)")
    return hits[0]


# --- CC35: write first, then the tail ---------------------------------------------------------------------
# A write command writes and commits under held signals, prints ``written: …``, then runs each tail step bounded.
# What a killed or timed-out tail still owes (issue comments, stale requests, clean-up) is kept in
# ``<tracker>/cc-tails/<module>-<ID>.json``; the same command re-run finishes it and writes nothing new.

TAIL_SECONDS: dict[str, float] = {"comment": 30, "requests": 15, "cleanup": 120, "plan-room": 15, "verify-gap": 30,
                                  "page": 30}
KILL_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
_TAIL: dict[str, Any] = {"step": None, "what": None, "rerun": None}


class _StepTimeout(Exception):
    pass


def _main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


@contextlib.contextmanager
def signals_held(*sigs: int):
    """A kill (``timeout``'s SIGTERM, ^C) waits until the block is done: the frontmatter and its commit are never
    half made. Main thread only; elsewhere it holds nothing."""
    sigs = sigs or KILL_SIGNALS
    if not _main_thread():
        yield
        return
    old = signal.pthread_sigmask(signal.SIG_BLOCK, set(sigs))
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)


def rerun_line(args: argparse.Namespace) -> str | None:
    argv = getattr(args, "argv", None)
    return f"python3 {Path(__file__).resolve()} {shlex.join(argv)}" if argv is not None else None


def tail_start(what: str, rerun: str | None) -> None:
    """From here a kill says what was written and what it interrupted (call it while the signals are still held)."""
    _TAIL.update(what=what, rerun=rerun, step=None)
    if not _main_thread():
        return
    for s in KILL_SIGNALS:
        signal.signal(s, _on_kill)


def _on_kill(signum: int, frame: Any) -> None:
    step = _TAIL.get("step") or "the tail"
    print(f"killed during {step}: {_TAIL.get('what')} is written; rerun the same command to finish"
          + (f": {_TAIL['rerun']}" if _TAIL.get("rerun") else ""), flush=True)
    raise SystemExit(128 + signum)


def _bounded(fn: Any, seconds: float) -> Any:
    if not seconds or seconds <= 0 or not _main_thread():
        return fn()

    def on_alarm(signum: int, frame: Any) -> None:
        raise _StepTimeout()

    old = signal.signal(signal.SIGALRM, on_alarm)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return fn()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def tail_step(name: str, fn: Any, owed: bool = False, say_done: bool = True) -> bool:
    """Run one tail step within ``TAIL_SECONDS[name]``: True when done. ``fn`` returning False = failed (it said why).
    A timeout or an error is printed and never raised; ``owed`` = the journal keeps it for a re-run."""
    seconds = TAIL_SECONDS.get(name, 30)
    again = ("; still owed: rerun the same command to finish" + (f" ({_TAIL['rerun']})" if _TAIL.get("rerun") else "")
             if owed else "")
    _TAIL["step"] = name
    try:
        ok = _bounded(fn, seconds) is not False
    except _StepTimeout:
        print(f"{name}: timed out after {seconds:g} s{again}", flush=True)
        return False
    except Exception as e:  # a tail step never fails the write before it
        print(f"{name}: FAILED ({type(e).__name__}: {str(e)[:200]}){again}", flush=True)
        return False
    finally:
        _TAIL["step"] = None
    if not ok and again:
        print(f"{name}: not done{again}", flush=True)
    elif ok and say_done:
        print(f"{name}: done", flush=True)
    return ok


def journal_path(p: pc.Prompt) -> Path:
    return tracker_dir() / "cc-tails" / f"{p.module}-{p.id or Path(p.name).stem}.json"


def journal_load(p: pc.Prompt) -> dict[str, Any] | None:
    try:
        data = json.loads(journal_path(p).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("owed"), dict) else None


def journal_save(p: pc.Prompt, data: dict[str, Any]) -> None:
    """Write the journal atomically; with nothing owed, remove it."""
    path = journal_path(p)
    owed = {k: v for k, v in (data.get("owed") or {}).items() if v}
    if not owed:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({**data, "owed": owed}, indent=1))
    os.replace(tmp, path)


def _sha_word(sha: str | None, no_commit: bool) -> str:
    return sha[:9] if sha else ("(not committed: --no-commit)" if no_commit else "(NOT committed)")


def cmd_set(view: View, args: argparse.Namespace) -> int:
    try:
        p = find_prompt(view, args.ref)
    except LookupError as e:
        print(e, file=sys.stderr)
        return 2
    argv = getattr(args, "argv", None)
    before = journal_load(p)
    if before and argv is not None and before.get("argv") == argv and before.get("status") == p.status:
        # CC35: the same command again, after a killed or timed-out tail: finish what it owes, write nothing new
        print(f"written already: {p.rel} {p.status} {str(before.get('sha') or '')[:9]}".rstrip()
              + f": finishing what is owed ({', '.join(before['owed'])})")
        tail_start(f"{p.module} {p.id or p.name}", rerun_line(args))
        return run_owed(view, p, before)
    if args.close and args.status not in pc.CLOSED:
        print(f"--close closes the issue of a finished prompt ({', '.join(pc.CLOSED)}), not {args.status}", file=sys.stderr)
        return 2
    why_not = done_refusal(p, args) or backward_refusal(p, args)
    if why_not:
        print(why_not, file=sys.stderr)
        return 2
    if args.dry_run:
        if args.status not in pc.CLOSED:
            print(f"--dry-run shows the clean-up of a finished prompt ({', '.join(pc.CLOSED)})", file=sys.stderr)
            return 2
        cleanup_after(view, p, dry_run=True)
        return 0
    tests = tests_value(p, args)
    if tests is False:
        return 2
    progress = progress_value(p, args.progress)
    if args.tests is None and args.no_tests is None and args.status == "on-main" and not p.meta.get("tests"):
        print(f"warning: no --tests: {p.module} {p.id or p.name} lands on main with no test verdict "
              "(--tests <results file> or --no-tests \"<why>\"); deploy-plan lists it as not proven tested", file=sys.stderr)
    notes = notes_value(view, p, args)
    old_notes = str(p.meta.get("notes") or "")
    expect = {"status": (p.meta.get("status"),)} if getattr(args, "expect_status", None) else None
    with signals_held():  # CC35 Do 2: a kill waits until the file and its commit are written
        if args.notes is not None and old_notes and old_notes != args.notes:
            print(f"notes replaced; the old notes were: {old_notes}")  # CC34 Do 4: in full, before they go
        try:
            clear = list(args.clear or []) + (["needs_owner"] if args.needs_owner == "" else [])
            if args.status in pc.CLOSED and p.meta.get("proof_owed"):
                clear.append("proof_owed")  # CC26 Do 2: owed until done
            deployed = args.deployed or (f"none: {args.no_deploy}" if args.no_deploy and args.status == "done" else None)
            pc.set_status(view.spec, p.rel, args.status, clear=clear, commit=args.commit, deployed=deployed,
                          notes=notes, needs_owner=args.needs_owner or None, tests=tests, progress=progress,
                          proof=args.proof, expect=expect)
            new_rel, moved = pc.place(view.spec, p.rel, args.status) if view.spec.get("status_folders") else (p.rel, [])
        except (ValueError, OSError) as e:
            print(e, file=sys.stderr)
            return 2
        if notes is None and old_notes:
            print(f"notes kept: {meta_str(p, 'notes')}  (--add-note appends; --notes replaces them)")
        elif notes is not None and args.notes is None:
            print(f"notes: {notes}")
        if args.status in ("pending", "blocked"):
            # The session that held it lets go, or the view still shows it running (live 10-31, A12)
            for sid in {r["sid"] for r in view.runs_of(p)}:
                release_prompt(sid, p.rel)
        if moved:
            print(f"moved to {moved[-2]}")
        print(f"{p.module} {p.id or p.name}: {p.status} → {args.status}")
        sha = commit_change(view, [p.module], [p.rel, *moved], f"docs(prompts): {p.module} {p.id or p.name} → {args.status}",
                            args.no_commit)
        owed = dict((before or {}).get("owed") or {})  # an older write's unfinished tail is carried, never dropped
        comments = list(owed.get("comments") or [])
        if args.comment or args.close or auto_comment(p.status, args.status, getattr(args, "no_comment", False)):
            numbers = pi.issues_of(p.meta)
            if numbers:
                comments.append({"issue": str(numbers[0]), "body": comment_body(p, args), "close": bool(args.close),
                                 "explicit": bool(args.comment or args.close)})
            else:
                print(f"{pi.label(p)} has no issue in its frontmatter; nothing posted (`issues` lists its candidates)")
        owed["comments"] = comments
        if args.status in ("deployed", *pc.CLOSED):
            owed["requests"] = {"ref": ref_of(p), "status": args.status}
        if args.status in pc.CLOSED and not args.keep_worktree:
            owed["cleanup"] = True
        journal = {"rel": new_rel, "status": args.status, "argv": argv, "sha": sha, "at": _iso(time.time()), "owed": owed}
        journal_save(p, journal)
        print(f"written: {new_rel} {p.status} → {args.status} {_sha_word(sha, args.no_commit)}", flush=True)
        tail_start(f"{p.module} {p.id or p.name}", rerun_line(args))
    return run_owed(view, p, journal)


def run_owed(view: View, p: pc.Prompt, journal: dict[str, Any]) -> int:
    """The tail of a ``set``: stale requests, issue comments, clean-up, each bounded; each done one leaves the journal.
    1 only when an asked-for ``--comment``/``--close`` was not posted (as before CC35)."""
    owed = journal["owed"]
    rc = 0
    if owed.get("requests"):
        req = owed["requests"]
        if tail_step("requests", lambda: close_stale(view, req["ref"], req["status"]) is not None, owed=True,
                     say_done=False):
            owed.pop("requests")
            journal_save(p, journal)
    for c in list(owed.get("comments") or []):
        if tail_step("comment", lambda: post_comment(view, c["issue"], c["body"], c.get("close")), owed=True):
            owed["comments"].remove(c)
            journal_save(p, journal)
        elif c.get("explicit"):
            rc = 1
    if owed.get("cleanup"):
        if tail_step("cleanup", lambda: cleanup_after(view, p), owed=True, say_done=False):
            owed.pop("cleanup")
            journal_save(p, journal)
    return rc


AUTO_COMMENT = ("on-main", "deployed", "done")  # CC29 Do 7 (`ready` was dropped by the owner 11-09 22:50)


def auto_comment(old: str | None, new: str, no_comment: bool = False) -> bool:
    """One issue comment per stage reached: on-main, deployed, done. Not on a re-set of the same status, not with
    ``--no-comment``, not while ``CC_AUTO_COMMENT=0`` (the tests' default: they never post to GitHub)."""
    return new in AUTO_COMMENT and old != new and not no_comment and os.environ.get("CC_AUTO_COMMENT", "1") != "0"


def cleanup_after(view: View, p: pc.Prompt, dry_run: bool = False) -> None:
    """CC14 Do 1: remove the worktrees, merged branches and ``/var/tmp/sbx-<module>-<ID>*`` copies a finished prompt
    left, each only when nothing in it would be lost (``prompt_cleanup``); print every REMOVE and KEEP."""
    import prompt_cleanup as pcl

    repos = [str(view.spec["repo"])] + [str(r["path"]) for r in view.spec.get("repos") or [] if r.get("path")]
    prev = p.meta.get("previous_sessions")
    sids = {str(p.meta.get("session_id") or "")} | {str(x) for x in (prev if isinstance(prev, list) else [prev] if prev else [])}
    paths = {str(s.get("worktree")).rstrip("/") for s in view.sessions
             if s.get("worktree") and (str(s.get("session_id")) in sids or s.get("prompt_file") == p.rel)}
    rows = pcl.plan(repos, pc.commits_of(p.meta), paths, p.module, str(p.id or p.name),
                    pcl.prompt_refs(q for q in view.prompts if q.rel != p.rel),
                    sbx_root=str(view.spec.get("sbx_root") or pcl.SBX_ROOT))
    # CC33: a tree another live session works in is never this prompt's to remove (live 11-13: CC32's done removed
    # CC33's fresh worktree, its HEAD = CC32's landing merge)
    live = pc.live_session_ids(view.sessions, view.now)
    others = {str(s.get("worktree")).rstrip("/"): str(s["session_id"])[:8] for s in view.sessions
              if s.get("worktree") and str(s["session_id"]) in live and str(s["session_id"]) not in sids
              and s.get("prompt_file") != p.rel}
    for r in rows:
        sid = others.get(str(r["path"]).rstrip("/"))
        if sid and r["action"] == "remove":
            r["action"], r["why"] = "keep", f"live session {sid} works in it"
    if not rows:
        print("clean-up: nothing left behind (no worktree, branch or sbx copy maps to it)")
        return
    for r in rows:
        if r["action"] == "keep" or dry_run:
            verb = "KEEP  " if r["action"] == "keep" else "WOULD REMOVE"
            print(f"{verb} {r['kind']} {r['path']}" + (f" ({r['branch']})" if r.get("branch") else "") + f": {r['why']}")
    if not dry_run:
        freed = pcl.apply(rows)
        pcl.git(view.spec["repo"], "worktree", "prune")
        print(f"clean-up freed {freed / 1e9:.2f} GB")


BACKWARD_FROM = ("done", "superseded", "skipped", "deployed", "on-main")
BACKWARD_TO = ("running", "pending")


def is_backward(old: str, new: str) -> bool:
    """CC34 Do 3: a move that undoes finished or landed work (live 11-09 23:23: `ops PS1 superseded → running` two
    minutes after the owner OK'd superseded). A re-set of the same status is not a move."""
    return old != new and ((old in BACKWARD_FROM and new in BACKWARD_TO) or old == "superseded")


def backward_refusal(p: pc.Prompt, args: argparse.Namespace) -> str | None:
    """``--expect-status S`` refuses when the prompt is no longer S; a backward move needs ``--force "<why>"``."""
    ref = ref_of(p)
    want = getattr(args, "expect_status", None)
    if want and p.status != want:
        return (f"{ref} is {p.status}, not {want} (--expect-status): it changed since you read it; nothing written. "
                f"Read it again (`cc --module {p.module}`) and decide on what it is now")
    if is_backward(p.status, args.status) and not getattr(args, "force", None):
        return (f"{ref} is {p.status}: `set {ref} {args.status}` would undo it, so it is refused. If that is what you "
                f"mean (the owner said so, or it was set by mistake), add --force \"<why>\" (the why goes into notes)")
    return None


def notes_value(view: View, p: pc.Prompt, args: argparse.Namespace) -> str | None:
    """The ``notes:`` to write: ``--notes`` replaces; ``--add-note`` and a ``--force`` reason append ``YYYY-MM-DD: …``
    to the notes there are (or to ``--notes``); None = leave them as they are."""
    day = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d")
    extra = [f"{day}: {x}" for x in (
        getattr(args, "add_note", None),
        f"forced {p.status} → {args.status}: {args.force}" if getattr(args, "force", None)
        and is_backward(p.status, args.status) else None) if x]
    if not extra:
        return args.notes
    base = args.notes if args.notes is not None else str(p.meta.get("notes") or "")
    return "; ".join([base, *extra] if base else extra)


def done_refusal(p: pc.Prompt, args: argparse.Namespace) -> str | None:
    """CC14: `done` = proven live. Refused unless the prompt is deployed (or ``--no-deploy "<why>"`` for docs or
    tooling that no unit runs) and has a ``proof:`` (or ``--proof``). Live 11-02: M18 was set done while on main, so
    deploy-ready left its P0 fix out of "prompts to ship"."""
    if args.status != "done" or p.status == "done":
        return None
    ref = f"{p.module}/{p.id or p.name}"
    if p.status != "deployed" and not args.no_deploy:
        return (f"{ref} is {p.status}, not deployed: done means proven live. After the restart, `set {ref} deployed`; "
                f"for docs or tooling no unit runs, `--no-deploy \"<why>\"`")
    if not (args.proof or str(p.meta.get("proof") or "").strip()):
        return f"{ref} has no proof: line: give `--proof \"<what proved it>\"`"
    return None


def tests_value(p: pc.Prompt, args: argparse.Namespace) -> str | None | bool:
    """The ``tests:`` line to store: "<SUMMARY> · <results file> · <sha tested>", "<text> · <sha>", "none: <why>";
    None = leave it; False = refused (printed). The sha: --tested, else --commit, else the prompt's last commit."""
    import prompt_plan as pp

    if args.no_tests is not None:
        return f"none: {args.no_tests}"
    if args.tests is None:
        return None
    sha = args.tested or (args.commit or [None])[-1] or (pc.commits_of(p.meta) or [None])[-1]
    if not sha:
        print(f"--tests: {p.module} {p.id or p.name} names no commit; pass --tested <sha> (or --commit)", file=sys.stderr)
        return False
    path = Path(args.tests).expanduser()
    try:
        is_dir = path.is_dir()
        is_file = path.is_file()
    except OSError:  # live 11-01: a long text was stat'ed as a file name (ENAMETOOLONG)
        is_dir = is_file = False
    if is_dir:
        got = verdict_in_dir(path)
        if isinstance(got, str):
            print(f"--tests refused: {got}. {TESTS_EXPECTED}", file=sys.stderr)
            return False
        summary, path = got
        age_m = max(0, int((time.time() - path.stat().st_mtime) // 60))
        # a shared results dir can hold another session's run: say which file was read
        print(f"--tests: read {path} ({'results.json' if path.name == 'results.json' else 'newest results file'} "
              f"in {args.tests}, {age_m} min old)")
        return f"{summary} · {path.resolve()} · {sha[:9]}"
    if not is_file:
        looks_like_path = not re.search(r"\s", args.tests) and len(args.tests) < 256
        if looks_like_path and ("/" in args.tests or path.suffix in (".txt", ".json")):
            print(f"--tests refused: {args.tests} is not a file. {TESTS_EXPECTED}", file=sys.stderr)  # a missing results file
            return False
        return f"{args.tests[:300]} · {sha[:9]}"
    summary, why = pp.read_verdict(path)
    twin = path.with_suffix(".json")
    if summary is None and path.suffix == ".txt" and "no SUMMARY" in str(why) and twin.is_file():
        summary, why = pp.read_verdict(twin)  # CC35: run_tests.py writes <ts>.txt and <ts>.json side by side
        path = twin if summary else path
    if summary is None:
        print(f"--tests refused: {why}" + (f". {TESTS_EXPECTED}" if "no SUMMARY" in str(why) or "--out" in str(why) else ""),
              file=sys.stderr)
        return False
    return f"{summary} · {path.resolve()} · {sha[:9]}"


TESTS_EXPECTED = ("--tests takes: a scripts/run_tests.py results .txt (its last `SUMMARY … | OK` line) or its --out "
                  ".json, affected_tests.py's DIR/results.json, or a directory holding them (results.json, else the "
                  "newest results file)")


def verdict_in_dir(d: Path) -> tuple[str, Path] | str:
    """CC35 Do 4: ``DIR/results.json`` (affected_tests), else the newest ``*.json``/``*.txt`` with a verdict
    (run_tests.py's results dir). Its (SUMMARY, file), or why there is none (a failing newest run is refused)."""
    import prompt_plan as pp

    first = d / "results.json"
    if first.is_file():
        summary, why = pp.read_verdict(first)
        return (summary, first) if summary else str(why)
    files = sorted((f for f in d.iterdir() if f.suffix in (".json", ".txt") and f.is_file()),
                   key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files:
        summary, why = pp.read_verdict(f)
        if summary:
            return summary, f
        if "FAIL" in str(why):
            return str(why)  # the newest run failed: an older pass proves nothing about it
    return f"{d}: no results file with a SUMMARY in it"


def progress_value(p: pc.Prompt, value: str | None) -> str | None:
    """``3/6``, ``3/6 tests red`` as given; a bare ``3`` gets the numbered items under ``## Do`` as its total."""
    import prompt_plan as pp

    if value is None:
        return None
    value = value.strip()
    if re.fullmatch(r"\d+", value):
        total = pc.do_items(pp.body_of(p))
        return f"{value}/{total}" if total else value
    return value


def progress_tail(p: pc.Prompt) -> str:
    return f"  {meta_str(p, 'progress')}" if p.meta.get("progress") else ""


def comment_body(p: pc.Prompt, args: argparse.Namespace) -> str:
    return " · ".join([f"{pi.label(p)}: {p.status} → {args.status}"] + [x for x in (
        f"commit `{', '.join(args.commit)}`" if args.commit else "", f"deployed {args.deployed}" if args.deployed else "",
        args.notes or getattr(args, "add_note", None) or "") if x])


def post_comment(view: View, number: str, body: str, close: bool = False) -> bool:
    """One comment on issue ``number`` (``close``: closing it with that comment); False when it was not posted."""
    verb = ("close", "--comment") if close else ("comment", "--body")
    try:
        pi.gh(str(view.spec["repo"]), "issue", verb[0], str(number), verb[1], body)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"NOT posted to #{number} ({type(e).__name__}); post it yourself: {body}", file=sys.stderr)
        return False
    print(f"#{number}: " + ("closed with" if close else "commented") + f" \"{body}\"")
    return True


def post_progress(view: View, p: pc.Prompt, args: argparse.Namespace) -> int:
    """One comment on the prompt's (first) issue: the status change, commit, deploy time and notes; --close closes it."""
    numbers = pi.issues_of(p.meta)
    if not numbers:
        print(f"{pi.label(p)} has no issue in its frontmatter; nothing posted (`issues` lists its candidates)")
        return 0
    return 0 if post_comment(view, str(numbers[0]), comment_body(p, args), bool(getattr(args, "close", False))) else 1


def cmd_issues(view: View, args: argparse.Namespace) -> int:
    """Prompts × GitHub issues: missing, unlinked, duplicates, state mismatches. --fix writes the keys it can match."""
    try:
        issues = pi.fetch_issues(str(view.spec["repo"]))
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"gh issue list failed ({type(e).__name__}); is gh logged in for this repo?", file=sys.stderr)
        return 2
    prompts = [p for p in view.prompts if not args.module or p.module == args.module]
    found = pi.audit(prompts, issues, view.cfg)
    print(render_issues_header(view, prompts, issues))
    print(pi.render(found))
    if not args.fix:
        return 0
    fixable = [(p, hits[0]) for p, hits in found["missing"] if len(hits) == 1]
    if not fixable:
        print("\n--fix: nothing to write (a prompt needs exactly one issue naming it)")
        return 0
    written = []
    for p, issue in fixable:
        if pc.write_meta(p.path, {"issue": str(issue["number"])}, expect={"issue": (None, "")}) is None:
            print(f"{pi.label(p)}: changed since the scan; left alone")
            continue
        written.append((p, issue))
        print(f"{pi.label(p)}: issue #{issue['number']}")
    fixable = written
    if not fixable:
        return 0
    labels: dict[str, list[str]] = {}
    for p, _ in fixable:
        labels.setdefault(p.module, []).append(p.id or p.name)
    what = "; ".join(f"{m} {', '.join(ids)}" for m, ids in labels.items())
    commit_change(view, list(labels), [p.rel for p, _ in fixable],
                  f"docs(prompts): issues --fix: {len(fixable)} issue keys ({what})", args.no_commit)
    return 0


def render_issues_header(view: View, prompts: list[pc.Prompt], issues: list[dict[str, Any]]) -> str:
    linked = sum(1 for p in prompts if pi.issues_of(p.meta))
    needing = sum(1 for p in prompts if pi.issues_of(p.meta) or p.status not in pc.NOT_COUNTED)
    return (f"Issues · {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')} · {linked}/{needing} prompts "
            f"have an issue (skipped/superseded need none) · {len(issues)} issues on GitHub")


def commit_change(view: View, modules: list[str], rels: list[str], message: str, no_commit: bool) -> str | None:
    """Regenerate the modules' tables and the board, then commit those files and ``rels`` with a pathspec."""
    changed, notes = regenerate(View(view.cfg, view.now), modules)
    for n in notes:
        print(n)
    repo = Path(str(view.spec["repo"]))
    rels = list(dict.fromkeys(rels + [str(c.relative_to(repo)) for c in changed]))
    if no_commit:
        print("not committed (--no-commit); files: " + ", ".join(rels))
        return None
    sha = pc.commit_prompt_files(view.spec, rels, message)
    print(f"committed {sha[:9]}: " + ", ".join(rels) if sha else "NOT committed (git refused; commit the files yourself): " + ", ".join(rels))
    return sha


def claim_session(given: str | None, live: set[str]) -> str | None:
    """The session a claim is for: ``--session`` (an id or a unique prefix), else this process's own (CC35: the
    caller's id, as ``request`` and ``sbx-path`` find it). None = printed why."""
    import prompt_ready as pr

    if given:
        sids = sorted(s for s in live if s == given or s.startswith(given))
        if len(sids) == 1:
            return sids[0]
        why = "is ambiguous: " + ", ".join(sids) if sids else "is not a live session (no tracker file active in the last 2 h)"
        print(f"{given!r} {why}", file=sys.stderr)
        return None
    own = pr.own_session_ids()
    sids = sorted(own & live)
    if len(sids) == 1:
        return sids[0]
    why = ("this process runs under no Claude Code session I can find" if not own else
           f"this session ({', '.join(s[:8] for s in sorted(own))}) has no live tracker file" if not sids else
           f"this process runs under {len(sids)} live sessions ({', '.join(s[:8] for s in sids)})")
    print(f"{why}: pass --session <id or prefix> (the sid8 /cc shows)", file=sys.stderr)
    return None


def cmd_claim(view: View, args: argparse.Namespace) -> int:
    """Attach a live session to a prompt by hand: ``running`` + ``session_id``, and the session's Stop gate applies.
    ``run <path|module/ID>`` is the same for the caller's own session (CC35)."""
    try:
        p = find_prompt(view, args.ref)
    except LookupError as e:
        print(e, file=sys.stderr)
        return 2
    live = pc.live_session_ids(view.sessions, view.now)
    sid = claim_session(getattr(args, "session", None), live)
    if sid is None:
        return 2
    if p.status in pc.TAKEOVER:
        rc = take_over(view, p, sid, live, args.no_commit, rerun_line(args))
        if rc == 0:
            warn_second_claim(view, p, sid)
            tail_step("plan-room", lambda: warn_plan_room(view, len(live)), say_done=False)
        return rc
    with signals_held():  # CC35 Do 2: the claim and its commit are written whole
        prev = pc.mark_running(view.spec, p.rel, sid, live - {sid})
        if prev is None:
            holder = str(p.meta.get("session_id") or "")[:8]
            print(f"{p.module} {p.id or p.name} is {p.status}" + (f" ({holder}, live)" if p.status == "running" else "")
                  + ": only pending, blocked or a gone session's running prompt can be claimed, or an "
                  + "/".join(pc.TAKEOVER) + " one taken over", file=sys.stderr)
            return 2
        attach_prompt(sid, p.rel, prev)
        new_rel, moved = pc.place(view.spec, p.rel, "running") if view.spec.get("status_folders") else (p.rel, [])
        print(f"{p.module} {p.id or p.name}: {prev} → running ({sid[:8]})")
        sha = commit_change(view, [p.module], [p.rel, *moved],
                            f"docs(prompts): {p.module} {p.id or p.name} running ({sid[:8]}, by hand)", args.no_commit)
        print(f"written: {new_rel} {prev} → running ({sid[:8]}) {_sha_word(sha, args.no_commit)}", flush=True)
        tail_start(f"{p.module} {p.id or p.name}", rerun_line(args))
    warn_second_claim(view, p, sid)
    tail_step("plan-room", lambda: warn_plan_room(view, len(live)), say_done=False)
    return 0


def warn_second_claim(view: View, p: pc.Prompt, sid: str) -> None:
    """CC34 Do 5 (live 11-13: HF14 and HF16 both running under 8d837ce4): name every other prompt this session still
    runs, from the scan before this claim; nothing is changed."""
    for q in view.prompts:
        if q.rel != p.rel and q.status == "running" and str(q.meta.get("session_id") or "") == sid:
            print(_second_claim_warning(sid, ref_of(q)))


def warn_plan_room(view: View, running: int) -> None:
    """CC24 (owner 11-07): a claim warns when plan room runs ahead of pace, and never refuses."""
    import usage_cache as uc

    line = uc.claim_warning(view.spec, running, view.now)
    if line:
        print(line)


def take_over(view: View, p: pc.Prompt, sid: str, live: set[str], no_commit: bool, rerun: str | None = None) -> int:
    """CC14: a new session carries on an on-branch/on-main/deployed prompt (handover). The status stays; deploy-run's
    and deploy-check's Tell: lines reach the new session (live 11-02: A12b and A04c said "(no live session)")."""
    with signals_held():
        prev = pc.take_over(view.spec, p.rel, sid, live - {sid})
        if prev is None:
            holder = str(p.meta.get("session_id") or "")[:8]
            print(f"{p.module} {p.id or p.name} is {p.status} and its session {holder} is live: it hands over "
                  "itself (or is gone first)", file=sys.stderr)
            return 2
        attach_prompt(sid, p.rel, prev)
        old = str(p.meta.get("session_id") or "")
        print(f"{p.module} {p.id or p.name}: {prev}, taken over by {sid[:8]}" + (f" from {old[:8]}" if old and old != sid else ""))
        sha = commit_change(view, [p.module], [p.rel], f"docs(prompts): {p.module} {p.id or p.name} taken over ({sid[:8]})",
                            no_commit)
        print(f"written: {p.rel} {prev}, taken over by {sid[:8]} {_sha_word(sha, no_commit)}", flush=True)
        tail_start(f"{p.module} {p.id or p.name}", rerun)
    return 0


def cmd_sbx_path(view: View, args: argparse.Namespace) -> int:
    """CC14 Do 3: the next free ``/var/tmp/sbx-<module>-<ID>-<n>`` for a frozen sandbox copy of the session's prompt
    (or of ``ref``). Named after the prompt, ``set … done`` removes what is left; run_sandboxed_tests.sh removes it when
    its run ends (unless --keep-root)."""
    import prompt_cleanup as pcl

    if args.ref:
        try:
            p = find_prompt(view, args.ref)
        except LookupError as e:
            print(e, file=sys.stderr)
            return 2
    else:
        sid = args.session or os.environ.get("CLAUDE_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
        mine = [q for q in view.prompts if sid and str(q.meta.get("session_id") or "").startswith(sid)
                and q.status not in pc.CLOSED]
        if len(mine) != 1:
            print("no prompt held by this session: pass module/ID (or --session <id>)" if not mine else
                  "this session holds " + ", ".join(f"{q.module}/{q.id}" for q in mine) + ": pass module/ID",
                  file=sys.stderr)
            return 2
        p = mine[0]
    root = str(view.spec.get("sbx_root") or pcl.SBX_ROOT)
    taken = [c.rsplit("-", 1)[-1] for c in pcl.sbx_copies(p.module, str(p.id or p.name), root)]
    n = max([int(x) for x in taken if x.isdigit()] + [0]) + 1
    print(os.path.join(root, f"sbx-{p.module.lower()}-{p.id or p.name}-{n}"))
    return 0


def cmd_park(view: View, args: argparse.Namespace) -> int:
    """CC14 Do 2 / CC15 Do 1: archive a worktree (commits off main as a patch, uncommitted edits as a binary diff,
    untracked files not on main as a tarball), prove the archive rebuilds the same content on its base in a scratch
    worktree, then remove the worktree and ``-D`` its branch (``prompt_cleanup.archive``). Without --archive: the plan.
    Refused while a process uses it, when there is nothing to save, or on any mismatch (the tree stays)."""
    import prompt_cleanup as pcl

    path = os.path.realpath(args.path).rstrip("/")
    repos = [str(view.spec["repo"])] + [str(r["path"]) for r in view.spec.get("repos") or [] if r.get("path")]
    found = [(repo, wt) for repo in repos for wt in pcl.worktrees(repo) if os.path.realpath(wt["path"]) == path]
    if not found or found[0][1].get("main"):
        print(f"{path}: not a worktree of {', '.join(repos)} (or it is the main tree)", file=sys.stderr)
        return 2
    repo, wt = found[0]
    out_dir = str(view.spec.get("archive_dir") or pcl.ARCHIVE_DIR)
    try:
        plan_ = pcl.archive_plan(repo, wt)
        if not args.archive:
            if pcl.in_use(path, pcl.busy_paths()):
                raise pcl.ArchiveRefused("a process has its cwd or a file open in it")
            what = [f"{plan_['commits']} commit(s) of {plan_['branch'] or 'detached HEAD'}"] * bool(plan_["commits"])
            what += [f"{plan_['uncommitted']} uncommitted change(s)"] * bool(plan_["uncommitted"])
            what += [f"{len(plan_['untracked'])} untracked file(s)"] * bool(plan_["untracked"])
            print(f"would archive {', '.join(what)} ({path}) to {os.path.join(out_dir, plan_['name'])}.*, check it "
                  f"rebuilds the same content on {plan_['base'][:9]}, then remove the worktree"
                  + (f" and -D {plan_['branch']}" if plan_["branch"] else "") + "\nrun with --archive to do it")
            return 0
        rec = pcl.archive(repo, wt, out_dir)
    except pcl.ArchiveRefused as e:
        print(f"KEEP {path}: {e}", file=sys.stderr)
        return 2
    print(f"archived {path} to {', '.join(rec['files'].values())} (rebuilds the same content), removed it "
          f"({rec['size'] / 1e9:.2f} GB)" + (f" and branch {rec['branch']}" if rec["branch"] else "")
          + f"\nrecord: {rec['json']}\nrestore: {rec['restore']}")
    return 0


STALE_NOTES = re.compile(r"\b(?:queued|pending|waiting|todo|blocked)\b", re.IGNORECASE)


def audit_findings(view: View, module: str | None = None) -> list[str]:
    import prompt_deploy as pd
    import prompt_plan as pp

    prompts = [p for p in view.prompts if not module or p.module == module]
    out = []
    for p in prompts:
        raw = str(p.meta.get("status") or "pending")
        if raw in ("on-main", "deployed", "done") and not (pc.commits_of(p.meta) or p.meta.get("commit")):
            out.append(f"{pi.label(p)}: {raw} with no commit ({p.rel})")
        if p.meta.get("todo"):
            out.append(f"{pi.label(p)}: todo: {p.meta['todo']} left over ({p.rel})")
        folder = p.path.parent.name
        if folder in (pc.COMPLETED_FOLDER, pc.PENDING_FOLDER) and folder != pc.status_folder(raw):
            out.append(f"{p.name}: status {raw} but filed under {folder}/ (`command_center.py sort` moves it)")
        if (folder == pc.PENDING_FOLDER and "id" not in p.meta and p.status not in pc.NOT_COUNTED
                and not re.search(r"^##\s+Do\b", pp.body_of(p), re.MULTILINE)):
            out.append(f"{p.name}: no id and no ## Do: a reference file? add `kind: reference` to its frontmatter "
                       f"(the owner's file: report, don't move it) ({p.rel})")
        elif not p.id and p.status not in pc.NOT_COUNTED:
            out.append(f"{p.name}: no id, so `set <module>/<ID>` can't reach it (add `id:` to its frontmatter)")
        stale = STALE_NOTES.search(meta_str(p, "notes"))
        if raw in ("on-main", "deployed", "done") and stale:
            out.append(f"{pi.label(p)}: {raw} but its notes still say \"{stale.group(0)}\" (stale notes? "
                       f"`set {p.module}/{p.id or p.name} {raw} --notes '<now>'`)")
        ask = owner_ask(p)
        if ask and p.status not in pc.CLOSED and ask_kind(ask) in ("dependency", "proof"):
            out.append(f"{pi.label(p)}: needs_owner \"{fit(ask, 70)}\" is a {ask_kind(ask)}, not an owner ask; "
                       "move it to notes")
        if raw == "deployed" and not pp.proof_row(p)["proof"]:
            out.append(f"{pi.label(p)}: deployed with no proof (no `proof:` line, no live bullet under Done when), "
                       "so `proofs` can't say how to close it")
    history = pd.history_for(view.spec)
    for p in prompts:
        if str(p.meta.get("status") or "") not in ("on-main", "deployed", "done") or not p.id:
            continue
        refs = pc.commits_of(p.meta)
        for ref in refs:
            got, why = history.landing(ref)
            new = history.resolve(ref) if got is None and str(why).endswith(f"not on {history.branch}") else None
            if not new:
                continue
            if any(new.startswith(r) for r in refs if r != ref):
                out.append(f"{p.module}/{p.id}: {ref[:9]} was rebased to {new[:9]}, which its commits already list")
            else:
                out.append(f"{p.module}/{p.id}: {ref[:9]} was rebased to {new[:9]}: set {p.module}/{p.id} --commit {new[:9]}")
    out += cross_prompt_findings(view, module)
    if not module:
        import prompt_mainline as ml

        days = float(view.spec.get("main_line_days") or 3)
        out += [ml.line_text(f) for f in ml.findings(str(view.spec["repo"]), str(view.spec.get("main_branch") or "main"),
                                                     view.now - days * 86400)]
    try:
        umap = pd.load_map(view.spec)
    except (OSError, ValueError):
        umap = None
    if umap and not module:
        import prompt_mapcheck as mc

        for unit, res in mc.check(str(view.spec["repo"]), umap).items():
            line = mc.finding(unit, res)
            if line:
                out.append(line)
    for r in pp.unrecorded_commits(view.prompts, str(view.spec["repo"]),
                                   str(view.spec.get("main_branch") or "main"), umap):
        q = r["prompt"]
        if module and q.module != module:
            continue
        sha = r["sha"][:9]
        out.append(f"{pi.label(q)}: commit {sha} \"{fit(r['subject'], 70)}\" is in no prompt's commits: → "
                   f"command_center.py set {q.module}/{q.id} {q.meta.get('status') or 'pending'} --commit {sha}")
    by_id: dict[tuple[str, str], list[pc.Prompt]] = {}
    for p in prompts:
        if p.id and p.status not in pc.NOT_COUNTED:
            by_id.setdefault((p.module, p.id.lower()), []).append(p)
    for (mod, _), ps in sorted(by_id.items()):
        if len(ps) > 1:
            out.append(f"{mod} {ps[0].id}: id doubled ({', '.join(sorted(p.name for p in ps))}); "
                       "give one a distinct id or set it superseded")
    refs: list[str] = []
    pc.scan(view.cfg, references=refs)
    out += [f"reference: {rel} (kind: reference, not a prompt)" for rel in refs
            if not module or f"/{module}/" in f"/{rel.lower()}"]
    root = Path(str(view.spec["repo"])) / str(view.spec["root"])
    if root.is_dir() and not module:
        twins: dict[str, list[str]] = {}
        for folder in sorted(root.iterdir()):
            if folder.is_dir() and not folder.is_symlink() and not folder.name.startswith("_") and any(folder.rglob("*.md")):
                twins.setdefault(folder.name.lower(), []).append(str(folder.relative_to(Path(str(view.spec["repo"])))) + "/")
        for names in twins.values():
            if len(names) > 1:
                out.append(f"{' and '.join(sorted(names, reverse=True))} differ only by case (one module, two folders; "
                           "report only: the owner's files stay where they are)")
        for folder in sorted(root.iterdir()):
            if (folder.is_dir() and not folder.is_symlink() and not folder.name.startswith("_")
                    and folder.name == folder.name.lower() and any(folder.rglob("*.md"))):
                out.append(f"lower-case module folder {folder.relative_to(Path(str(view.spec['repo'])))}/ "
                           "(module folders are capitalized; move its prompts with `set` or `sort`)")
    return out


_PROMPT_ID = re.compile(r"^[A-Z]+\d+[a-z]?(?:-\d+)?$")


def commit_subjects(repo: str, shas: list[str]) -> dict[str, str]:
    """{sha as listed: its subject}, one git call; a sha not in the repo is left out."""
    shas = list(dict.fromkeys(shas))
    if not shas:
        return {}
    try:
        p = subprocess.run(["git", "-C", repo, "log", "--no-walk=unsorted", "--ignore-missing", "--format=%H%x09%s", *shas],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return {}
    full = [line.split("\t", 1) for line in (p.stdout or "").splitlines() if "\t" in line]
    return {s: subject for s in shas for h, subject in full if h.startswith(s)}


def names_prompt(subject: str, pid: str, module: str, aliases: dict[str, str], qualified: bool) -> bool:
    """The subject names ``pid`` as a token (``A04b`` not in ``A04b-2`` or ``xA04b``); with ``qualified``, its module
    (or an alias of it) is named too: a short id (``S3``, ``A1``) or one two modules share means nothing alone."""
    if not re.search(rf"(?<![\w-]){re.escape(pid)}(?![\w-])", subject):
        return False
    if not qualified:
        return True
    names = [module] + [k for k, v in aliases.items() if str(v) == module and not _PROMPT_ID.match(k)]
    return any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", subject, re.IGNORECASE) for n in names)


_SCOPE = re.compile(r"^\w+\(([^)]+)\)!?:")


def aliases_of(p: pc.Prompt, prompts: list[pc.Prompt]) -> set[str]:
    """Ids that name this prompt too: its ``aliases:`` and any prompt of its module listing one of its commits
    (connections ``01`` and ``C1`` are one audit, both list ``01071ccc7``)."""
    raw = p.meta.get("aliases") or []
    out = {str(a).lower() for a in (raw if isinstance(raw, list) else str(raw).replace(",", " ").split())}
    mine = set(pc.commits_of(p.meta))
    for q in prompts:
        if q is not p and q.id and q.module == p.module and mine & set(pc.commits_of(q.meta)):
            out.add(q.id.lower())
    return out


def cross_prompt_findings(view: View, module: str | None = None) -> list[str]:
    """A commit in a prompt's ``commits:`` whose subject names another prompt and not its own (CC10: M02's docs commit
    280389595 sat in R9's list). Read-only: the fix is a hand edit of ``commits:``.

    Not a hit (CC11): a merge (``Merge <branch>`` names the branch), the prompt's own base id (``A04`` for ``A04b``),
    one of its aliases, or a prompt of its own module when the subject's scope is that module (A03's
    ``test(assistants): … A01's payer check``)."""
    aliases = dict(view.spec.get("module_aliases") or {})
    index: dict[str, list[pc.Prompt]] = {}
    for p in view.prompts:
        if p.id and _PROMPT_ID.match(p.id) and p.status not in pc.NOT_COUNTED:
            index.setdefault(p.id, []).append(p)
    mine = [p for p in view.prompts if (not module or p.module == module) and p.id and pc.commits_of(p.meta)]
    shas = [s for p in mine for s in pc.commits_of(p.meta)]
    subjects = commit_subjects(str(view.spec["repo"]), shas)
    for r in view.spec.get("repos") or []:
        if isinstance(r, dict) and r.get("path"):
            subjects = {**commit_subjects(str(r["path"]), [s for s in shas if s not in subjects]), **subjects}
    out = []
    for p in mine:
        base = re.sub(r"[a-z]+$", "", p.id)
        also = aliases_of(p, view.prompts)
        for sha in pc.commits_of(p.meta):
            subject = subjects.get(sha)
            if not subject or subject.startswith("Merge ") or names_prompt(subject, p.id, p.module, aliases, len(p.id) <= 2):
                continue
            scope = _SCOPE.match(subject)
            own_scope = bool(scope) and scope.group(1).lower() in {p.module.lower(), *(
                str(k).lower() for k, v in aliases.items() if str(v) == p.module)}
            for pid, qs in sorted(index.items()):
                if pid.lower() == p.id.lower() or pid == base or pid.lower() in also:
                    continue
                for q in qs:
                    if own_scope and q.module == p.module:
                        continue
                    if names_prompt(subject, pid, q.module, aliases, len(pid) <= 2 or len(qs) > 1):
                        out.append(f'{p.module}/{p.id}: {sha[:9]} "{fit(subject, 70)}" names {q.module}/{q.id}')
    return out


def cmd_audit(view: View, args: argparse.Namespace) -> int:
    found = audit_findings(view, args.module)
    print("\n".join(found) if found else "audit: nothing to report")
    return 1 if found else 0


def cmd_map_check(view: View, args: argparse.Namespace) -> int:
    import prompt_deploy as pd
    import prompt_mapcheck as mc

    spec = {**view.spec, "unit_map": args.map} if args.map else view.spec
    try:
        umap = pd.load_map(spec)
    except (OSError, ValueError) as e:
        print(f"unit map unreadable: {e}", file=sys.stderr)
        return 2
    if umap is None or not mc.entries(umap):
        print("no deploy.entry block in the unit map (see docs/command-center.md)", file=sys.stderr)
        return 2
    if args.unit and args.unit not in mc.entries(umap):
        print(f"no deploy.entry for {args.unit!r}; entries: " + ", ".join(mc.entries(umap)), file=sys.stderr)
        return 2
    results = mc.check(str(view.spec["repo"]), umap, args.unit)
    found = any(r["gaps"] or r["missing"] for r in results.values())
    if args.json:
        print(json.dumps({"units": results}, indent=1))
        return 1 if found else 0
    lines = []
    for unit, r in results.items():
        bad = len(r["gaps"]) + len(r["missing"])
        lines.append(f"{unit}: reaches {r['reached']} file(s), " + (f"{bad} no rule maps" if bad else "no gaps"))
        lines += [f"  {f} (entry file missing)" for f in r["missing"]]
        for g in r["gaps"]:
            lines += [f"  {g['file']}", f"    {' → '.join(g['chain'])}"]
    print("\n".join(lines))
    return 1 if found else 0


_CLAUSE = re.compile(r"\s·\s|;|\||\s—\s|\.\s|[()]")
_HELD = re.compile(r"\bheld\b|\bon main\b|\bmerged\b|🔵", re.IGNORECASE)
_LIVE = re.compile(r"\bdeployed\b|\blive\b(?!\s+(?:proof|walk|check|probe|data|call|test|socket))|🟢|🟡", re.IGNORECASE)
NOT_LIVE = ("pending", "running", "on-branch", "on-main", "blocked")
PROMPTS_MARK = re.compile(r"(<!-- prompts:(?P<mod>[\w-]+) -->)(.*?)(<!-- /prompts -->)")


def row_module(name: str, modules: set[str], aliases: dict[str, str]) -> str | None:
    """The first module a Status Board row's first cell names (``Funnels backlog B1-B12`` → funnels)."""
    for w in re.findall(r"[A-Za-z][\w-]*", name):
        m = pc._alias(w, aliases) or w.lower()
        if m in modules:
            return m
    return None


def prompts_line(m: dict[str, Any]) -> str:
    """The generated one-line summary a Status Board row carries between its prompts markers (no time stamp:
    it changes only when a status does)."""
    by: dict[str, list[pc.Prompt]] = {}
    for p, s in sorted(m["prompts"], key=lambda ps: (pc._order_key(ps[0].order), ps[0].name)):
        by.setdefault(s, []).append(p)
    c = m["counts"]
    parts = [f"🟢 {m['finished']}/{m['total']} done or deployed ({c.get('done', 0)} done, {c.get('deployed', 0)} deployed)"]
    for status in ("running", "stalled", "on-branch", "on-main", "blocked"):
        if by.get(status):
            parts.append(f"{pc.MARKS[status]} {status} " + ", ".join(p.id or p.name for p in by[status]))
    if by.get("pending"):
        parts.append(f"⚪ {len(by['pending'])} pending" + (f" (next {m['next'].id})" if m["next"] and m["next"].id else ""))
    return "**Prompts:** " + " · ".join(parts) + "."


def status_board_clean(view: View) -> bool:
    """False when the hand-written board has uncommitted edits (another session's lines we must not commit)."""
    repo = str(view.spec["repo"])
    try:
        if subprocess.run(["git", "-C", repo, "rev-parse", "--git-dir"], capture_output=True, timeout=20).returncode != 0:
            return True  # not a git repo: no one else's commit to protect (and `git diff` would compare without an index)
        return subprocess.run(["git", "-C", repo, "diff", "--quiet", "HEAD", "--", str(view.spec["status_board"])],
                              capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def fill_markers(view: View, text: str) -> str:
    mods = {m["module"]: m for m in view.modules}
    return PROMPTS_MARK.sub(lambda mt: mt.group(1) + prompts_line(mods[mt.group("mod")]) + mt.group(4)
                            if mt.group("mod") in mods else mt.group(0), text)


def refresh_status_board(view: View) -> tuple[Path | None, str | None]:
    """Rewrite the text between each ``<!-- prompts:<module> -->`` / ``<!-- /prompts -->`` pair; nothing else."""
    rel = view.spec.get("status_board")
    path = Path(str(view.spec["repo"])) / str(rel or "")
    if not rel or not path.is_file():
        return None, None
    text = path.read_text()
    if not PROMPTS_MARK.search(text):
        return None, None
    new = fill_markers(view, text)
    if new == text:
        return None, None
    if not status_board_clean(view):
        return None, f"{rel}: has uncommitted edits (another session's?); its Prompts: lines not refreshed"
    write_if_changed(path, new)
    return path, None


def cmd_board_markers(view: View, args: argparse.Namespace) -> int:
    """Put a prompts marker at the start of the State cell of the first row per module that lacks one."""
    rel = view.spec.get("status_board")
    if not rel:
        print("no status board: set prompts.status_board in the tracker config", file=sys.stderr)
        return 2
    if not status_board_clean(view):
        print(f"{rel} has uncommitted edits (another session's?); commit or wait, then rerun", file=sys.stderr)
        return 2
    path = Path(str(view.spec["repo"])) / str(rel)
    lines = path.read_text().split("\n")
    modules = {m["module"] for m in view.modules}
    have = {mt.group("mod") for mt in PROMPTS_MARK.finditer("\n".join(lines))}
    added = []
    for i, line in enumerate(lines):
        cells = line.strip().strip("|").split("|")
        if not line.startswith("|") or len(cells) < 2:
            continue
        module = row_module(cells[0].strip(), modules, dict(view.spec.get("module_aliases") or {}))
        if module and module not in have and cells[0].strip() not in ("Workstream", "Module"):
            at = line.index("|", 1) + 1
            lines[i] = line[:at] + f" <!-- prompts:{module} --><!-- /prompts -->" + line[at:]
            have.add(module)
            added.append(module)
    if not added:
        print("markers added: none (every module row has one)")
        return 0
    # filled here: once written, the board is dirty and the refresh in commit_change would skip it
    write_if_changed(path, fill_markers(view, "\n".join(lines)))
    print("markers added: " + ", ".join(added))
    commit_change(view, [], [str(rel)], f"docs(status-board): generated Prompts: line per module row ({', '.join(added)})",
                  args.no_commit)
    return 0


def board_rows(text: str) -> list[tuple[str, str]]:
    """[(first cell, the State cell)] of every Markdown table row but headers and separators.

    Only the State (second) cell is a status claim; Next and Detail hold plans ("then the held deploys …").
    """
    rows = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) >= 2 and cells[0] and not set(cells[0]) <= set("-:") \
                and cells[0] not in ("Workstream", "Module"):
            rows.append((cells[0], re.sub(r"`[^`]*`", "", PROMPTS_MARK.sub("", cells[1]))))
    return rows


def board_mismatches(view: View, text: str) -> list[str]:
    """A row that says HELD/ON MAIN for a deployed/done prompt, or DEPLOYED/LIVE for one that is not live yet.

    A row belongs to the first module its first cell names; a claim is a clause of its State cell (split at ``·``,
    ``;``, ``—``, ``. ``, parentheses) that names the prompt's id and only one kind of status word. Ranges
    (``H1-H6``) and bare numbers are skipped.
    """
    aliases = dict(view.spec.get("module_aliases") or {})
    by_module: dict[str, list[pc.Prompt]] = {}
    for p in view.prompts:
        if p.id and not p.id.isdigit() and p.status not in pc.NOT_COUNTED:
            by_module.setdefault(p.module, []).append(p)
    out = []
    for name, row in board_rows(text):
        module = row_module(name, set(by_module), aliases)
        if module is None:
            continue
        for clause in _CLAUSE.split(row):
            held, live = bool(_HELD.search(clause)), bool(_LIVE.search(clause))
            if held == live:
                continue
            for p in by_module[module]:
                if not re.search(rf"(?<![\w-]){re.escape(p.id)}(?![\w-])", clause):
                    continue
                if held and p.status in ("deployed", "done"):
                    claim = "HELD/ON MAIN"
                elif live and p.status in NOT_LIVE:
                    claim = "DEPLOYED/LIVE"
                else:
                    continue
                out.append(f"{name}: says {claim} for {module} {p.id}, which is {p.status}: «{fit(clause.strip(), 100)}»")
    return list(dict.fromkeys(out))


def cmd_board_check(view: View, args: argparse.Namespace) -> int:
    rel = view.spec.get("status_board")
    if not rel:
        print("no status board: set prompts.status_board in the tracker config", file=sys.stderr)
        return 2
    try:
        text = (Path(str(view.spec["repo"])) / str(rel)).read_text()
    except OSError as e:
        print(f"{rel}: {e}", file=sys.stderr)
        return 2
    found = board_mismatches(view, text)
    print("\n".join(found) if found else f"board-check: every {rel} row agrees with its prompts")
    return 1 if found else 0


def cmd_sort(view: View, args: argparse.Namespace) -> int:
    """File every prompt under its module's Completed/ or Pending/ folder; a live running prompt stays put."""
    live = pc.live_session_ids(view.sessions, view.now)
    repo = Path(str(view.spec["repo"]))
    paths: list[str] = []
    count = 0
    for p in view.prompts:
        if p.legacy:
            continue
        sid = str(p.meta.get("session_id") or "")
        target = p.path.parent if p.path.parent.name in (pc.COMPLETED_FOLDER, pc.PENDING_FOLDER) else None
        want = pc.status_folder(p.status)
        if target is not None and target.name == want:
            continue
        if p.status == "running" and sid in live:
            print(f"skipped {p.name} (running, {sid[:8]})")
            continue
        if args.dry_run:
            parts = Path(p.rel).parts
            root_parts = Path(str(view.spec["root"])).parts
            top = Path(*parts[: len(root_parts) + 1])
            if len(parts) > len(root_parts) + 1:
                print(f"{p.name} → {top / want / p.name}")
            continue
        try:
            new, touched = pc.place(view.spec, p.rel, p.status)
        except OSError as e:
            print(e, file=sys.stderr)
            continue
        if touched:
            print(f"{p.name} → {new}")
            paths.extend(touched)
            count += 1
    if args.dry_run or not paths:
        print("dry run: nothing moved" if args.dry_run else "nothing to move")
        return 0
    changed, notes = regenerate(View(view.cfg, view.now))
    for n in notes:
        print(n)
    rels = list(dict.fromkeys(paths + [str(c.relative_to(repo)) for c in changed]))
    if args.no_commit:
        print(f"not committed (--no-commit); {len(rels)} paths")
        return 0
    sha = pc.commit_prompt_files(view.spec, rels, f"docs(prompts): sort {count} prompts into Completed/ and Pending/")
    print(f"committed {sha[:9]}" if sha else "NOT committed (git refused; commit the files yourself)")
    return 0


def cmd_prompts(view: View, args: argparse.Namespace) -> int:
    """Every prompt filed in Pending/ or Completed/, full paths by module; one whose status belongs in the other
    folder (or in no folder yet) is flagged. 0 every file in its place, 1 something for `sort` to move."""
    want = pc.PENDING_FOLDER if args.folder == "pending" else pc.COMPLETED_FOLDER
    args.module = args.module.lower() if args.module else None  # `Agents` as typed in /cc-prompts-pending
    if args.module and args.module not in {m["module"] for m in view.modules}:
        print(f"no prompts in module {args.module!r}; modules: " + ", ".join(m["module"] for m in view.modules), file=sys.stderr)
        return 2
    rows: dict[str, list[str]] = {}
    misfiled = 0
    live = pc.live_session_ids(view.sessions, view.now)
    for p in view.prompts:
        if p.legacy or (args.module and p.module != args.module) or (args.status and p.status not in args.status):
            continue
        filed = p.path.parent.name if p.path.parent.name in (pc.COMPLETED_FOLDER, pc.PENDING_FOLDER) else None
        belongs = pc.status_folder(p.status)
        if (filed or belongs) != want:
            continue
        note = ""
        if filed != belongs:
            if p.status == "running" and str(p.meta.get("session_id") or "") in live:
                note = "  (live session: `sort` moves it later)"  # sort leaves it too
            else:
                note = f"  ⚠ not filed (belongs in {belongs}/)" if filed is None else f"  ⚠ belongs in {belongs}/"
                misfiled += 1
        rows.setdefault(p.module, []).append(f"  {pc.MARKS.get(p.status, '?')} {p.id or '-':<6} {p.status:<10} "
                                             f"{p.path.resolve()}{note}")
    total = sum(len(r) for r in rows.values())
    print(f"{want}/ prompts · {total} in {len(rows)} modules" + (f" · {misfiled} misfiled" if misfiled else ""))
    for module in sorted(rows):
        print(f"\n{module} ({len(rows[module])})")
        print("\n".join(rows[module]))
    if misfiled:
        print(f"\n{misfiled} prompt(s) out of place: `command_center.py sort` files them by status.")
    return 1 if misfiled else 0


# --- deploy-check ---------------------------------------------------------------------------------------

DEPLOY_SECTIONS = (("live", "Live in every unit it needs"), ("half", "Half live"),
                   ("waiting", "Waiting (no needed unit restarted since it landed)"),
                   ("no-unit", "No unit needed (docs, tests, scripts)"), ("unchecked", "Not checked"))


def _hm(epoch: float | None) -> str:
    return datetime.fromtimestamp(epoch).strftime("%m-%d %H:%M") if epoch else "?"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def sha_cell(commits: list[dict[str, Any]]) -> str:
    """The commits as shas; a rebased one as ``old → new (rebased)`` (CC9: R9's shas changed in a rebase)."""
    return ", ".join(f"{c['rebased_from']} → {c['sha']} (rebased)" if c.get("rebased_from") else c["sha"] for c in commits)


def render_deploy(results: list[dict[str, Any]], umap: dict[str, Any], now: float) -> str:
    import prompt_deploy as pd

    starts = {u: s for e in results for u, s in e["starts"].items()}
    units = " · ".join(f"{u} {_hm(s) if s else 'not running'}" for u, s in
                       sorted(starts.items(), key=lambda us: (umap["order"].index(us[0]) if us[0] in umap["order"] else 99)))
    lines = [f"Deploy check · {datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M')} · {len(results)} on-main/deployed prompts",
             f"unit starts: {units or '(none needed)'}"]
    for state, title in DEPLOY_SECTIONS:
        rows = [e for e in results if e["state"] == state]
        if not rows:
            continue
        lines += ["", f"{title} ({len(rows)})"]
        for e in rows:
            label = f"{e['module']} {e['id'] or e['name'].removesuffix('.md')}"
            head = f"  {fit(label, 27):<28}{e['status']:<10}"
            if state == "unchecked":
                lines.append(head + str(e["reason"]))
                continue
            shas = sha_cell(e["commits"])
            tail = [f"{shas} landed {_hm(e['landed'])}"]
            if state == "live":
                tail.append(f"live since {_hm(e['live_since'])}" + (f" ({', '.join(pd.compact(e['needs'], umap))})"
                                                                    if e["needs"] else " (at merge)"))
            elif state in ("half", "waiting"):
                if e["live"]:
                    tail.append("live: " + ", ".join(pd.compact(e["live"], umap)))
                groups = umap.get("groups") or {}

                def started(unit: str) -> str:
                    times = [e["starts"].get(u) for u in groups.get(unit, [unit])]
                    return f"started {_hm(min(times))}" if all(times) else "not running"

                tail.append("waits: " + ", ".join(f"{u} ({started(u)})" for u in pd.compact(e["waits"], umap)))
            if state == "live" and e["status"] == "on-main":
                tail.append("→ deployed with --apply")
            if e.get("reason"):
                tail.append(f"skipped {e['reason']}")
            lines.append(head + " · ".join(tail))
    return "\n".join(lines)


def cmd_deploy_check(view: View, args: argparse.Namespace) -> int:
    import prompt_deploy as pd

    try:
        umap = pd.load_map(view.spec)
    except (OSError, ValueError) as e:
        print(f"unit map unreadable: {e}", file=sys.stderr)
        return 2
    if umap is None:
        print("no unit map: set prompts.unit_map in the tracker config (see docs/command-center.md)", file=sys.stderr)
        return 2
    prompts = [p for p in view.prompts if not args.module or p.module == args.module]
    history = pd.history_for(view.spec)
    results = pd.check(prompts, umap, history)
    if args.json:
        print(json.dumps({"now": _iso(view.now), "units": {u: s for e in results for u, s in e["starts"].items()},
                          "prompts": results}, indent=1))
        return 0
    print(render_deploy(results, umap, view.now))
    if not args.apply:
        return 0
    rels = apply_live(view, results, args.no_commit)
    if rels:
        print("\n".join(tell_lines(view, rels)))
    fresh = View(view.cfg, view.now) if rels else view
    if rels:
        mark_proof_owed(fresh, rels, args.no_commit)
    close_stale(fresh)  # CC18 Do 5: after the statuses it just set
    return 0


def apply_live(view: View, results: list[dict[str, Any]], no_commit: bool) -> list[str]:
    """``--apply``: every on-main prompt live in each unit it needs → deployed (one commit). The rels it set."""
    ready = [e for e in results if e["state"] == "live" and e["status"] == "on-main"]
    if not ready:
        print("\n--apply: nothing to set (only an on-main prompt live in every unit it needs moves to deployed)")
        return []
    by_rel = {p.rel: p for p in view.prompts}
    rels: list[str] = []
    applied = []
    for e in ready:
        p = by_rel[e["rel"]]
        ask = owner_ask(p)  # CC18 Do 4: a deploy-OK ask is answered by this deploy: clear it in the same commit
        clear = ["needs_owner"] if ask and ask_kind(ask) == "deploy-ok" else []
        try:  # only if still on-main: never over a status another session set since the scan
            pc.set_status(view.spec, p.rel, "deployed", clear=clear, expect={"status": ("on-main",)},
                          deployed=_iso(e["live_since"]))
        except OSError as err:
            print(f"{p.module} {p.id or p.name}: left alone ({err})")
            continue
        applied.append(e)
        rels += [p.rel, *(pc.place(view.spec, p.rel, "deployed")[1] if view.spec.get("status_folders") else [])]
        if auto_comment(p.status, "deployed"):  # CC29 Do 7
            post_progress(view, p, argparse.Namespace(status="deployed", commit=None, deployed=_iso(e["live_since"]),
                                                      notes=None, close=False))
        print(f"{p.module} {p.id or p.name}: on-main → deployed ({_hm(e['live_since'])})"
              + (f"; needs_owner cleared (\"{fit(ask, 60)}\": answered by the deploy)" if clear else ""))
    ready = applied
    if not ready:
        return []
    labels: dict[str, list[str]] = {}
    for e in ready:
        labels.setdefault(e["module"], []).append(e["id"] or e["name"])
    what = "; ".join(f"{m} {', '.join(ids)}" for m, ids in labels.items())
    commit_change(view, list(labels), rels, f"docs(prompts): deploy-check: {len(ready)} prompts deployed ({what})",
                  no_commit)
    return [e["rel"] for e in ready]


def _live_others(view: View) -> list[str]:
    """Every live session but this one, by the name SendMessage reaches (CC26 Do 1)."""
    own = os.environ.get("CLAUDE_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    live = pc.live_session_ids(view.sessions, view.now)
    by_sid = {str(s["session_id"]): s for s in view.sessions}
    names = session_names()
    return [who(s, names, by_sid) for s in sorted(live) if not (own and s.startswith(own[:8]))]


WINDOW_MIN_M, WINDOW_PAD_M, STEP_DEFAULT_S, STEP_HISTORY = 15, 10, 180, 5


def window_minutes(plan: dict[str, Any]) -> int:
    """CC26 Do 7: the restart window fits the plan: each step's expected time (the longest of its unit's last
    ``STEP_HISTORY`` recorded runs, else ``STEP_DEFAULT_S``) summed, + 10 min, at least 15."""
    import prompt_run as prun

    runs: dict[str, list[tuple[str, int]]] = {}
    try:
        files = sorted(prun.tracker_deploys().glob("2*.json"))
    except OSError:
        files = []
    for f in files:
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        for st in (rec.get("steps") or []) if isinstance(rec, dict) else []:
            if isinstance(st, dict) and isinstance(st.get("start"), int) and isinstance(st.get("end"), int):
                runs.setdefault(str(st.get("unit")), []).append((f.name, st["end"] - st["start"]))
    total = 0
    for st in plan.get("steps") or []:
        recent = [d for _, d in sorted(runs.get(str(st.get("unit")), []))[-STEP_HISTORY:]]
        total += max(recent) if recent else STEP_DEFAULT_S
    return max(WINDOW_MIN_M, -(-total // 60) + WINDOW_PAD_M)


def open_window(view: View, owner_ok: str, units: list[str], minutes: int = WINDOW_MIN_M) -> str | None:
    """CC14 Do 4: write the restart window (owner quote, units, expires) that the hooks' landing guard reads: no code
    commit or merge to main until it closes. Tell every live session. Returns its path (None: not written)."""
    path = str(view.spec.get("restart_window") or "")
    if not path:
        return None  # off until prompts.restart_window names the file (the live config: /run/lock/neurogen-restart-window)
    until = datetime.fromtimestamp(time.time() + minutes * 60).astimezone()
    win = {"owner_ok": owner_ok, "units": list(units), "opened": datetime.now().astimezone().isoformat(timespec="seconds"),
           "expires": until.isoformat(timespec="seconds"), "pid": os.getpid()}
    try:
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump(win, f)
        os.replace(tmp, path)
    except OSError as e:
        print(f"restart window NOT opened ({e}): landings are not held during this run", file=sys.stderr)
        return None
    print(f"restart window open until {until:%H:%M} ({path}): code commits and merges to main are refused, docs pass")
    for who in _live_others(view):
        print(f"Tell: {who} · restart window open until {until:%H:%M}: no code commits to main until 'deploy done'")
    return path


def close_window(view: View, path: str | None, done: bool, word: str | None = None) -> None:
    """Remove the window and tell every live session (CC36: deploy-run keeps it open while plan steps remain)."""
    if path is None:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"restart window NOT removed ({e}): remove {path} by hand; it expires by itself", file=sys.stderr)
    word = word or ("deploy done" if done else "deploy stopped (a step failed); window closed")
    print("")
    for who in _live_others(view):
        print(f"Tell: {who} · {word}: commits to main are open again")


def tell_lines(view: View, rels: list[str]) -> list[str]:
    """Who to tell that their prompt is live, and what proof it owes: the session in its frontmatter, if live.
    The /cc session sends each line with SendMessage (CC9: peers asked "is it live?" by hand)."""
    import prompt_plan as pp

    live = pc.live_session_ids(view.sessions, view.now)
    by_sid = {str(s["session_id"]): s for s in view.sessions}
    by_rel = {p.rel: p for p in view.prompts}
    names = session_names()
    out = []
    for rel in rels:
        p = by_rel.get(rel)
        if p is None:
            continue
        sid = str(p.meta.get("session_id") or "")
        owes = pp.proof_row(p)["proof"] or "(no proof: line)"
        ref = f"{p.module}/{p.id or p.name}"
        to = who(sid, names, by_sid) if sid and sid in live else "(no live session: proof_owed recorded)"
        out.append(f"Tell: {to} · {ref} · owes: {owes}")
    return out


def mark_proof_owed(view: View, rels: list[str], no_commit: bool) -> list[str]:
    """CC26 Do 2: each of ``rels`` (the prompts a deploy just set deployed) whose holder is not live gets
    ``proof_owed: <when it deployed>`` (once), so its proof is listed in /cc until ``set … done``, not printed once
    and lost (L16, L19B 11-09). One commit; the rels it marked."""
    live = pc.live_session_ids(view.sessions, view.now)
    wanted = set(rels)
    marked: list[str] = []
    for p in view.prompts:
        if p.rel not in wanted or p.status != "deployed" or p.meta.get("proof_owed") \
                or str(p.meta.get("session_id") or "") in live:
            continue
        stages = p.meta.get("stages") if isinstance(p.meta.get("stages"), dict) else {}
        when = next((str(v) for v in (p.meta.get("deployed"), stages.get("deployed"))
                     if pc._parse_iso(v) is not None), _iso(view.now))
        meta = pc.write_meta(Path(str(view.spec["repo"])) / p.rel, {"proof_owed": when},
                             expect={"status": ("deployed",), "proof_owed": (None,)})
        if meta is not None:
            marked.append(p.rel)
    if marked:
        print("proof_owed recorded (no live session to tell): "
              + ", ".join(f"{p.module}/{p.id or p.name}" for p in view.prompts if p.rel in marked))
        mods = list(dict.fromkeys(p.module for p in view.prompts if p.rel in marked))
        commit_change(view, mods, marked, f"docs(prompts): proof owed, no live session ({len(marked)})", no_commit)
    return marked


# --- planning: inbox, deploy-plan, proofs, next (read-only) ------------------------------------------------


ANSWERED = re.compile(r"answered\b", re.IGNORECASE)


def paste_for(p: pc.Prompt) -> str:
    """The line that moves an owner ask on: run it, or the plan for the deploy/proof it waits on."""
    me = f"python3 {Path(__file__).resolve()}"
    if p.status == "on-main":
        return f"{me} deploy-plan --module {p.module}"
    if p.status == "deployed":
        return f"{me} proofs --module {p.module}"
    if p.status in ("running", "on-branch"):
        return f"(answer in the session running it: {str(p.meta.get('session_id') or '')[:8] or 'see the view'})"
    return f"run {p.rel}"


def board_owner_rows(view: View, text: str, module: str | None = None) -> list[dict[str, Any]]:
    """Status Board clauses that say "owner" and name a prompt with no ``needs_owner`` (report only)."""
    aliases = dict(view.spec.get("module_aliases") or {})
    by_module: dict[str, list[pc.Prompt]] = {}
    for p in view.prompts:
        if p.id and not p.id.isdigit() and p.status not in pc.CLOSED and (not module or p.module == module):
            by_module.setdefault(p.module, []).append(p)
    out = []
    for name, row in board_rows(text):
        mod = row_module(name, set(by_module), aliases)
        if mod is None:
            continue
        for clause in _CLAUSE.split(row):
            if not re.search(r"\bowner\b", clause, re.IGNORECASE):
                continue
            for p in by_module[mod]:
                if not owner_ask(p) and re.search(rf"(?<![\w-]){re.escape(p.id)}(?![\w-])", clause):
                    out.append({"module": mod, "id": p.id, "status": p.status, "row": name, "clause": clause.strip()})
    return list({(r["module"], r["id"], r["clause"]): r for r in out}.values())


INBOX_GROUPS = (("decision", "Decisions"), ("deploy-ok", "Deploy OKs"), ("dependency", "Dependencies (session work: they wait on "
                "another prompt)"), ("proof", "Proofs (session work)"))


def cmd_inbox(view: View, args: argparse.Namespace) -> int:
    """Every open owner ask, by kind (CC18 Do 3), oldest first in each; a deploy OK on a deployed prompt was answered
    by that deploy and is listed last with the line that clears it."""
    asks = []
    for p in view.prompts:
        ask = owner_ask(p)
        if (not ask or ANSWERED.match(ask) or p.status in pc.CLOSED or (args.module and p.module != args.module)):
            continue
        since = _since(p)
        status, kind = view.status_of(p), ask_kind(ask)
        answered = kind == "deploy-ok" and status == "deployed"
        asks.append({"module": p.module, "id": p.id, "name": p.name, "rel": p.rel, "status": status, "ask": ask,
                     "kind": kind, "answered_by_deploy": answered, "cost": meta_str(p, "cost"), "updated": p.meta.get("updated"),
                     "waited_s": int(view.now - since) if since else None,
                     "paste": f'set {ref_of(p)} --needs-owner ""' if answered else paste_for(p)})
    asks.sort(key=lambda a: (-(a["waited_s"] or 0), a["rel"]))
    board: list[dict[str, Any]] = []
    rel = view.spec.get("status_board")
    if rel:
        try:
            board = board_owner_rows(view, (Path(str(view.spec["repo"])) / str(rel)).read_text(), args.module)
        except OSError:
            pass
    if args.json:
        print(json.dumps({"now": _iso(view.now), "asks": asks, "board": board}, indent=1, default=str))
        return 0
    ref_w = col_widths(view)[1]
    lines = [f"Owner inbox · {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')} · {len(asks)} open asks "
             "by kind, oldest first in each"]
    groups = [(title, [a for a in asks if a["kind"] == kind and not a["answered_by_deploy"]]) for kind, title in INBOX_GROUPS]
    groups.append(("Answered by the deploy (a deploy OK on a deployed prompt: paste the line to clear it)",
                   [a for a in asks if a["answered_by_deploy"]]))
    for title, rows in groups:
        if not rows:
            continue
        head, _, rest = title.partition(" (")
        lines += ["", f"{head} ({len(rows)})" + (f": {rest.rstrip(')')}" if rest else "")]
        for a in rows:
            waited = f"waited {age(a['waited_s'])}" if a["waited_s"] is not None else "waited ?"
            ref = f"{a['module']}/{a['id'] or a['name']}"
            lines += [f"  {ref:<{ref_w}} {a['status']} · {waited}" + (f" · cost: {a['cost']}" if a["cost"] else ""),
                      f"    asks: {a['ask']}", f"    {a['paste']}"]
    if board:
        lines += ["", f"Status Board clauses naming the owner for a prompt with no needs_owner ({len(board)}, report only)"]
        lines += [f"  {b['module']} {b['id']} ({b['status']}): «{fit(b['clause'], 100)}»" for b in board]
    print(wrap_text("\n".join(lines)))
    return 0


def _plan_inputs(view: View, args: argparse.Namespace) -> tuple[list[pc.Prompt], dict[str, Any], Any] | None:
    import prompt_deploy as pd

    try:
        umap = pd.load_map(view.spec)
    except (OSError, ValueError) as e:
        print(f"unit map unreadable: {e}", file=sys.stderr)
        return None
    if umap is None:
        print("no unit map: set prompts.unit_map in the tracker config (see docs/command-center.md)", file=sys.stderr)
        return None
    prompts = [p for p in view.prompts if not args.module or p.module == args.module]
    return prompts, umap, pd.history_for(view.spec)


def _proof_line(r: dict[str, Any]) -> str:
    what = r["proof"] or "(no proof: line and no live bullet under Done when)"
    return f"  {fit(r['module'] + ' ' + (r['id'] or r['name']), 22):<23}{r['rank']:<8}{fit(what, 110)}" + (
        f"  · cost: {r['cost']}" if r["cost"] else "")


def ship_lines(plan: dict[str, Any], umap: dict[str, Any], prod: list[str] | None, query: str | None) -> list[str]:
    """What would ship: Prompts, Migrations, Not proven tested (deploy-plan and deploy-ready print the same)."""
    import prompt_deploy as pd

    head = ", ".join(prod or [])
    lines = ["", "Prompts"]
    for e in plan["prompts"]:
        label = f"{e['module']} {e['id'] or e['name'].removesuffix('.md')}"
        shas = sha_cell(e["commits"]) or "-"
        tail = (f"waits: {', '.join(pd.compact(e['waits'], umap))}" if e["waits"] else
                "live: deploy-check --apply sets it deployed" if e["state"] == "live" else e["state"])
        lines.append(f"  {fit(label, 27):<28}{e['status']:<10}{shas} · {tail}" + (f" · {e['reason']}" if e.get("reason") else ""))
    lines += ["", "Migrations (apply BY HAND first, under the guards" + (f": {plan['migrate']}" if plan["migrate"] else "") + ")"]
    if plan["migrations"] and not prod:
        lines.append("  (alembic_version unread: " + ("its query failed" if query else "no `prod_revision` query in the "
                     "tracker config") + "; every migration that ships is listed)")
    todo = [m for m in plan["migrations"] if not m["applied_at_boot"] and not m["in_prod"]]
    lines += [f"  {m['file']}  ({m['module']} {m['id']}, {m['sha']})" for m in todo] or ["  none"]
    have = [m["file"] for m in plan["migrations"] if m["in_prod"] and not m["applied_at_boot"]]
    if have:
        lines.append(f"  (already in prod (alembic_version {head}): {', '.join(have)})")
    lines += [f"  (ran at boot, its units started after it landed: {m['file']}, {m['module']} {m['id']})"
              for m in plan["migrations"] if m["applied_at_boot"]]
    lines += ["", "Not proven tested (no passing verdict for what ships; `set … --tests <results file>`)"]
    lines += [f"  {fit(u['module'] + ' ' + (u['id'] or u['rel']), 22):<23}{u['why']}" for u in plan["untested"]] or ["  none"]
    return lines


def _build_plan(view: View, args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any], list[str] | None, Any] | None:
    """(plan, unit map, prod heads, the prod query), or None when the map is unreadable (printed)."""
    import prompt_plan as pp

    got = _plan_inputs(view, args)
    if got is None:
        return None
    prompts, umap, history = got
    query = view.spec.get("prod_revision")
    prod = pp.prod_revision(query)
    return pp.deploy_plan(prompts, umap, history, prod=prod, repo=str(view.spec["repo"])), umap, prod, query


def cmd_deploy_plan(view: View, args: argparse.Namespace) -> int:
    got = _build_plan(view, args)
    if got is None:
        return 2
    plan, umap, prod, query = got
    head = ", ".join(prod or [])
    if args.json:
        print(json.dumps({"now": _iso(view.now), "prod_revision": head or None, **plan}, indent=1, default=str))
        return 0
    lines = [f"Deploy plan · {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')} · {len(plan['prompts'])} prompts to ship "
             "· it prints, it runs nothing"]
    if plan["note"]:
        lines.append(f"note: {plan['note']}")
    lines += ship_lines(plan, umap, prod, query)
    lines += ["", "Guards (each must read as expected before the first restart)"]
    lines += [f"  {g['name']}: {g['command']}  → expect {g.get('expect', '')}" for g in plan["guards"] if not g.get("before")] or ["  none in the map"]
    lines += ["", "Restarts (one at a time, each proven before the next)"]
    for i, st in enumerate(plan["steps"], 1):
        for g in st["guards"]:
            lines.append(f"     guard first, {g['name']}: {g['command']}  → expect {g.get('expect', '')}")
        lines.append(f"  {i}. {st['unit']}")
        lines += [f"       {c}" for c in st["commands"]]
        lines += [f"       proof: {c}" for c in st["proof"]]
    if not plan["steps"]:
        lines.append("  none: every needed unit already runs these commits")
    lines += ["", f"Then: python3 {Path(__file__).resolve()} deploy-check --apply, and the proofs owed:"]
    lines += [_proof_line(r) for r in plan["proofs"]] or ["  none"]
    print("\n".join(lines))
    return 0


def _ready_lines(checks: list[dict[str, Any]], gap: list[dict[str, str]] | None = None) -> list[str]:
    """One line per check; under a verify WAIT, CC21's gap: the commits the next /verify must cover."""
    import prompt_ready as pr

    ok, waits = pr.verdict(checks)
    lines = []
    for c in checks:
        lines.append(f"OK  {c['name']}" + (f" ({c['detail']})" if c["detail"] else "") if c["ok"] else
                     f"WAIT: {c['name']}" + (f": {c['detail']}" if c["detail"] else ""))
        if c["name"] == "verify" and not c["ok"] and gap:
            lines += pr.gap_lines(gap)
    return lines + ["", "Deploy: OK" if ok else f"Deploy: WAIT ({len(waits)} reasons)"]


def _verify_gap(view: View, checks: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """CC21: the verify gap, read only when the verify check (if given) WAITs."""
    import prompt_ready as pr

    if checks is not None and all(c["ok"] for c in checks if c["name"] == "verify"):
        return []
    return pr.verify_gap(view.cfg, view.prompts)


def cmd_deploy_ready(view: View, args: argparse.Namespace) -> int:
    """Is a deploy safe now: the guards and ready checks (all reads), then what would ship. 0 OK, 1 WAIT, 2 no map."""
    import prompt_ready as pr
    import prompt_requests as pq

    if args.answer and not any(r["id"] == args.answer for r in pq.load()):
        print(f"--answer {args.answer}: no such deploy request (`requests --all` lists them)", file=sys.stderr)
        return 2
    got = _build_plan(view, args)
    if got is None:
        return 2
    plan, umap, prod, query = got
    asker = next((r.get("session") for r in pq.load() if r["id"] == args.answer), None) if args.answer else None
    checks = pr.ready(view, umap, plan, prod, also=[str(asker)] if asker else None)
    ok, waits = pr.verdict(checks)
    gap = _verify_gap(view, checks)
    answer = answer_request(view, args.answer, "OK" if ok else "WAIT: " + "; ".join(waits)) if args.answer else None
    if args.json:
        print(json.dumps({"now": _iso(view.now), "verdict": "OK" if ok else "WAIT", "waits": waits, "checks": checks,
                          "verify_gap": gap, "prod_revision": ", ".join(prod or []) or None, "plan": plan,
                          **({"answered": answer} if answer else {})}, indent=1, default=str))
        return 0 if ok else 1
    lines = [f"Deploy ready? · {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')} · {len(plan['prompts'])} prompts "
             "to ship · reads only", ""]
    lines += _ready_lines(checks, gap)
    lines += ship_lines(plan, umap, prod, query)
    lines += ["", "Units: " + (", ".join(st["unit"] for st in plan["steps"]) or "none to restart")]
    req = next((r for r in pq.load() if r["id"] == args.answer), None) if args.answer else None
    facts = request_lines(open_requests(view), req)
    if facts:
        lines += [""] + facts
    if answer:
        lines += ["", f"request {answer['id']} answered: {answer['verdict']}"
                  + (f" · tell {str(answer.get('session'))[:8]}" if answer.get("session") else "")]
    print("\n".join(lines))
    return 0 if ok else 1


def _remaining_steps(view: View, args: argparse.Namespace) -> list[dict[str, Any]]:
    """The plan's steps not yet live (rebuilt from the units' start times); [] when the plan is unreadable."""
    try:
        got = _build_plan(view, args)
    except Exception as e:  # noqa: BLE001 - called from a finally: never hide the run's own error
        print(f"remaining steps unreadable ({type(e).__name__}): the window closes", file=sys.stderr)
        return []
    return list(got[0]["steps"]) if got else []


def _steps_text(steps: list[dict[str, Any]]) -> str:
    n = len(steps)
    return f"{n} step{' remains' if n == 1 else 's remain'} ({', '.join(st['unit'] for st in steps)})"


def _end_window(view: View, args: argparse.Namespace, path: str | None, code: int, rerun: str, me: str) -> None:
    """CC36 Do 4: after ``--only`` or a failed step, the window stays open while plan steps remain (a rerun runs
    only those); after the last step it closes with "deploy done"."""
    if path is None:
        return
    left = _remaining_steps(view, args) if (args.only or code) else []
    if not left:
        close_window(view, path, done=code == 0)
        return
    minutes = window_minutes({"steps": left})
    until = datetime.fromtimestamp(time.time() + minutes * 60).astimezone()
    try:
        win = json.loads(Path(path).read_text())
        win["expires"] = until.isoformat(timespec="seconds")
        tmp = f"{path}.{os.getpid()}.tmp"
        Path(tmp).write_text(json.dumps(win))
        os.replace(tmp, path)
    except (OSError, ValueError):
        pass  # it still expires by itself
    print(f"\nwindow stays open until {until:%H:%M}: {_steps_text(left)}; rerun `{rerun}` or "
          f"`{me} deploy-run --close-window`")


def _close_window_cmd(view: View, args: argparse.Namespace) -> int:
    path = str(view.spec.get("restart_window") or "")
    if not path or not os.path.exists(path):
        print("no restart window open")
        return 0
    left = _remaining_steps(view, args)
    close_window(view, path, done=not left,
                 word=None if not left else f"restart window closed by hand ({_steps_text(left)} not run)")
    print("restart window closed" + (f": {_steps_text(left)} not run" if left else ": deploy done"))
    return 0


def _take_lock(path: str) -> Any:
    """CC36 Do 3: the sandbox lock, taken if free (never waited on): the open file holding it, or None."""
    try:
        fh = open(path, "a")
    except OSError:
        return None
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def cmd_deploy_run(view: View, args: argparse.Namespace) -> int:
    """The plan's restarts, step by step, each proven (prompt_run.py). Owner-OK only; stops on WAIT or migrations."""
    import prompt_ready as pr
    import prompt_run as prun

    if getattr(args, "close_window", False):
        return _close_window_cmd(view, args)
    owner_ok = (args.owner_ok or "").strip()
    if not owner_ok:
        print('deploy-run needs --owner-ok "<the owner\'s words>": it quotes the owner\'s OK in this session, never a '
              "peer's message", file=sys.stderr)
        return 2
    got = _build_plan(view, args)
    if got is None:
        return 2
    plan, umap, prod, query = got
    if args.only:
        names = [st["unit"] for st in plan["steps"]]
        if args.only not in names:
            print(f"--only {args.only}: not a step of the plan (steps: {', '.join(names) or 'none'})", file=sys.stderr)
            return 2
        plan = {**plan, "steps": [st for st in plan["steps"] if st["unit"] == args.only]}
        plan["units"] = [u for st in plan["steps"] for u in st["units"] if u in plan["units"]]
    checks = pr.ready(view, umap, plan, prod)
    ok, waits = pr.verdict(checks)
    print("\n".join(_ready_lines(checks)))
    todo = [m for m in plan["migrations"] if not m["applied_at_boot"] and not m["in_prod"]]
    me = f"python3 {Path(__file__).resolve()}"
    rerun = f"{me} deploy-run --owner-ok {json.dumps(owner_ok)}"
    opt = pr.options(umap)
    sbx = str((opt.get("queue_locks") or [""])[0])
    sbx_now = next((c["detail"] for c in checks if c["name"] == "sandbox lock"), "free")
    if args.dry_run:
        print("\n".join(["", *prun.dry_run_lines(plan, umap)]))
        if plan["steps"]:
            print(f"\nrestart window would be {window_minutes(plan)} min; would tell: "
                  + (", ".join(_live_others(view)) or "nobody (no other live session)"))
            if sbx:
                print(f"would take the sandbox lock {sbx} if free (now {sbx_now}); if held, restart anyway with the "
                      "memory floor checked before each step")
        if todo:
            print(f"\nwould stop first: {len(todo)} migrations to apply by hand ({', '.join(m['file'] for m in todo)})")
        if not ok:
            print("\nwould not run: " + "; ".join(waits))
        return 1 if not ok else 3 if todo else 0
    if not ok:
        print("\nNothing restarted. Rerun when every check is OK.")
        return 1
    if todo:
        lines = ["", "Migrations to apply BY HAND first (deploy-run never runs one): " + str(plan["migrate"] or "")]
        lines += [f"  {m['file']}  ({m['module']} {m['id']}, {m['sha']})" for m in todo]
        lines += ["", f"Then rerun: {rerun}" + (f" --only {args.only}" if args.only else "")]
        print("\n".join(lines))
        return 3
    if not plan["steps"]:
        print("\nnothing to restart: every needed unit already runs these commits")
        return _deploy_run_tail(view, args, umap, None)
    held = _take_lock(sbx) if sbx else None
    before = None
    if sbx and held is not None:
        print(f"\nsandbox lock taken ({sbx}): no new sandbox starts during this restart")
    elif sbx:
        who = sbx_now if sbx_now.startswith("held by") else "held by another process"
        print(f"\nsandbox lock {who}: restarting anyway; memory floor checked before each step")
        floor = int(opt.get("min_available_mb") or 0)

        def floor_check(st: dict[str, Any]) -> str | None:
            c = pr.memory(floor)
            return None if c["ok"] else f"memory below the floor before {st['unit']}: {c['detail']}"
        before = floor_check if floor else None
    window = open_window(view, owner_ok, plan["units"], window_minutes(plan))
    code = 1
    try:
        print("")
        try:
            code, rec = prun.execute(plan, umap, str(view.spec["repo"]), owner_ok, before_step=before)
        finally:
            if held is not None:
                held.close()  # the sandbox lock: queued runs go on
        if code:
            print(f"\nThen: fix it, `{me} deploy-plan`, and rerun `{rerun}` (it runs only the steps not yet live; the "
                  f"window stays open), or `{me} deploy-run --close-window` to give up.")
            return code
        return _deploy_run_tail(view, args, umap, rec)
    finally:
        _end_window(view, args, window, code, rerun, me)


def _deploy_run_tail(view: View, args: argparse.Namespace, umap: dict, rec: dict | None) -> int:
    import prompt_run as prun

    rels: list[str] = []
    try:
        import prompt_deploy as pd

        prompts = [p for p in view.prompts if not args.module or p.module == args.module]
        history = pd.history_for(view.spec)
        rels = apply_live(view, pd.check(prompts, umap, history), args.no_commit)
    finally:
        if rec is not None:
            prun.finish(rec, rels)
    close_requests(view, rels, rec["id"] if rec else None)
    if rec is not None:
        print("")
        for st in rec["steps"]:
            starts = [p["out"] for p in st["proofs"] if p["out"].startswith("started ")]
            print(f"  {st['unit']}: {'; '.join(starts)}")
    lines = tell_lines(view, rels)
    if lines:
        print("\n" + "\n".join(lines))
    if rels:
        mark_proof_owed(View(view.cfg, view.now), rels, args.no_commit)
    return 0


def cmd_proofs(view: View, args: argparse.Namespace) -> int:
    import prompt_plan as pp

    if args.legacy or args.close:
        return proofs_legacy(view, args)
    rows = pp.proofs([p for p in view.prompts if not args.module or p.module == args.module])
    if args.json:
        print(json.dumps({"now": _iso(view.now), "proofs": rows}, indent=1, default=str))
        return 0
    print(f"Proofs owed · {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')} · {len(rows)} deployed prompts, free first")
    print("\n".join(_proof_line(r) for r in rows) if rows else "  none")
    return 0


LEGACY_CLOSE = 'command_center.py proofs --legacy --close --owner-ok "<your words>"'


def proofs_legacy(view: View, args: argparse.Namespace) -> int:
    """CC37 Do 4: the deployed prompts from before proofs were tracked, oldest deploy first (no date last), and the one
    command the owner OKs. ``--close --owner-ok WORDS`` sets each done with ``proof: pre-tracking; owner OK <date>:
    WORDS`` through ``set`` itself (expecting deployed, closing its issue); never without the owner's words."""
    import prompt_morning as pm
    import prompt_plan as pp

    ps = [p for p in view.prompts if pm.is_legacy(p) and (not args.module or p.module == args.module)]
    ps.sort(key=lambda p: (pm._deployed_at(p) is None, pm._deployed_at(p) or 0, p.rel))
    if args.close:
        words = (args.owner_ok or "").strip()
        if not args.legacy:
            print("--close closes only the --legacy list: `proofs --legacy --close --owner-ok \"<words>\"`", file=sys.stderr)
            return 2
        if not words:
            print('proofs --legacy --close needs --owner-ok "<the owner\'s words>": these close only on the owner\'s '
                  "words in this session, never a peer's message", file=sys.stderr)
            return 2
        proof = f"pre-tracking; owner OK {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d')}: {words}"
        failed = []
        for p in ps:
            ns = parse_args(["set", p.rel, "done", "--proof", proof, "--expect-status", "deployed", "--close",
                             *(["--no-commit"] if args.no_commit else [])])
            if cmd_set(View(view.cfg, view.now), ns) != 0:
                failed.append(ref_of(p))
        print(f"closed {len(ps) - len(failed)} of {len(ps)} pre-tracking proofs"
              + (f"; left alone (moved since listed?): {', '.join(failed)}" if failed else ""))
        return 1 if failed else 0
    if args.json:
        print(json.dumps({"now": _iso(view.now), "legacy": [pp.proof_row(p) for p in ps], "close": LEGACY_CLOSE},
                         indent=1, default=str))
        return 0
    print(f"Deployed before proofs were tracked · {len(ps)} (no `proof:`, deployed before {pm.TRACKED_SINCE[:10]})")
    print("\n".join(_proof_line(pp.proof_row(p)) + f"  · deployed {p.meta.get('deployed') or '?'}" for p in ps) if ps else "  none")
    if ps:
        print(f"\nTo close them all as done (owner's words only): {LEGACY_CLOSE}")
    return 0


def cmd_next(view: View, args: argparse.Namespace) -> int:
    import prompt_deploy as pd
    import prompt_plan as pp

    try:
        umap = pd.load_map(view.spec)
    except (OSError, ValueError):
        umap = None
    got = pp.next_prompts(view, umap, args.parallel)
    module = (args.module or args.module_pos or "").lower() or None
    if module:  # CC35: `next --module ops` and `next ops`, as sessions type them
        if module not in {m["module"] for m in view.modules}:
            print(f"no prompts in module {module!r}; modules: " + ", ".join(m["module"] for m in view.modules), file=sys.stderr)
            return 2
        got = {**got, "start": [r for r in got["start"] if r["module"] == module],
               "held": [r for r in got["held"] if r["module"] == module]}
    if args.json:
        print(json.dumps({"now": _iso(view.now), **got}, indent=1, default=str))
        return 0
    ref_w = col_widths(view)[1]
    lines = [f"Can start now ({len(got['start'])}" + (", in parallel)" if args.parallel else ", first per module)")]
    lines += [f"  {fit(r['module'] + '/' + (r['id'] or r['name']), ref_w - 1):<{ref_w}}{r['paste']}" for r in got["start"]] or ["  none"]
    lines += ["", f"Held back ({len(got['held'])})"]
    lines += [f"  {fit(r['module'] + '/' + (r['id'] or r['name']), ref_w - 1):<{ref_w}}{r['why']}" for r in got["held"]] or ["  none"]
    vague = [(t, r["id"] or r["name"]) for r in got["start"] + got["held"] for t in r.get("unresolved") or []]
    if vague:  # CC38: a name matching 2+ files is never guessed, so its overlaps are not checked; say so once
        shown = ", ".join(f"{t} ({ref})" for t, ref in vague[:3]) + (f", +{len(vague) - 3} more" if len(vague) > 3 else "")
        lines += ["", f"Not checked ({len(vague)} names match 2+ files): {shown}"]
    if umap is None:
        lines += ["", "no unit map: unit overlap not checked"]
    print(wrap_text("\n".join(lines)))
    return 0


def cmd_top(view: View, args: argparse.Namespace) -> int:
    """The most important open prompts across all modules, each with why it ranked there (CC16). Reads only."""
    module = (args.module or args.module_pos or "").lower() or None
    if module and module not in {m["module"] for m in view.modules}:
        print(f"no prompts in module {module!r}; modules: " + ", ".join(m["module"] for m in view.modules), file=sys.stderr)
        return 2
    got = _top_rows(view, module)
    rows = got["top"][:args.n]
    if args.json:
        print(json.dumps({"now": _iso(view.now), **got, "top": rows}, indent=1, default=str))
        return 0
    lines = [f"Top {len(rows)} of {got['total']} open prompts · {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')}"
             + (f" · {got['running']} running not ranked" if got["running"] else "")]
    lines += [top_line(r, col_widths(view)[1]) for r in rows]
    print(wrap_text("\n".join(lines if rows else lines + ["  none"])))
    return 0


def morning_header(view: View) -> str | None:
    """CC29: the /cc card line when today's morning report exists."""
    import prompt_morning as pm

    try:
        return pm.header_line(view)
    except Exception:  # noqa: BLE001 - one header line never breaks the view (a CC26 row did break --html)
        return None


# --- the morning: proof sweep and report (CC29) ---------------------------------------------------------------


def _create_issue(view: View, title: str, body: str) -> str:
    """``gh issue create``; the new issue's number, or "" (printed: create it yourself)."""
    try:
        out = pi.gh(str(view.spec["repo"]), "issue", "create", "--title", title, "--body", body)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"issue NOT created ({type(e).__name__}); create it yourself: {title}", file=sys.stderr)
        return ""
    m = re.search(r"/issues/(\d+)", out or "")
    return m.group(1) if m else ""


def cmd_proof_sweep(view: View, args: argparse.Namespace) -> int:
    """CC29 Do 4: write today's ``Ops-PS<yyyymmdd>-Proof-Sweep.md`` (every deployed prompt, oldest first) + its issue;
    an older sweep still pending is superseded by it. A sweep a session has claimed is never rewritten."""
    import prompt_morning as pm

    date = args.date or pm.day_of(view.now)
    same = next((p for p in view.prompts if pm.is_sweep(p) and pm.sweep_date(p) == date), None)
    if same and same.status != "pending":
        print(f"{same.rel} is {same.status}: a session has it, so it is not regenerated", file=sys.stderr)
        return 1
    rel = same.rel if same else pm.sweep_rel(view, date)
    issue = str(same.meta.get("issue") or "") if same else ""
    rows = pm.sweep_rows(view)
    if args.dry_run:
        print(pm.build_sweep(view, date, issue or None))
        return 0
    sid = pm.sweep_id(date)
    if not issue and not args.no_issue:
        issue = _create_issue(view, f"[Ops] {sid}: morning proof sweep {date}",
                              f"Generated prompt `{rel}` (CC29): {len(rows)} deployed prompts to prove live, oldest first.")
    path = Path(str(view.spec["repo"])) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pm.build_sweep(view, date, issue or None))
    print(f"{'rewrote' if same else 'wrote'} {rel}: {len(rows)} deployed prompts" + (f", issue #{issue}" if issue else ", no issue"))
    rels = [rel]
    for old in pm.open_sweeps(view):
        if old.rel == rel or old.status != "pending" or pm.sweep_date(old) >= date:
            continue
        try:
            pc.set_status(view.spec, old.rel, "superseded", notes=f"superseded by {rel}", expect={"status": ("pending",)})
        except (ValueError, OSError) as e:
            print(f"{old.rel}: left alone ({e})")
            continue
        rels += [old.rel, *(pc.place(view.spec, old.rel, "superseded")[1] if view.spec.get("status_folders") else [])]
        print(f"{old.module} {old.id or old.name}: pending → superseded (by {sid})")
        olds = pi.issues_of(old.meta)
        if olds and not args.no_issue:
            try:
                pi.gh(str(view.spec["repo"]), "issue", "close", str(olds[0]), "--comment",
                      f"Superseded by {sid}" + (f" (#{issue})" if issue else "") + f": `{rel}`")
            except (OSError, subprocess.SubprocessError) as e:
                print(f"#{olds[0]} NOT closed ({type(e).__name__}); close it yourself", file=sys.stderr)
    if not args.no_commit:  # a new file: a pathspec commit needs it in the index (this file only, never add -A)
        subprocess.run(["git", "-C", str(view.spec["repo"]), "add", "--", rel], capture_output=True, timeout=20)
    commit_change(view, ["ops"], rels, f"docs(prompts): ops {sid} proof sweep for {date} ({len(rows)} prompts)",
                  args.no_commit)
    return 0


def cmd_morning(view: View, args: argparse.Namespace) -> int:
    """CC29: the morning report (``--write`` → ``reports/morning/<date>.md``) or, with ``--summary``, the SessionStart
    text. Reads only, but for the report file."""
    import prompt_morning as pm

    date = args.date or pm.day_of(view.now)
    top = _top_rows(view)["top"]
    if args.summary:
        print(pm.session_summary(view, top, date))
        return 0
    night_date, night = pm.night_for(date)
    old = [it for it in needs_you(view) if it.get("escalated")]  # CC37 Do 2
    text = pm.build_report(view, date, top, night, fix_lines(view, night_date), request_rows(view), old)
    if not args.write:
        print(text, end="")
        return 0
    out = pm.report_path(date)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(f"wrote {out}")
    return 0


def fix_lines(view: View, night_date: str) -> list[str]:
    """CC29b: the report's line per fix prompt filed from that night."""
    import prompt_morning as pm

    out = []
    for p in view.prompts:
        words = str(p.meta.get("fix_for") or "").split()
        if p.meta.get("kind") == pm.FIX_KIND and len(words) >= 2 and words[1] == night_date:
            issues = pi.issues_of(p.meta)
            out.append(f"- Fix prompt **{p.module}/{p.id}** ({p.status}) for `{pm.fix_file(p)}`"
                       + (f", #{issues[0]}" if issues else "") + f": `run {Path(str(view.spec['repo'])) / p.rel}`")
    return out


def cmd_night_fixes(view: View, args: argparse.Namespace) -> int:
    """CC29b Do 1: one fix prompt (+ its issue) per NEW failure of the finished night, in the module of the prompt
    that brought it (else Ops); a test file that already has an open fix prompt is not filed twice."""
    import prompt_morning as pm

    if args.night:
        night_date, night = args.night, pm.load_nightly(args.night)
    else:
        night_date, night = pm.night_for(args.date or pm.day_of(view.now))
    if night is None:
        print(f"no night results for {night_date}: nothing to file")
        return 0
    if not pm.is_real_night(night):
        print(f"night {night_date} is {night.get('status') or 'not finished'}: only a finished night files fix prompts")
        return 0
    rows, skipped = pm.fix_rows(view, night, night_date)
    for why in skipped:
        print(f"skipped {why}")
    if not rows:
        print(f"night {night_date} ({night.get('verdict')}): no new failure to file")
        return 0
    if args.dry_run:
        for r in rows:
            print(pm.build_fix(r))
        return 0
    repo = Path(str(view.spec["repo"]))
    rels, modules = [], []
    for r in rows:
        issue = "" if args.no_issue else _create_issue(
            view, f"[{r['module'].title()}] {r['id']}: fix {r['file']} (new failure, night {night_date})",
            f"Generated fix prompt `{r['rel']}` (CC29b): `{r['file']}` failed on main in the night of {night_date}"
            + (f", brought by {r['brought_by'].get('prompt') or str(r['brought_by'].get('merge') or '?')[:9]}"
               if r["brought_by"] else "")
            + ".")
        path = repo / r["rel"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(pm.build_fix(r, issue or None))
        print(f"wrote {r['rel']}: {r['module']}/{r['id']} for {r['file']}" + (f", issue #{issue}" if issue else ", no issue"))
        rels.append(r["rel"])
        modules.append(r["module"])
    if not args.no_commit:  # new files: a pathspec commit needs them in the index (these files only, never add -A)
        subprocess.run(["git", "-C", str(repo), "add", "--", *rels], capture_output=True, timeout=20)
    commit_change(view, sorted(set(modules)), rels,
                  f"docs(prompts): {len(rows)} fix prompt{'s' if len(rows) != 1 else ''} from the night of {night_date}",
                  args.no_commit)
    return 0


def cmd_tidy(view: View, args: argparse.Namespace) -> int:
    """CC29b Do 3: ``sort``; remove landed, clean worktrees nobody uses (CC14's ``keep_reason``, plus: a live
    session's worktree stays) and leftover night sandbox copies; close stale deploy requests. Every KEEP says why."""
    import prompt_cleanup as pcl

    sort_args = argparse.Namespace(dry_run=args.dry_run, no_commit=args.no_commit)
    cmd_sort(view, sort_args)
    repos = [str(view.spec["repo"])] + [str(r["path"]) for r in view.spec.get("repos") or [] if r.get("path")]
    live = pc.live_session_ids(view.sessions, view.now)
    live_paths = {str(s.get(k)).rstrip("/") for s in view.sessions if str(s.get("session_id")) in live
                  for k in ("worktree", "last_cwd") if s.get(k)}
    rows = pcl.tidy_plan(repos, live_paths, pcl.prompt_refs(view.prompts),
                         sbx_root=str(view.spec.get("sbx_root") or pcl.SBX_ROOT), night_lock=NIGHT_LOCK)
    for r in rows:
        if r["action"] == "keep" or args.dry_run:
            verb = "KEEP  " if r["action"] == "keep" else "WOULD REMOVE"
            print(f"{verb} {r['kind']} {r['path']}" + (f" ({r['branch']})" if r.get("branch") else "") + f": {r['why']}")
    if not args.dry_run:
        freed = pcl.apply(rows)
        for repo in repos:
            pcl.git(repo, "worktree", "prune")
        print(f"tidy freed {freed / 1e9:.2f} GB")
        close_stale(view)
    else:
        stale = stale_requests(view)
        if stale:
            print("would close stale deploy requests: " + ", ".join(stale))
    return 0


NIGHT_LOCK = "/run/lock/neurogen-nightly.lock"


# --- owner holds and deploy requests (CC10) ------------------------------------------------------------------


def cmd_hold(view: View, args: argparse.Namespace) -> int:
    """``hold``: write ``hold: {owner, by, at}``; ``unhold``: remove it. A status commit either way; the prompt's
    deploy requests follow (open/answered → held, held → open)."""
    import prompt_ready as pr
    import prompt_requests as pq

    holding = args.cmd == "hold"
    quote = (args.owner or "").strip() if holding else ""
    if holding and not quote:
        print('hold needs --owner "<the owner\'s words>": it quotes the owner in this session, never a peer\'s message',
              file=sys.stderr)
        return 2
    try:
        p = find_prompt(view, args.ref)
    except LookupError as e:
        print(e, file=sys.stderr)
        return 2
    if not holding and pr.hold_quote(p.meta) is None:
        print(f"{p.module} {p.id or p.name} is not held", file=sys.stderr)
        return 2
    value = {"owner": quote, "by": pr.own_session() or "unknown", "at": _iso(view.now)} if holding else None
    with pc._PromptLock(pc._lock_dir(view.spec), p.rel):
        written = pc.write_meta(p.path, {"hold": value})
    if written is None:
        print(f"{p.rel} changed while writing; not written (run it again)", file=sys.stderr)
        return 2
    ref = f"{p.module}/{p.id or p.name}"
    states, to = (("open", "answered"), "held") if holding else (("held",), "open")
    moved = pq.update(lambda r: r.get("prompt") == ref and r.get("state") in states, {"state": to})
    print(f'{p.module} {p.id or p.name}: ' + (f'held by the owner ("{quote}")' if holding else "unheld")
          + (f"; {len(moved)} deploy requests → {to}" if moved else ""))
    commit_change(view, [p.module], [p.rel], f"docs(prompts): {p.module} {p.id or p.name} "
                  + ("held by the owner" if holding else "unheld"), args.no_commit)
    return 0


def _credits(text: str) -> float:
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of credits") from None
    if v < 0 or v != v or v == float("inf"):
        raise argparse.ArgumentTypeError("a proof cost is 0 or more credits")
    return v


def cmd_request(view: View, args: argparse.Namespace) -> int:
    import prompt_ready as pr
    import prompt_requests as pq

    try:
        p = find_prompt(view, args.ref)
    except LookupError as e:
        print(e, file=sys.stderr)
        return 2
    me = pr.own_session()
    target = cc_holder(view, me)
    with signals_held():  # CC35 Do 2: the queued row first, the verify gap and the page after
        row = pq.add(f"{p.module}/{p.id or p.name}", args.note, me, view.now,
                     verify=args.verify, proof_cost=args.proof_cost, target=target)
        quote = pr.hold_quote(p.meta)
        if quote is not None:
            row = pq.update(lambda r: r["id"] == row["id"], {"state": "held"})[0]
        print(f"written: request {row['id']} {row['prompt']} {row['state']}", flush=True)
        tail_start(f"request {row['id']}", None)
    print(f"request {row['id']}: {row['prompt']} ({p.status}) {row['state']} · {request_facts(row)}"
          + (f'; held by the owner ("{quote}")' if quote is not None else ""))
    if target:  # CC20 Do 1: one target, never whichever session happens to be open
        print(f"send to: {target['name']} (session {target['session'][:8]})")
        print(f'SendMessage it: "deploy request {row["prompt"]} {row["id"]}"')
    else:
        print("queued: the owner reads /cc (no live session holds it; send nothing)")
    if args.verify != "PASS":
        tail_step("verify-gap", lambda: print_verify_gap(view), say_done=False)
    return 0


def print_verify_gap(view: View) -> None:
    """CC21 Do 2: what the /verify a request lacks has to cover."""
    import prompt_ready as pr

    gap = _verify_gap(view)
    if gap:
        print("verify gap: unreadable ⚠ (git failed); run /verify to be safe:" if gap[0]["prompt"] == pr.UNREADABLE
              else f"verify gap: {pr.commits_word(len(gap))} on main {'needs' if len(gap) == 1 else 'need'} /verify:")
        print("\n".join(pr.gap_lines(gap, indent="  ")))


def cmd_requests(view: View, args: argparse.Namespace) -> int:
    import prompt_requests as pq

    if args.close_stale:
        if not close_stale(view):
            print("no stale deploy requests")
        return 0
    if args.close:
        return close_request(view, args.close, args.owner)
    stale = stale_requests(view)
    rows = [r for r in pq.load() if args.all or r.get("state") not in pq.CLOSED]
    if args.json:
        print(json.dumps({"now": _iso(view.now), "requests": [{**r, "stale": r["id"] in stale} for r in rows]},
                         indent=1, default=str))
        return 0
    ref_w = max(col_widths(view)[1], max((len(str(r.get("prompt"))) + 1 for r in rows), default=0))
    lines = [f"Deploy requests · {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')} · {len(rows)}"
             + (" (all)" if args.all else " not done") + ", oldest first"]
    for r in rows:
        tail = [x for x in (r["id"] in stale and f"stale (prompt {stale[r['id']]})", stale_answer(r, view.now),
                            request_facts(r), r.get("note"), r.get("verdict") and f"answered: {r['verdict']}",
                            r.get("deploy") and f"deploy {r['deploy']}") if x]
        lines.append(f"  {r['id']}  {str(r.get('state')):<9}{str(r.get('prompt')):<{ref_w}}{str(r.get('session') or '-')[:8]}"
                     f" · {r.get('ts')}" + "".join(f" · {x}" for x in tail))
    n = sum(r["id"] in stale for r in rows)
    if n:
        lines += ["", f"{n} stale (the prompt is deployed or done): `requests --close-stale` closes them"]
    print(wrap_text("\n".join(lines if rows else lines + ["  none"])))
    return 0


def close_request(view: View, rid: str, owner: str | None) -> int:
    """CC37 Do 3: ``requests --close <id> --owner "<words>"``: one request → done, quoting the owner in this session.
    Never without the words; an unknown id or one already done changes nothing."""
    import prompt_requests as pq

    words = (owner or "").strip()
    if not words:
        print('requests --close needs --owner "<the owner\'s words>": a request closes only on the owner\'s words '
              "in this session, never a peer's message", file=sys.stderr)
        return 2
    row = next((r for r in pq.load() if r["id"] == rid), None)
    if row is None or row.get("state") in pq.CLOSED:
        print(f"request {rid}: " + ("no such request" if row is None else "already done"), file=sys.stderr)
        return 2
    pq.update(lambda r: r["id"] == rid and r.get("state") not in pq.CLOSED,
              {"state": "done", "deploy": "closed by owner", "owner": words, "done_at": _iso(time.time())})
    print(f"written: request {rid} ({row.get('prompt')}) {row.get('state')} → done, closed by the owner (\"{words}\")")
    return 0


def answer_request(view: View, rid: str, verdict: str) -> dict[str, Any] | None:
    """deploy-ready's verdict on one request: open/answered → answered; a held or done one keeps its state."""
    import prompt_ready as pr
    import prompt_requests as pq

    got = pq.update(lambda r: r["id"] == rid, {"verdict": verdict, "answered_at": _iso(view.now),
                                                "answered_by": pr.own_session()})
    if got and got[0].get("state") in ("open", "answered"):
        got = pq.update(lambda r: r["id"] == rid, {"state": "answered"})
    return got[0] if got else None


def close_requests(view: View, rels: list[str], deploy_id: str | None) -> None:
    """deploy-run: every request for a prompt it set deployed → done, with the deploy's id."""
    import prompt_requests as pq

    by_rel = {p.rel: p for p in view.prompts}
    refs = {f"{p.module}/{p.id or p.name}" for p in (by_rel.get(r) for r in rels) if p is not None}
    if not refs:
        return
    done = pq.update(lambda r: r.get("prompt") in refs and r.get("state") not in pq.CLOSED,
                     {"state": "done", "deploy": deploy_id, "done_at": _iso(time.time())})
    if done:
        print(f"deploy requests done: {', '.join(r['id'] + ' (' + str(r['prompt']) + ')' for r in done)}")


# --- main ------------------------------------------------------------------------------------------------


def _positive_int(text: str) -> int:
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return n


def subcommand_help(name: str) -> str:
    """One subcommand's ``--help`` text (CC35: it shows the forms the README and skills use)."""
    return build_parser()[1][name].format_help()


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap, subs = build_parser()
    args = ap.parse_args(argv)
    if args.cmd == "top":  # CC35: `top 8 security`, `top security 8`, `top security`, `top 8`
        nums = [w for w in args.words if re.fullmatch(r"\d+", w)]
        names = [w for w in args.words if w not in nums]
        if len(nums) > 1 or len(names) > 1:
            subs["top"].error(f"top takes one count and one module at most, not {' '.join(args.words)!r}")
        try:
            args.n = _positive_int(nums[0]) if nums else 10
        except argparse.ArgumentTypeError as e:
            subs["top"].error(f"N {e}")
        args.module_pos = names[0] if names else None
    if args.cmd == "run":
        args.session = None
    if getattr(args, "progress", None) is not None:
        args.progress = " ".join(args.progress)  # CC35: `--progress 1/15 tests red` as separate words
    args.argv = list(argv)
    return args


def build_parser() -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--now", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd")
    view = sub.add_parser("view", help="(default) show the prompts")
    for parser in (ap, view):
        parser.add_argument("--module", help="one module's prompts")
        parser.add_argument("--all", action="store_true", help="every prompt of every module, incl. skipped")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--prompts", action="store_true", help="with --json: every prompt with its frontmatter")
        parser.add_argument("--board", action="store_true", help="regenerate the module README tables and the board")
        parser.add_argument("--html", action="store_true", help="write the HTML dashboard and print its path")
    s = sub.add_parser("set", help="set a prompt's status",
                       usage="%(prog)s <module/ID|ID|file|path> <status> [options]  "
                             "(e.g. set ops/CC35 on-main --commit SHA --tests DIR; set ops/CC35 running --progress 3/6 text)")
    s.add_argument("ref", help="ID, module/ID, file name or path")
    s.add_argument("status", choices=pc.STATUSES)
    s.add_argument("--commit", action="append", help="a sha (repeatable: every one is appended)")
    s.add_argument("--deployed")
    s.add_argument("--proof", help="what proves it live (writes `proof:`)")
    note_group = s.add_mutually_exclusive_group()
    note_group.add_argument("--notes", help="REPLACE the notes (the old ones are printed in full first)")
    note_group.add_argument("--add-note", dest="add_note", metavar="TEXT", help="append `YYYY-MM-DD: TEXT` to the notes (CC34)")
    s.add_argument("--expect-status", dest="expect_status", choices=pc.STATUSES,
                   help="refuse unless the prompt is still this status (CC34: decided on an older read)")
    s.add_argument("--force", metavar="WHY", help="allow a backward move (done/superseded/skipped/deployed/on-main → "
                   "running/pending, superseded → anything); WHY goes into notes (CC34)")
    verdict = s.add_mutually_exclusive_group()
    verdict.add_argument("--tests", metavar="FILE|DIR|TEXT",
                         help="a run_tests.py results .txt or --out .json (its SUMMARY must say OK), affected_tests' "
                              "DIR/results.json, a directory holding them (results.json, else the newest), or a verdict")
    verdict.add_argument("--no-tests", dest="no_tests", metavar="WHY", help="a landing with nothing to test (docs, config)")
    s.add_argument("--tested", metavar="SHA", help="with --tests: the commit tested (default: --commit, else its last commit)")
    s.add_argument("--progress", nargs="+", metavar="N[/M] [text]",
                   help="how far a running prompt is, e.g. --progress 3/6 text (the words after it are its text); "
                        "M defaults to its ## Do items")
    s.add_argument("--needs-owner", dest="needs_owner")
    s.add_argument("--clear", action="append", metavar="KEY", help="remove a frontmatter key (repeatable)")
    s.add_argument("--no-commit", action="store_true")
    s.add_argument("--comment", action="store_true", help="post one progress comment (status + commit) to its issue")
    s.add_argument("--close", action="store_true", help="close its issue with that comment (done/skipped/superseded)")
    s.add_argument("--no-comment", action="store_true",
                   help="don't post the automatic issue comment (on-main, deployed and done post one each, CC29)")
    s.add_argument("--no-deploy", dest="no_deploy", metavar="WHY",
                   help="done without deployed: docs or tooling no unit runs (writes `deployed: none: WHY`)")
    s.add_argument("--keep-worktree", dest="keep_worktree", action="store_true",
                   help="done/skipped/superseded: leave its worktrees, branches and sandbox copies")
    s.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="done/skipped/superseded: show what the clean-up would remove; write nothing")
    i = sub.add_parser("issues", help="prompts × GitHub issues: missing, unlinked, duplicates, state mismatches")
    i.add_argument("--module")
    i.add_argument("--fix", action="store_true", help="write the issue: keys it can match (never creates an issue)")
    i.add_argument("--no-commit", action="store_true")
    au = sub.add_parser("audit", help="data problems: no commit, todo left, folder vs status, ids, lower-case folders")
    au.add_argument("--module")
    mp = sub.add_parser("map-check", help="files a unit's entry imports that no unit-map rule for it matches; 0 none, 1 gaps")
    mp.add_argument("--unit", help="one deploy.entry unit")
    mp.add_argument("--map", help="another unit map file (repo-relative or absolute) instead of prompts.unit_map")
    mp.add_argument("--json", action="store_true")
    sub.add_parser("board-check", help="Status Board rows that say HELD/ON MAIN or DEPLOYED/LIVE against a prompt's status")
    bm = sub.add_parser("board-markers", help="add a generated Prompts: line to the first Status Board row per module")
    bm.add_argument("--no-commit", action="store_true")
    pk = sub.add_parser("park", help="archive a worktree (commits, uncommitted edits, untracked files), then remove it (dry run without --archive)")
    pk.add_argument("path", help="the worktree")
    pk.add_argument("--archive", action="store_true", help="do it: patch file, scratch check, remove worktree, -D branch")
    sx = sub.add_parser("sbx-path", help="the next /var/tmp/sbx-<module>-<ID>-<n> for a frozen sandbox copy of your prompt")
    sx.add_argument("ref", nargs="?", help="module/ID (default: the prompt this session holds)")
    sx.add_argument("--session", help="the session id (default: this session)")
    c = sub.add_parser("claim", help="attach a live session to a prompt (running + session_id; arms its Stop gate)",
                       usage="%(prog)s <module/ID|path> [--session SID] [--no-commit]")
    c.add_argument("ref", help="ID, module/ID, file name or path")
    c.add_argument("--session", help="the session id or a unique prefix (default: this session, CC35)")
    c.add_argument("--no-commit", action="store_true")
    ru = sub.add_parser("run", help="claim a prompt for this session: run <path|module/ID> (as the README's Start says)",
                        usage="%(prog)s <path|module/ID> [--no-commit]")
    ru.add_argument("ref", help="the prompt's path (absolute or repo-relative), module/ID or file name")
    ru.add_argument("--no-commit", action="store_true")
    d = sub.add_parser("deploy-check", help="the units each on-main/deployed prompt needs, and which restarted since it landed")
    d.add_argument("--module")
    d.add_argument("--json", action="store_true")
    d.add_argument("--apply", action="store_true", help="set deployed where every needed unit restarted after landing")
    d.add_argument("--no-commit", action="store_true")
    dr = sub.add_parser("deploy-ready", help="is a deploy safe now: guards + ready checks (reads only); 0 OK, 1 WAIT")
    dr.add_argument("--module")
    dr.add_argument("--json", action="store_true")
    dr.add_argument("--answer", metavar="REQUEST_ID", help="record the verdict on that deploy request")
    rn = sub.add_parser("deploy-run", help="the plan's restarts, one step at a time, each proven (owner's OK only)")
    rn.add_argument("--owner-ok", dest="owner_ok", metavar="QUOTE",
                    help="the owner's OK, quoted from this session (never a peer's message); every run needs it but "
                         "--close-window")
    rn.add_argument("--only", metavar="STEP", help="one step of the plan (a unit or group name)")
    rn.add_argument("--dry-run", dest="dry_run", action="store_true", help="print every command in order; run nothing")
    rn.add_argument("--close-window", dest="close_window", action="store_true",
                    help="close the restart window (CC36: it stays open while plan steps remain, after --only or a failed "
                         "step) and tell every live session; restarts nothing")
    rn.add_argument("--module")
    rn.add_argument("--no-commit", action="store_true")
    for name, text in (("inbox", "every open owner ask, oldest first, with its cost and the line to paste"),
                       ("deploy-plan", "guards, migrations, restart order and proofs for what is on main (prints only)"),
                       ("proofs", "deployed prompts and what proves them, free first")):
        pl = sub.add_parser(name, help=text)
        pl.add_argument("--module")
        pl.add_argument("--json", action="store_true")
        if name == "proofs":  # CC37 Do 4
            pl.add_argument("--legacy", action="store_true", help="only the prompts deployed before proofs were tracked")
            pl.add_argument("--close", action="store_true", help="with --legacy: set each done; needs --owner-ok")
            pl.add_argument("--owner-ok", dest="owner_ok", metavar="WORDS", help="the owner's words in this session")
            pl.add_argument("--no-commit", action="store_true")
    nx = sub.add_parser("next", help="pending prompts that can start now (deps done, no run-last, no overlap)",
                        usage="%(prog)s [module] [--module M] [--parallel] [--json]")
    nx.add_argument("module_pos", nargs="?", metavar="module", help="one module's prompts (as --module)")
    nx.add_argument("--module", help="one module's prompts")
    nx.add_argument("--parallel", action="store_true", help="every startable prompt, not just the first per module")
    nx.add_argument("--json", action="store_true")
    tp = sub.add_parser("top", help="the most important open prompts across all modules, with why (reads only)",
                        usage="%(prog)s [N] [module] [--module M] [--json]  (e.g. top 8 security)")
    tp.add_argument("words", nargs="*", metavar="N|module", help="how many (default 10) and/or one module, either order")
    tp.add_argument("--module")
    tp.add_argument("--json", action="store_true")
    ps = sub.add_parser("proof-sweep", help="write today's generated proof-sweep prompt (every deployed prompt) + its issue")
    ps.add_argument("--date", help="YYYY-MM-DD (default today)")
    ps.add_argument("--dry-run", action="store_true", help="print the prompt, write nothing")
    ps.add_argument("--no-issue", action="store_true", help="create no GitHub issue")
    ps.add_argument("--no-commit", action="store_true")
    nf = sub.add_parser("night-fixes", help="one fix prompt + issue per NEW failure of the finished night (CC29b)")
    nf.add_argument("--date", help="the morning, YYYY-MM-DD (default today: reads the night before)")
    nf.add_argument("--night", help="the night's own date (its JSON's name) instead of --date")
    nf.add_argument("--dry-run", action="store_true", help="print the prompts, write nothing")
    nf.add_argument("--no-issue", action="store_true", help="create no GitHub issue")
    nf.add_argument("--no-commit", action="store_true")
    td = sub.add_parser("tidy", help="sort; remove landed clean worktrees nobody uses and leftover night sbx copies; "
                                     "close stale deploy requests (CC29b)")
    td.add_argument("--dry-run", action="store_true", help="print what it would do, change nothing")
    td.add_argument("--no-commit", action="store_true")
    mo = sub.add_parser("morning", help="the morning report (prints; --write saves reports/morning/<date>.md)")
    mo.add_argument("--date", help="YYYY-MM-DD (default today)")
    mo.add_argument("--write", action="store_true")
    mo.add_argument("--summary", action="store_true", help="the session-start text instead")
    ho = sub.add_parser("hold", help="the owner holds a prompt: deploy-ready WAITs on it, deploy-run refuses it")
    ho.add_argument("ref", help="module/ID, ID or file name")
    ho.add_argument("--owner", required=True, metavar="QUOTE", help="the owner's words, quoted from this session")
    ho.add_argument("--no-commit", action="store_true")
    uh = sub.add_parser("unhold", help="remove the owner's hold (only on the owner's word)")
    uh.add_argument("ref", help="module/ID, ID or file name")
    uh.add_argument("--no-commit", action="store_true")
    rq = sub.add_parser("request", help="ask the /cc session for a deploy of a prompt (then message the session it names)")
    rq.add_argument("ref", help="module/ID, ID or file name")
    rq.add_argument("--note", help="what you need (units, timing)")
    rq.add_argument("--verify", required=True, choices=("PASS", "none", "diff-only"),
                    help="/verify on what ships: PASS, none, or diff-only (CC20)")
    rq.add_argument("--proof-cost", required=True, type=_credits, metavar="CREDITS",
                    help="this deploy's live proof, in credits (0 allowed; a separate build or run needs its own "
                         "owner OK, so it is not this cost) (CC20, CC36)")
    rs = sub.add_parser("requests", help="the deploy requests: open, answered, held (--all: done too)")
    rs.add_argument("--all", action="store_true")
    rs.add_argument("--json", action="store_true")
    rs.add_argument("--close-stale", action="store_true",
                    help="close every open/answered request whose prompt is deployed or done (state done, deploy: by status)")
    rs.add_argument("--close", metavar="ID", help="close this one request (state done); needs --owner (CC37)")
    rs.add_argument("--owner", metavar="WORDS", help="with --close: the owner's words in this session (CC37)")
    pp = sub.add_parser("prompts", help="full paths of the prompts filed in Pending/ or Completed/; 1 if any is misfiled")
    pp.add_argument("folder", choices=("pending", "completed"))
    pp.add_argument("--module")
    pp.add_argument("--status", action="append", choices=pc.STATUSES, help="only this status (repeatable)")
    so = sub.add_parser("sort", help="file every prompt under its module's Completed/ or Pending/ folder")
    so.add_argument("--dry-run", action="store_true")
    so.add_argument("--no-commit", action="store_true")
    m = sub.add_parser("migrate", help="move legacy prompt folders into the root, one folder per module")
    m.add_argument("--module")
    m.add_argument("--dry-run", action="store_true")
    m.add_argument("--force", action="store_true")
    return ap, dict(sub.choices)


def main(argv: list[str] | None = None) -> int:
    saved = {s: signal.getsignal(s) for s in KILL_SIGNALS} if _main_thread() else {}
    try:
        rc = _main(argv)
        sys.stdout.flush()
        return rc
    except BrokenPipeError:  # CC35 Do 5: `prompts pending | head` stops reading; end quietly
        with contextlib.suppress(OSError):
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        return 0
    finally:  # a tail's kill handlers end with the command (callers in-process keep theirs)
        for s, h in saved.items():
            with contextlib.suppress(TypeError, ValueError, OSError):
                signal.signal(s, h)


def _main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    now = datetime.fromisoformat(args.now).timestamp() if args.now else time.time()
    cfg = load_config()
    if not pc.prompts_cfg(cfg):
        print("No prompts config: add a 'prompts' block to the tracker config (see docs/command-center.md).", file=sys.stderr)
        return 2
    if args.cmd == "migrate":
        import prompt_migrate

        return prompt_migrate.main(cfg, args.module, args.dry_run, args.force)
    rc = _dispatch(View(cfg, now), args)
    if refreshes(args):  # CC35: bounded like every tail step; a slow page never holds a write's exit
        tail_step("page", lambda: refresh_html(cfg, now if args.now else time.time()) or True, say_done=False)
    return rc


# CC19 Do 3: the commands that change what the page shows rewrite it (when ``prompts.html`` is set)
REFRESHING = ("set", "claim", "run", "hold", "unhold", "request", "deploy-check", "deploy-run", "proof-sweep", "night-fixes",
              "tidy")


def refreshes(args: argparse.Namespace) -> bool:
    if args.cmd in ("requests", "proofs") and getattr(args, "close", None):  # CC37: the owner-OK'd closes write
        return True
    if args.cmd not in REFRESHING or getattr(args, "dry_run", False):
        return False
    return args.cmd != "deploy-check" or bool(getattr(args, "apply", False))


def html_path(spec: dict[str, Any]) -> Path:
    return Path(os.path.expanduser(str(spec.get("html") or (tracker_dir() / "command-center.html"))))


def refresh_html(cfg: dict[str, Any], now: float) -> Path | None:
    """Rewrite the page from a fresh view (the command just changed things), only when ``prompts.html`` is set.
    A failure says so on stderr and never changes the command's exit code."""
    spec = pc.prompts_cfg(cfg)
    if not spec or not spec.get("html"):
        return None
    try:
        out = html_path(spec)
        out.parent.mkdir(parents=True, exist_ok=True)
        write_if_changed(out, render_html(View(cfg, now)))
        return out
    except Exception as e:  # the page is a view: it never fails the command that changed the prompts
        print(f"command center page not rewritten: {e}", file=sys.stderr)
        return None


def _dispatch(view: View, args: argparse.Namespace) -> int:
    if args.cmd == "set":
        return cmd_set(view, args)
    if args.cmd == "sort":
        return cmd_sort(view, args)
    if args.cmd == "prompts":
        return cmd_prompts(view, args)
    if args.cmd == "park":
        return cmd_park(view, args)
    if args.cmd == "sbx-path":
        return cmd_sbx_path(view, args)
    if args.cmd in ("claim", "run"):
        return cmd_claim(view, args)
    if args.cmd == "deploy-check":
        return cmd_deploy_check(view, args)
    if args.cmd == "inbox":
        return cmd_inbox(view, args)
    if args.cmd == "deploy-plan":
        return cmd_deploy_plan(view, args)
    if args.cmd == "deploy-ready":
        return cmd_deploy_ready(view, args)
    if args.cmd == "deploy-run":
        return cmd_deploy_run(view, args)
    if args.cmd == "proofs":
        return cmd_proofs(view, args)
    if args.cmd == "next":
        return cmd_next(view, args)
    if args.cmd == "top":
        return cmd_top(view, args)
    if args.cmd == "proof-sweep":
        return cmd_proof_sweep(view, args)
    if args.cmd == "morning":
        return cmd_morning(view, args)
    if args.cmd == "night-fixes":
        return cmd_night_fixes(view, args)
    if args.cmd == "tidy":
        return cmd_tidy(view, args)
    if args.cmd == "issues":
        return cmd_issues(view, args)
    if args.cmd == "audit":
        return cmd_audit(view, args)
    if args.cmd == "map-check":
        return cmd_map_check(view, args)
    if args.cmd == "board-check":
        return cmd_board_check(view, args)
    if args.cmd == "board-markers":
        return cmd_board_markers(view, args)
    if args.cmd in ("hold", "unhold"):
        return cmd_hold(view, args)
    if args.cmd == "request":
        return cmd_request(view, args)
    if args.cmd == "requests":
        return cmd_requests(view, args)
    if args.board:
        changed, notes = regenerate(view)
        repo = Path(str(view.spec["repo"]))
        for n in notes:
            print(n)
        print("\n".join(str(c.relative_to(repo)) for c in changed) if changed else "nothing changed")
        return 0
    if args.html:
        out = html_path(view.spec)
        out.parent.mkdir(parents=True, exist_ok=True)
        write_if_changed(out, render_html(view))
        print(out)
        return 0
    if args.json:
        print(render_json(view, args.prompts))
        return 0
    if args.module or args.all:
        mods = [m for m in view.modules if args.all or m["module"] == args.module]
        if not mods:
            print(f"no prompts in module {args.module!r}; modules: " + ", ".join(m["module"] for m in view.modules), file=sys.stderr)
            return 2
        print(render_module(view, mods, args.all), end="")
        return 0
    print(render_terminal(view))
    return 0


if __name__ == "__main__":
    sys.exit(main())
