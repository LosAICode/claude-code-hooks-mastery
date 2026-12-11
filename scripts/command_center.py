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
                                          running: [--progress 3/6 text]; a sweep: [--cursor REF] (CC129)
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
    python3 scripts/command_center.py land-sweep [--date D] [--dry-run] [--no-issue] [--no-commit]  # today's generated land sweep (CC55)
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
from typing import Any, Callable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "utils"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cc_proxy  # noqa: E402  (CC111)
import host_role  # noqa: E402  (CC110)
import prompt_center as pc  # noqa: E402
import prompt_issues as pi  # noqa: E402
import session_feed  # noqa: E402  (CC138)
from session_tracker import _second_claim_warning, attach_prompt, load_config, release_prompt, tracker_dir  # noqa: E402
import cc_render  # noqa: E402  (CC39: every word the view prints)
from cc_render import (  # noqa: E402,F401  (CC39: moved there; still importable from here)
    WIDTH, _counted, _row, age, bar, cols, disk_header, doing, fit, item_label, model_short, module_line,
    needs_you_lines, session_line, session_what, top_line, usage_card, usage_parts, work_queue_lines, wrap, wrap_text)

cc_render.bind(sys.modules[__name__])

BEGIN, END = "<!-- status:begin -->", "<!-- status:end -->"
# CC18 Do 10: 114 columns + 6 single-space gaps = 120; the owner's ask, commits and notes go on a second line
COLUMNS = [("#", 4), ("id", 6), ("status", 16), ("session", 15), ("updated", 10), ("issue", 5), ("title", 58)]
TABLE_HEADER = "| # | Prompt | Status | Owner | Commit | Issue | Updated | Notes |\n|---|---|---|---|---|---|---|---|\n"
BOARD_HEADER = "| Module | Done | Progress | Running | Pending | Blocked |\n|---|---|---|---|---|---|\n"


# --- helpers ---------------------------------------------------------------------------------------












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


TRACKER_SKIP_S = 7 * 86400  # CC43 Do 4
HOLDERLESS = ("done", "deployed", "superseded", "skipped")  # statuses whose session_id names no holder
MID_STAGE = ("running", "on-branch")  # CC71: a holder that ended here lost work (on-main and later: handed off)


def run_cell(runs: list[dict[str, Any]]) -> str:
    live = [r for r in runs if r.get("live")]
    if live:
        return f"{live[0]['sid8']} {age(live[0]['age_s'])}"
    return f"{runs[0]['sid8']} {runs[0]['state']}" if runs else ""


class View:
    """Everything the renderers need, loaded once."""

    def __init__(self, cfg: dict[str, Any], now: float, all_sessions: bool = False) -> None:
        self.cfg, self.now = cfg, now
        self.spec = pc.prompts_cfg(cfg)
        self.prompts = pc.scan(cfg)
        d = tracker_dir()
        # CC43 Do 4: a tracker file unwritten for 7 days is not opened unless an open prompt names its session as
        # holder (a done or deployed prompt keeps its session_id: 11-14, 320 of them); --all opens every one
        named = {str(p.meta["session_id"]) for p in self.prompts if p.meta.get("session_id")
                 and str(p.meta.get("status") or p.status) not in HOLDERLESS}
        self.sessions = (pc.load_sessions(d, None if all_sessions else TRACKER_SKIP_S, keep=named, now=now)
                         if d.is_dir() else [])
        self._memo: dict[str, Any] = {}
        self.runs = pc.join(self.prompts, self.sessions, cfg, now, alive=self.alive)
        self.modules = pc.progress(self.prompts, self.runs, (self.spec or {}).get("project_order"))  # CC48
        waits = owner_waits(self)  # CC122: a stalled prompt whose session waits on the owner is not stalled
        for m in self.modules:
            m["waiting"] = [(p, waits[p.rel]) for p in m["stalled"] if p.rel in waits]
            m["stalled"] = [p for p in m["stalled"] if p.rel not in waits]

    # CC43 Do 3: each store is read once per view, on first use
    def _once(self, key: str, load: Callable[[], Any]) -> Any:
        if key not in self._memo:
            self._memo[key] = load()
        return self._memo[key]

    @property
    def claude_sessions(self) -> list[dict[str, Any]]:
        """Claude Code's live session files (``~/.claude/sessions``), scanned once (CC42: with the dead ones, so
        ``alive`` knows which sessions have a file at all)."""
        files = self._once("claude", lambda: pc.claude_sessions(with_dead=True))
        return [d for d in files if d.get("_alive")]

    @property
    def alive(self) -> dict[str, bool]:
        """CC42: {session id: process alive} for every session with a session file (``pc.is_live``)."""
        return self._once("alive", lambda: pc.states_of(self._once("claude", lambda: pc.claude_sessions(with_dead=True))))

    @property
    def live(self) -> set[str]:
        return self._once("live", lambda: pc.live_session_ids(self.sessions, self.now, alive=self.alive))

    @property
    def requests(self) -> list[dict[str, Any]]:
        """The deploy-request queue, read once; read again only when the file changed (a write in this command)."""
        import prompt_requests as pq

        try:
            st = pq.requests_path().stat()
            stamp: Any = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        got = self._memo.get("requests")
        if got is None or got[0] != stamp:
            got = self._memo["requests"] = (stamp, pq.load())
        return got[1]

    def unit_map(self) -> dict[str, Any] | None:
        """``prompt_deploy.load_map`` once (an error is not kept: the next call raises it again)."""
        import prompt_deploy as pd

        return self._once("unit_map", lambda: pd.load_map(self.spec))

    def runs_of(self, p: pc.Prompt) -> list[dict[str, Any]]:
        return self.runs.get(p.rel, [])

    def status_of(self, p: pc.Prompt) -> str:
        """The status shown and guarded on (CC41: the status written; ``stalled`` for a gone session's running one)."""
        return pc.effective_status(p, self.runs_of(p))

    def work_status_of(self, p: pc.Prompt) -> str:
        """For planning only: ``running`` also for a pending/blocked prompt a live session works on (``pc.work_status``)."""
        return pc.work_status(p, self.runs_of(p))


# --- terminal ----------------------------------------------------------------------------------------








def session_rows(view: View) -> list[dict[str, Any]]:
    """One row per live session, WAITING ON YOU first, then newest activity first (CC8: every live session is on the
    command center, whatever its prompt's status, or with a hint to claim one)."""
    alive, live = view.alive, view.live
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




GENERIC_WAIT = "Claude is waiting for your input"  # says no more than the row's WAITING ON YOU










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


WAITING_STATES = ("waiting_owner", "queued")  # CC122: the conductor's "asked the owner" and "answered, resumes"


def owner_waits(view: View) -> dict[str, dict[str, Any]]:
    """CC122 (live 12-06: comms/27, AFF2): a ``running`` prompt reads ``stalled`` once its session has no process, but
    a background session that filed an ask and ended its turn is waiting on the owner, not gone. {rel: {ask_id, kind,
    sid8, text}} for each stalled prompt whose holder (or the conductor's resumed copy of it) has an open ask on it, or
    whose conductor entry waits (``waiting_owner``) or is answered and queued to resume. A ``parked`` entry stays
    stalled. Reads the stores only when some prompt is stalled."""

    def load() -> dict[str, dict[str, Any]]:
        stalled = [p for p in view.prompts if p.meta.get("session_id") and view.status_of(p) == "stalled"]
        if not stalled:
            return {}
        import prompt_asks as pa
        import prompt_conduct as pcd

        asks, sessions = pa.open_asks(), pcd.load_state()["sessions"]
        out: dict[str, dict[str, Any]] = {}
        for p in stalled:
            ref, holder = ref_of(p), str(p.meta["session_id"])
            e = sessions.get(ref) or {}
            ids = {str(s) for s in [e.get("sid"), *(e.get("retired") or [])] if s}
            if holder not in ids:
                e, ids = {}, set()
            if e.get("state") == "parked":
                continue
            ids.add(holder)
            ask = next((a for a in asks if a.get("prompt") == ref and str(a.get("session_id") or "") in ids), None)
            if ask:
                sid8 = pcd.short_id(str(ask["session_id"]))
                out[p.rel] = {"ask_id": ask["id"], "kind": ask.get("kind") or "", "sid8": sid8,
                              "text": f"waits on the owner: {ask.get('kind') or ''} ask {ask['id']} (session {sid8})"}
            elif e.get("state") in WAITING_STATES:
                sid8 = pcd.short_id(str(e.get("sid") or holder))
                out[p.rel] = {"ask_id": None, "kind": e["state"], "sid8": sid8,
                              "text": f"its conductor session {sid8} waits on the owner"}
        return out

    return view._once("owner_waits", load)


def ref_of(p: pc.Prompt) -> str:
    return f"{p.module}/{p.id or p.name}"


def stale_requests(view: View) -> dict[str, str]:
    """CC18 Do 5: {request id: prompt status} for each open or answered request whose prompt is now deployed or done
    (answered by the status; only ``close_stale`` or ``deploy-run`` closes it)."""
    status = {ref_of(p).lower(): str(p.meta.get("status") or p.status) for p in view.prompts}
    out = {}
    for r in view.requests:
        st = status.get(str(r.get("prompt") or "").lower())
        if r.get("state") in ("open", "answered") and st in ("deployed", "done") and not is_follow_up(r):
            out[r["id"]] = st
    return out


def is_follow_up(r: dict[str, Any]) -> bool:
    """CC40 Do 7: an ops step ``deploy-run`` cannot do (a unit install); only ``requests --close`` closes one."""
    return r.get("kind") == "follow-up"


def open_requests(view: View) -> list[dict[str, Any]]:
    """The deploy requests still waiting on the owner: open and not stale, oldest first (a follow-up is no restart:
    ``follow_ups`` lists those)."""
    stale = stale_requests(view)
    return [r for r in view.requests if r.get("state") == "open" and r["id"] not in stale and not is_follow_up(r)]


def follow_ups() -> list[dict[str, Any]]:
    """CC40 Do 7: the open follow-up requests (hand steps), oldest first."""
    import prompt_requests as pq

    return [r for r in pq.load() if is_follow_up(r) and r.get("state") not in pq.REQUEST_CLOSED]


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
    by_status = stale_requests(view)
    out = []
    for r in view.requests:
        why = stale_answer(r, view.now)
        if why and r["id"] not in by_status:
            out.append({**r, "stale": why})
    return out


def request_rows(view: View) -> list[dict[str, Any]]:
    """CC37 Do 3: the morning report's open deploy requests: every open and answered one whose prompt is not deployed
    or done yet, oldest first, with its age, the units its prompt waits on, its facts and its stale text."""
    import prompt_deploy as pd
    import prompt_plan as pp

    by_status = stale_requests(view)
    reqs = [r for r in view.requests if r.get("state") in ("open", "answered") and r["id"] not in by_status]
    waits: dict[str, list[str]] | None = None
    if reqs:
        try:
            umap = view.unit_map()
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
    """CC37 Do 5: MEMORY.md over its cap (the usage cache's measure) as a Needs you row (CC39: data: ``kb``, ``cap``).
    Report only: nothing here ever writes a memory file."""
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
    return {"kind": "memory", "ref": "MEMORY.md", "rel": None, "age_s": None, "kb": kb, "cap": cap}


def restart_plan_row(view: View, reqs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """CC22 Do 2: the open requests as ONE Needs you row (the merged plan and its proofs, as data: CC39); None when
    the unit map is missing or unreadable (the caller falls back to one row per request)."""
    import prompt_deploy as pd
    import prompt_plan as pp

    try:
        umap = view.unit_map()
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
    since = min((s for s in (pc._parse_iso(r.get("ts")) for r in reqs) if s is not None), default=None)

    def proof(x: dict[str, Any]) -> dict[str, Any]:  # who asked and what they need: `requests` has each note whole
        mine = [r for r in reqs if str(r.get("prompt") or "") == x["prompt"]]
        return {"prompt": x["prompt"], "proof": x["proof"], "cost": x["proof_cost"],
                "asked_by": list(dict.fromkeys(str(r.get("session") or "-")[:8] for r in mine)),
                "notes": [str(r["note"]) for r in mine if r.get("note")]}

    return {"kind": "restart plan", "ref": ", ".join(m["prompts"]), "rel": None, "n": len(reqs),
            "requests": m["requests"], "units": m["units"], "unit_names": [short_unit(u, umap) for u in m["units"]],
            "also_ships": [short_unit(u, umap) for u in m["also_ships"]], "no_restart": list(m["no_restart"]),
            "guards": [g["name"] for g in m["guards"]], "proof_rows": [proof(x) for x in m["proofs"]],
            "age_s": int(view.now - since) if since is not None else None}


def restart_plan_item(view: View, reqs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """``restart_plan_row`` with its ``detail``, ``action`` and ``proofs`` texts (the pre-CC39 item)."""
    row = restart_plan_row(view, reqs)
    return cc_render.legacy_item(row) if row else None


def needs_you_rows(view: View, rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """CC18 Do 2: what only the owner can move, in order: open deploy requests, WAITING sessions, owner holds, blocked
    prompts, decisions (an open prompt's ``needs_owner`` of kind decision, not yet answered). A prompt shows once.
    CC37: answered requests nobody ran come after the open ones; a decision past 7 days (``escalated``) rises above
    the waiting sessions; a MEMORY.md over its cap is the last item. CC39: rows as data (``cc_render`` words them)."""
    import prompt_ready as pr

    rows = session_rows(view) if rows is None else rows
    live = view.live
    items: list[dict[str, Any]] = []

    def add(kind: str, ref: str, since: float | None, rel: str | None = None, **fields: Any) -> None:
        items.append({"kind": kind, "ref": ref, "rel": rel,
                      "age_s": int(view.now - since) if since is not None else None, **fields})

    gap = _verify_gap(view)
    if gap:  # CC21 Do 3: the one step that unblocks every queued restart, so it comes first
        add("verify", "main", None, summary=pr.gap_summary(gap))
    reqs = open_requests(view)
    merged = restart_plan_row(view, reqs) if reqs else None
    if merged:
        items.append(merged)
    for r in [] if merged else reqs:
        add("deploy request", str(r.get("prompt")), pc._parse_iso(r.get("ts")), id=r["id"],
            session=str(r.get("session") or "-")[:8], note=str(r.get("note") or ""), verify=r.get("verify"),
            proof_cost=r.get("proof_cost"))
    for r in answered_stale(view):  # CC37 Do 3: an answer nobody ran drops out of every other list
        add("stale request", str(r.get("prompt")), pc._parse_iso(r.get("ts")), id=r["id"], stale=r["stale"],
            verify=r.get("verify"), proof_cost=r.get("proof_cost"))
    waiting_at = len(items)
    current: set[str] | None = None
    for r in rows:
        if r["state"] != "WAITING ON YOU":
            continue
        q = r["prompt"]
        ref = f"{q['module']}/{q['id'] or q['rel'].rsplit('/', 1)[-1]}" if q else "(no prompt)"
        current = current_conductor_sids() if current is None else current
        add("waiting", ref, view.now - r["age_s"], q["rel"] if q else None, session=r["sid8"],
            waiting_on=r.get("waiting_on"), last_tool=r.get("last_tool"), attach=attach_line(view, r["sid8"], current))
    open_ps = [p for p in view.prompts if p.status not in pc.CLOSED]
    seen: set[str] = set()
    for p in open_ps:
        quote = pr.hold_quote(p.meta)
        if quote is not None:
            seen.add(p.rel)
            add("held", ref_of(p), _since(p), p.rel, quote=quote)
    todos: list[dict[str, Any]] = []
    for m in view.modules:
        for p in m["blocked"]:
            if p.rel in seen:
                continue
            seen.add(p.rel)
            if meta_str(p, "kind") == "owner-todo":  # CC46 Do 5: a carried owner item, grouped apart from decisions
                since = _since(p)
                todos.append({"kind": "owner-todo", "ref": ref_of(p), "rel": p.rel, "reason": owner_ask(p),
                              "parent": meta_str(p, "parent"), "session": live_sid(view, p, live),
                              "age_s": int(view.now - since) if since is not None else None})
                continue
            add("blocked", ref_of(p), _since(p), p.rel, reason=owner_ask(p) or meta_str(p, "notes"),
                session=live_sid(view, p, live))
    decisions = []
    for p in open_ps:
        ask = owner_ask(p)
        if p.rel in seen or not ask or ANSWERED.match(ask) or ask_kind(ask) != "decision":
            continue
        st, sid = view.status_of(p), live_sid(view, p, live)
        since = _since(p)
        old = since is not None and view.now - since >= DECISION_ESCALATE_S
        decisions.append((st == "deployed", -(view.now - since if since is not None else 0), {
            "kind": "decision", "ref": ref_of(p), "rel": p.rel, "status": st, "ask": ask, "session": sid,
            "age_s": int(view.now - since) if since is not None else None, "escalated": old}))
    ordered = [d for _, _, d in sorted(decisions, key=lambda x: x[:2])]
    # CC37 Do 2: a decision past 7 days rises above the waiting sessions (oldest first), the rest stay last
    items[waiting_at:waiting_at] = [d for d in ordered if d["escalated"]]
    items += [d for d in ordered if not d["escalated"]]
    items += sorted(todos, key=lambda t: -(t["age_s"] or 0))  # oldest first
    for f in filed_rows(view):  # CC78: one that starts by itself needs no tap
        if not f["auto"] and f["rel"] not in seen:
            add("filed", f["ref"], pc._parse_iso(f["at"]), f["rel"], title=f["title"], filed_by=f["filed_by"])
    mem = memory_item(view)
    if mem:  # CC37 Do 5: report only; /cc never edits memory
        items.append(mem)
    return items


NEEDS_CAP = 20  # CC67: Needs-you items on the approval page's board
HELD_REFS_CAP = 5  # CC67: the held refs each board item names
_HOLDER = re.compile(r"^(?:overlaps|shares units with) (\S+) (\S+) \(")  # the _OVERLAP parts of a held why
_WAITS = re.compile(r"^waits on (.+) \(not done\)$")


def held_refs(view: View, umap: dict[str, Any] | None = None) -> dict[str, list[str]]:
    """CC67 (owner 11-28): what each prompt really holds back, from ``next_prompts``' held rows. A held row is held by
    every prompt its ``why`` names (``overlaps`` / ``shares units with`` a busy one, ``waits on`` an unfinished one), and
    so by whatever holds those in turn (B6 waits on B5, M22W4 holds B5: M22W4 holds both). {ref: held refs, nearest
    first}, each held prompt once per holder."""
    import prompt_plan as pp

    rows = (pp.next_prompts(view, umap, True) if umap is not None else _next(view, True))["held"]
    by_key = {(p.module.lower(), str(p.id or p.name).lower()): ref_of(p) for p in view.prompts}
    edges: dict[str, list[str]] = {}
    for r in rows:
        held = by_key.get((str(r["module"]).lower(), str(r["id"] or r["name"]).lower()))
        for part in str(r.get("why") or "").split("; ") if held else ():
            m, w = _HOLDER.match(part), _WAITS.match(part)
            keys = ([(m.group(1).lower(), m.group(2).lower())] if m
                    else [pc.dep_key(r["module"], d) for d in w.group(1).split(", ")] if w else [])
            for key in keys:
                holder = by_key.get(key)
                if holder and holder != held and held not in edges.setdefault(holder, []):
                    edges[holder].append(held)
    out: dict[str, list[str]] = {}
    for holder, direct in edges.items():
        seen: list[str] = []
        todo = sorted(direct)
        while todo:
            x = todo.pop(0)
            if x != holder and x not in seen:
                seen.append(x)
                todo += sorted(edges.get(x, []))
        out[holder] = seen
    return out


def current_conductor_sids() -> set[str]:
    """The conductor's sessions by their current ids (``conductor_sids`` adds the retired ones)."""
    import prompt_conduct as pcd

    return {str(e.get("sid")) for e in pcd.load_state()["sessions"].values() if e.get("sid")}


def attach_line(view: View, sid8: str, current: set[str] | None = None) -> str:
    """Owner 12-03: the one line that opens a conductor session waiting on the owner in an SSH terminal
    (``claude attach``, from the conductor's folder: ``--bg`` trusts that exact folder only); "" for any other session,
    which ``claude attach`` cannot reach, and for a retired id (its session goes on under a new one). ``current``: the
    conductor's current sids (read from its state when None)."""
    import prompt_conduct as pcd

    sid8 = str(sid8 or "")
    current = current_conductor_sids() if current is None else current
    if not sid8 or not any(s.startswith(sid8) for s in current):
        return ""
    return f"cd {shlex.quote(str(pcd.config(view.spec)['cwd']))} && claude attach {shlex.quote(sid8)}"


def held_counts(view: View, umap: dict[str, Any] | None = None) -> dict[str, int]:
    """``held_refs`` as counts: {ref: how many prompts it holds back}."""
    return {k: len(v) for k, v in held_refs(view, umap).items()}


def _needs_do(row: dict[str, Any], repo: str, status: str = "") -> str:
    """CC67: the line the owner types for a Needs-you row, as ``cc_render.needs_you_block`` words it; "" when the row is
    answered elsewhere (in its session, by doing the item). CC99: it works when pasted into Claude Code: ``/cc`` (a
    shell's ``cc`` is the C compiler), one command, and ``set`` with the prompt's own ``status`` (it requires one)."""
    k, it = row["kind"], cc_render.legacy_item(row)
    if k == "waiting":
        return str(row.get("attach") or "")
    if k == "verify":
        return cc_render.VERIFY_ACTION.replace("then python3", "then in a terminal: python3")
    if k == "decision" and not row.get("session"):
        return f'/cc set {row["ref"]} {status or row["status"]} --needs-owner "answered: <your words>"'
    if k == "filed":
        return f"/cc accept {row['ref']}"
    if k in ("restart plan", "deploy request", "stale request", "held"):
        return "/cc " + it["action"]
    if k == "blocked" and row.get("rel") and not row.get("session"):
        # pasted into a Claude Code session (README "Start"); `cc run` in a shell would claim it for the shell
        return cc_render.run_line({"repo": repo}, row["rel"]).strip().removeprefix("→ ")
    return ""


# CC71: where a row that is not answered on the page is done, in one plain line
NEEDS_WHERE = {
    "verify": "In a terminal: run /verify on main.",
    "restart plan": "In the /cc terminal: a restart is never pressed on this page.",
    "deploy request": "In the /cc terminal.", "stale request": "In the /cc terminal.",
    "held": "In the /cc terminal: lift the hold.",
    "filed": "In the /cc terminal: accept, merge or drop it.",
    "blocked": "In a Claude Code session: paste the run line.",
    "waiting": "In its session's terminal.",
    "waiting attach": "In an SSH terminal: paste the line, answer it, then ← to leave (it keeps running).",
    "owner-todo": "By your hands, outside this page.",
    "memory": "In a terminal: trim MEMORY.md.",
    "deploy": "In the terminal, or wait for the next deploy window.",
    "decision": "Needs your hands (a key typed with !, a payment or another site): do it, then answer here.",
}
ARTIFACT_WHERE = "Answer it in the linked page: the session reads it from there."


def needs_answer_fields(kind: str, text: str, ref: str) -> dict[str, Any]:
    """CC71: ``answer`` (here | artifact | elsewhere), ``where`` (one plain line, "" when answered here), ``links``
    (https), ``quick`` (decision quick replies) and ``id`` (the page's ``needs/<id>`` doc) of one Needs-you row."""
    import prompt_sync as ps

    urls = [ps.redact(u) for u in ps.links(text)]
    how = ps.answer_where(kind, text, urls)
    where = ARTIFACT_WHERE if how == "artifact" else NEEDS_WHERE.get(kind, "In Claude Code: /cc") if how == "elsewhere" else ""
    return {"answer": how, "where": where, "links": urls, "quick": ps.quick(text) if kind == "decision" else [],
            "id": re.sub(r"[^A-Za-z0-9_-]", "_", ref)[:64]}


def needs_items(rows: list[dict[str, Any]], now: float, held: dict[str, list[str]], hand_sids: set[str], repo: str,
                titles: dict[str, str] | None = None,
                hand_refs: set[str] | None = None, statuses: dict[str, str] | None = None,
                whole: list[tuple[dict[str, Any], str]] | None = None) -> tuple[list[dict[str, Any]], int]:
    """CC67: ``needs_you_rows`` as the page's ``board.needs``: {kind, ref, title, why, at, blocks, held_refs, do}, at
    most ``NEEDS_CAP``, and the uncapped count. A waiting row whose session has a hand card is left out (the card is
    it). ``at`` is the minute the wait began (the rows carry only ``age_s``): the same on every tick, so an unchanged
    board hashes the same. ``held``: {ref lower: the refs it holds back} (``held_refs``); a restart plan holds the
    prompts it ships. CC99: ``statuses``: {ref: its frontmatter status}, for the ``set`` line; ``whole`` gets every
    row before the cap with its uncut text."""
    import prompt_sync as ps

    out = []
    texts: dict[int, str] = {}
    for r in rows:
        if r["kind"] == "waiting" and any(s.startswith(str(r.get("session") or "-")) for s in hand_sids):
            continue
        # round 7: a hand card's resume line leads to the session that asks it: one row is enough (a restart plan's
        # ref is a list of the prompts it ships, never one hand card's)
        if r["kind"] != "restart plan" and str(r["ref"]).lower() in (hand_refs or set()):
            continue
        age = r.get("age_s")
        at = _iso(float((now - age) // 60 * 60)) if age is not None else ""
        refs = ([x for x in str(r["ref"]).split(", ") if x] if r["kind"] == "restart plan"
                else held.get(str(r["ref"]).lower(), []))
        n = int(r.get("n") or 0) if r["kind"] == "restart plan" else len(refs)
        detail = cc_render.legacy_item({**r, "age_s": None})["detail"]
        ask = str(r.get("ask") or r.get("reason") or "")
        out.append({"kind": r["kind"], "ref": str(r["ref"]), "title": (titles or {}).get(str(r["ref"]), ""),
                    # no age in the words (a deploy request's "30m ago" changed the hash each tick: a billed sync);
                    # the page shows "waited X" from `at`
                    "why": ps.redact(detail)[:200], "at": at,
                    "blocks": n,
                    "held_refs": refs[:HELD_REFS_CAP], "do": ps.redact(_needs_do(r, repo, (statuses or {}).get(str(r["ref"]), ""))),
                    **needs_answer_fields(r["kind"], ask, str(r["ref"]))})
        if r["kind"] == "waiting" and r.get("attach"):
            out[-1]["where"] = NEEDS_WHERE["waiting attach"]
        texts[id(out[-1])] = ask or detail
    # the page's rank before the cap: most held back first, then the oldest wait, an unknown wait last; sorted() is
    # stable, so ties keep needs_you_rows' order and an unchanged board hashes the same
    out = sorted(out, key=lambda i: (-i["blocks"], i["at"] == "", i["at"]))
    if whole is not None:
        whole += [(i, texts[id(i)]) for i in out]
    return out[:NEEDS_CAP], len(out)


QUESTION_KINDS = ("decision", "blocked", "owner-todo")


def needs_all_block(whole: list[tuple[dict[str, Any], str]], extra: list[dict[str, Any]], view: View,
                    ready_refs: set[str]) -> list[dict[str, Any]]:
    """CC99: every Needs-you row, uncapped, as many as ``board.needs_total``: the board's row with its whole redacted
    ``text`` (for ``why``) and its ``parts`` (``prompt_sync.question_parts``; [] when it asks no question). ``extra``:
    the rows ``mark_ready`` and the failed deploy added. A ready row whose prompt has its own row too is ``dup``
    (``mark_ready`` looks only at the rows under the cap, and ``needs_total`` counts both)."""
    import prompt_sync as ps

    by_ref = {ref_of(p).lower(): p for p in view.prompts}
    own = {i["ref"].lower() for i, _ in whole}
    out = []
    for it, text, added in [(i, i["why"], True) for i in extra] + [(i, t, False) for i, t in whole]:
        ref = it["ref"].lower()
        kind = it["kind"] if it["kind"] in QUESTION_KINDS else ""
        if it["kind"] == "ready" and it["why"].startswith("needs owner") and ref in by_ref:
            kind, text = "decision", open_needs(by_ref[ref])
        text = ps.redact(text)
        row = {**{k: v for k, v in it.items() if k != "why"}, "text": text,
               "parts": ps.question_parts(kind, text) if kind else []}
        if ref in ready_refs:
            row["ready"] = True
        if added and ref in own:
            row["dup"] = True
        out.append(row)
    return out


DONE_RECENT_S = 7 * 86400


def done_recent(view: View) -> list[dict[str, Any]]:
    """CC99: the prompts set ``done`` in the last 7 days (by ``updated``), newest first; ``commit`` is the last one."""
    import prompt_sync as ps

    rows = []
    for p in view.prompts:
        at = pc._parse_iso(p.meta.get("updated")) if p.status == "done" else None
        if at is not None and view.now - at <= DONE_RECENT_S:
            rows.append((at, {"ref": ref_of(p), "title": ps.redact(p.title or p.name), "at": meta_str(p, "updated"),
                              "commit": commit_cell(p).split(", ")[-1].strip()[:40]}))
    return [r for _, r in sorted(rows, key=lambda x: -x[0])]


def needs_you(view: View, rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """``needs_you_rows`` with each row's ``detail`` and ``action`` texts (what ``inbox``, the morning and ``--json``
    have always read)."""
    return [cc_render.legacy_item(it) for it in needs_you_rows(view, rows)]


STALE_CLAIM_S = 86400  # CC43 Do 6: a running prompt whose holder ended this long ago


def stale_claims(view: View, edits: bool = True) -> list[dict[str, Any]]:
    """CC43 Do 6 (live 11-13: L28's holder had ended with its claim in place while L35 was stacked on it): each
    running prompt whose holder is not live and was last seen over a day ago (its prompt's ``updated`` when its
    tracker file is gone), oldest first, with its worktree's uncommitted-edit count (``edits``) and the line that
    takes it over. Report only: nothing here releases a claim or touches a worktree."""
    by_sid = {str(s["session_id"]): s for s in view.sessions}
    repos = {os.path.normpath(str(view.spec["repo"]))} | {os.path.normpath(str(r["path"]))
                                                           for r in view.spec.get("repos") or [] if r.get("path")}
    out, waits = [], owner_waits(view)
    for p in view.prompts:
        sid = str(p.meta.get("session_id") or "")
        if str(p.meta.get("status") or p.status) != "running" or not sid or sid in view.live or p.rel in waits:
            continue  # CC122: one waiting on the owner is no stale claim to take over
        s = by_sid.get(sid)
        seen = pc._parse_iso((s or {}).get("last_seen")) or pc._parse_iso(p.meta.get("updated"))
        if seen is None or view.now - seen <= STALE_CLAIM_S:
            continue
        wt = str((s or {}).get("worktree") or "").rstrip("/")
        wt = wt if wt and os.path.isdir(wt) and os.path.normpath(wt) not in repos else ""
        row = {"ref": ref_of(p), "prompt": p, "sid8": sid[:8], "ended_s": view.now - seen, "worktree": wt,
               "edits": None, "claim": f"command_center.py claim {ref_of(p)} --session <yours>"}
        if edits and wt:
            try:
                got = subprocess.run(["git", "-C", wt, "status", "--porcelain"], capture_output=True, text=True,
                                     timeout=20)
                row["edits"] = len(got.stdout.splitlines()) if got.returncode == 0 else None
            except (OSError, subprocess.SubprocessError):
                pass
        out.append(row)
    return sorted(out, key=lambda r: -r["ended_s"])


def stalled_facts(view: View, p: pc.Prompt, on_branch: bool = False) -> dict[str, Any]:
    """CC18 Do 7 / CC33: what a session can do with a stalled row, as data: ``land`` (on-branch 3 d+), ``pending``
    (nothing on it) or ``resume`` (with the linked worktree to park and what each tree holds)."""
    wt = next((str(r["worktree"]) for r in view.runs_of(p) if r.get("worktree")), None)
    if on_branch:
        # only a linked worktree (its .git is a file) is ever named: a session that worked in the live tree records
        # that tree, and `park` must never be pointed at it (live 11-06: "park /opt/neurogenserver --archive")
        return {"kind": "land", "linked": wt if wt and os.path.isfile(os.path.join(wt, ".git")) else None}
    work = prompt_work(view, p, wt)
    held = [w for w in work if w["ahead"] is None or w["edits"] is None or w["ahead"] or w["edits"]]
    if not held and not pc.commits_of(p.meta):
        return {"kind": "pending"}
    # CC33: never `pending` over work (live 11-13: AE1 had 7 edits, HF20 a branch 3 ahead); name what is there
    linked = next((w["path"] for w in held if w["path"] and os.path.isfile(os.path.join(w["path"], ".git"))), None)
    return {"kind": "resume", "linked": linked, "work": held}


def stalled_action(view: View, p: pc.Prompt, on_branch: bool = False) -> str:
    """CC18 Do 7: what a session does with a stalled row."""
    return cc_render.stalled_action_text(ref_of(p), stalled_facts(view, p, on_branch))


def next_flag(p: pc.Prompt) -> str:
    """The Next up tail: ⚑ for what the owner must answer, ``waits on …`` for a dependency note (CC18 Do 3)."""
    ask = owner_ask(p)
    return cc_render.next_flag(ask, ask_kind(ask) if ask else "")


def view_sections(view: View) -> dict[str, Any]:
    """CC19 Do 1: every section of the view, built once. CC39: as data; ``cc_render`` words the landing, ``work``,
    ``--full``, ``--json`` and ``--html`` from it, so they never drift."""
    rows = session_rows(view)
    items = needs_you_rows(view, rows)
    queue = work_queue(view)
    counts = session_counts(rows)
    rep = disk_report(view)
    usage = usage_view(view)
    for r in rows:  # CC24: context, model and cost today, as the refresher measured them
        r["usage"] = ((usage or {}).get("sessions") or {}).get(r["sid"])
    today_cost = ((usage or {}).get("summary") or {}).get("today_cost")
    mods = view.modules
    stalled = [{"module": m["module"], "prompt": p, "run": (view.runs_of(p) or [None])[0],
                "session8": str(p.meta.get("session_id") or "")[:8], "on_branch": False}
               for m in mods for p in m["stalled"]]
    stalled += [{"module": mod, "prompt": p, "days": secs // 86400, "tip": tip, "on_branch": True}
                for mod, p, tip, secs in stale_branches(view)]
    for s in stalled:
        s["facts"] = stalled_facts(view, s["prompt"], s["on_branch"])
    top = _top_rows(view)
    nxt = sorted(((m, owner_only_ask(m["next"])) for m in mods if m["next"]), key=lambda mo: bool(mo[1]))
    groups, total = parked_disk(rep) if rep else ([], 0)
    open_mods = [m for m in mods if m["finished"] < m["total"] or m["running"] or m.get("active")]
    busy = [m for m in mods if m["running"] or m["blocked"] or m["counts"].get("on-main")]
    hyg = usage["hygiene"] if usage else []
    reqs = open_requests(view)

    def ask_of(p: pc.Prompt) -> tuple[str, str]:
        ask = owner_ask(p)
        return ask, ask_kind(ask) if ask else ""

    return {
        "header": {"deploy": deploy_line(view), "plan": usage["line"] if usage else None,
                   "disk": {"report": rep, "hygiene": hyg}, "today_cost": today_cost,
                   "morning": morning_header(view), "morning_report": morning_report(view)},
        "needs_you": items,
        "flow": _flow(view),  # CC46: each open prompt in one stage
        "projects": landing_projects(view),  # CC48 Do 6
        "repo": str(view.spec["repo"]),  # CC45: the landing's run lines are absolute
        "open_requests": reqs,
        "sessions": rows,
        "session_counts": counts,
        "work_queue": {
            "counts": queue, "stalled": stalled,
            "waiting": [{"module": m["module"], "prompt": p, "wait": w} for m in mods for p, w in m["waiting"]],  # CC122
            "top": top["top"][:5], "top_all": top["top"], "top_total": top["total"],
            "next": [{"module": m["module"], "prompt": m["next"], **dict(zip(("ask", "ask_kind"), ask_of(m["next"])))}
                     for m, _ in nxt],
            "parked": [{"module": mod, "prompt": p, "tip": tip, "age_s": secs} for mod, p, tip, secs in parked(view)],
            "laptop": [{"module": p.module, "prompt": p, "branch": b} for p in view.prompts  # CC108
                       if (b := pc.laptop_hold(p.meta))],
            "proofs_owed": queue["proofs_owed"], "owed": owed_rows(view),
            "disk": {"groups": groups, "total": total}},
        "modules": {"open": open_mods, "finished": [m for m in mods if m not in open_mods], "busy": busy},
        "disk_report": rep,
        "usage": usage,
    }


def _flow(view: View, module: str | None = None) -> dict[str, Any]:
    import prompt_plan as pp

    return pp.flow(view, module)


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


def session_names(view: View) -> dict[str, str]:
    """{session id: the name SendMessage addresses it by} for each Claude Code session whose process is alive."""
    return {str(d["sessionId"]): str(d["name"]) for d in view.claude_sessions if d.get("name")}


def who(sid: str, names: dict[str, str], by_sid: dict[str, dict[str, Any]]) -> str:
    """CC26 Do 1: a session as SendMessage addresses it: its Claude Code name, else the tracker's, else ``[sid8]``."""
    return names.get(sid) or str((by_sid.get(sid) or {}).get("name") or "") or f"[{sid[:8]}]"


def notify(sid: str | None, kind: str, text: str, ref: str | None = None) -> bool:
    """CC40: write one message into ``sid``'s inbox (by session id: a rename never loses it). False, and nothing
    written, for no session, this process's own session, or a write that failed (the printed line still stands).
    CC115: a laptop session's (its snapshot or heartbeat lists it) goes to the desk's outbox, for the laptop to take."""
    import desk_bridge as bridge
    import prompt_inbox as pin
    import prompt_ready as pr

    sid = str(sid or "")
    if not sid:
        return False
    try:
        if sid in pr.own_session_ids():
            return False
        outbox = bridge.desk_dir() if sid in bridge.laptop_sids() else None
        if outbox:
            bridge.outbox_put(outbox, {"kind": "inbox", "sid": sid, "inbox_kind": kind, "text": text, "ref": ref})
            return True
        pin.send(sid, kind, text, ref=ref, frm=pr.own_session() or "command_center")
        return True
    except (OSError, ValueError):
        return False


DELIVERED = " (delivered to inbox)"


def cc_holder(view: View, exclude: str | None) -> dict[str, str] | None:
    """CC20 Do 1: the live session that holds /cc: the newest to run /cc, ``deploy-ready`` or ``deploy-run``
    (``cc_at``, set by the session tracker), alive and addressable, never the requester. None: nobody holds it.
    CC26 Do 4: ``prompts.deploy_coordinator``, when it names a live session, holds it; the requester is ``exclude``
    and every session this process runs under (its pid an ancestor), not only the env var's. CC42 Do 3: read through
    ``pc.deploy_coordinator`` (the restart gate's reader): ``{"session": "<id>"}`` by id, a legacy string by name,
    ``{"mode": "command-center"}`` names nobody (the newest /cc user holds it)."""
    import prompt_ready as pr

    live = view.live
    names = session_names(view)
    mine = pr.own_session_ids() | ({exclude} if exclude else set())
    coord = pc.deploy_coordinator(view.spec)
    for sid, name in sorted(names.items()):
        if sid in mine:  # names come from live session files only
            continue
        if (coord["session"] and sid.startswith(coord["session"])) or (coord["name"] and name == coord["name"]):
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
                         and r.get("state") in ("open", "answered") and not is_follow_up(r),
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










def _next(view: View, parallel: bool = False) -> dict[str, list[dict[str, Any]]]:
    """``next_prompts`` (first per module; ``parallel``: every startable one), with the unit map when one loads; once
    per view and mode (CC48: the landing's projects and its startable count both read it)."""
    import prompt_plan as pp

    def load() -> dict[str, list[dict[str, Any]]]:
        try:
            umap = view.unit_map()
        except (OSError, ValueError):
            umap = None
        return pp.next_prompts(view, umap, parallel)

    return view._once(f"next-{parallel}", load)


def work_queue(view: View, startable: int | None = None) -> dict[str, int]:
    """CC18 Do 8: what sessions do: running, stalled (incl. on-branch 3 d+), parked, proofs owed, startable."""
    import prompt_plan as pp

    return {"running": sum(view.work_status_of(p) == "running" for p in view.prompts),  # CC41: incl. a live pending one
            "stalled": sum(len(m["stalled"]) for m in view.modules) + len(stale_branches(view)),
            "stale_claims": len(stale_claims(view, edits=False)),  # CC43 Do 6
            "parked": len(parked(view)), "proofs_owed": len(pp.proofs(view.prompts)),
            "startable": len(_next(view)["start"]) if startable is None else startable}






def _top_rows(view: View, module: str | None = None) -> dict[str, Any]:
    import prompt_plan as pp
    import prompt_requests as pq

    # a request for a deployed prompt still lifts it here (CC16; `top_prompts` drops one answered OK): only the
    # Needs you count leaves stale requests out (CC18 Do 5)
    return pp.top_prompts(view, [r for r in view.requests if r.get("state") not in pq.REQUEST_CLOSED], owner_only_ask, module,
                          waits=deploy_waits(view))


def deploy_waits(view: View) -> dict[str, list[str]] | None:
    """CC46: ``module/id`` (lower) → the short names of the units each on-main prompt's commits need (git and the
    unit map only: the bare view runs no ``systemctl``, CC9; on-main means its restart has not happened yet). A
    deployed prompt is live already. None when there is no unit map or it cannot be read."""
    import prompt_deploy as pd

    def build() -> dict[str, list[str]] | None:
        try:
            umap = view.unit_map()
            if umap is None:
                return None
            history = pd.history_for(view.spec)
            out: dict[str, list[str]] = {}
            for p in view.prompts:
                if p.status != "on-main" or not p.has_frontmatter or p.legacy:
                    continue
                units: set[str] = set()
                for ref in pc.commits_of(p.meta):
                    got, _ = history.landing(ref)
                    if got and not got.get("repo"):  # another repo's commit needs none of this map's units
                        units |= pd.needs(got["files"], umap)[0]
                order = list(umap.get("order") or [])
                ranked = sorted(units, key=lambda u: (order.index(u) if u in order else len(order), u))
                out[f"{p.module}/{p.id or p.name}".lower()] = [short_unit(u, umap) for u in pd.compact(ranked, umap)]
            return out
        except (OSError, ValueError, KeyError):
            return None

    return view._once("deploy_waits", build)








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
            out.append({"path": wt["path"], "name": wt.get("branch") or os.path.basename(wt["path"]), "repo": repo,
                        **pcl.tree_work(repo, wt, main)})
        for b in refs:
            if b in on_tree or b == main or not pcl.is_prompts_tree({"path": "", "branch": b}, p.module, pid, fm_branch):
                continue
            count = pcl.git(repo, "rev-list", "--count", f"{main}..{b}")
            out.append({"path": None, "name": b, "edits": 0, "repo": repo,
                        "ahead": int(count.stdout) if count.returncode == 0 and count.stdout.strip().isdigit() else None})
    return out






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






PARKED_DISK_DAYS = 7
DISK_WARN = {"/": 85, "/var/tmp": 80}  # CC80: /var/tmp = /tmp, one 12 GB loop disk (99% on 11-29)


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
    mark_conductor_builds(view, out["sessions"])
    if ucfg.get("digest"):  # CC25: the hourly digest, for the --html card only
        d = uc.load(str(ucfg["digest"]))
        if d:
            out["digest"] = d
            out["digest_text"] = str(uc.digest_text_path(str(ucfg["digest"])))
    return out


def mark_conductor_builds(view: View, rows: dict[str, dict[str, Any]]) -> None:
    """CC133: a usage row whose session is a conductor session at stage ``build`` gains ``stage`` and the rule's
    ``build_effort`` (``prompt_conduct.config``), so ``usage_parts`` can mark a build off its effort. An unreadable
    conductor state or config marks nothing."""
    import prompt_conduct as pcd

    try:
        build_effort = str(pcd.config(view.spec).get("build_effort") or "")
        for e in pcd.load_state()["sessions"].values():
            row = rows.get(str(e.get("sid") or ""))
            if row is not None and e.get("stage") == "build":
                row.update(stage="build", build_effort=build_effort)
    except (AttributeError, TypeError, ValueError):
        return


def session_usage_rows(cache: dict[str, Any] | None, now: float) -> dict[str, dict[str, Any]]:
    """CC24: the cache's per-session rows, flat (``ctx``, ``model``, ``effort`` (CC133), ``cost_today``,
    ``code_edits``). A cache from another day keeps the context and model but drops the cost, which was yesterday's."""
    rows = (cache or {}).get("sessions")
    if not isinstance(rows, dict):
        return {}
    same_day = (cache or {}).get("today") == datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    out = {}
    for sid, s in rows.items():
        if not isinstance(s, dict):
            continue
        last = s.get("last") if isinstance(s.get("last"), dict) else {}
        out[str(sid)] = {"ctx": last.get("ctx"), "model": last.get("model"), "effort": str(last.get("effort") or ""),
                         "cost_today": s.get("cost_today") if same_day else None,
                         "code_edits": list(s.get("code_edits") or [])}
    return out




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
    got = deploy_ready_cheap(view)
    return got["line"] if got else None


def deploy_ready_cheap(view: View) -> dict[str, Any] | None:
    """``{ok, waits, line}``: the deploy-ready verdict from the cheap checks only (``deploy_line``'s; CC72: the desk's
    ``deploy_ready``). None without a unit map."""
    import prompt_ready as pr
    import prompt_run as prun

    try:
        umap = view.unit_map()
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
    line = ("Deploy: OK" if ok else f"Deploy: WAIT ({waits[0]})") + queue + (
        f" · last deploy {age(view.now - last)} ago" if last else " · last deploy never")
    return {"ok": ok, "waits": list(waits), "line": line}


def proofs_owed(view: View) -> list[dict[str, Any]]:
    """CC72 (CC71 reuses it): each deployed prompt that owes its proof, oldest first (``owed_rows``), by ref."""
    return [{"ref": f"{r['module']}/{r['prompt']}", "days": r["days"], "proof": r["proof"]} for r in owed_rows(view)]


_FAILED_AT = re.compile(r"^failed at (\S+?):\s*(.*)$", re.DOTALL)
_MEM_FLOOR = re.compile(r"memory below the floor before \S+: (\d+) MB available, needs (\d+)")


def _short_unit(unit: Any) -> str:
    return str(unit or "").removeprefix("neurogenserver-")


def last_deploy_board(rec: dict[str, Any] | None) -> dict[str, Any] | None:
    """CC71: the newest deploy-run record (``prompt_run.last_deploy_record``) as the board's ``last_deploy``: {id, ok,
    line, stopped, reason, restarted}. Nothing in it moves with the clock: a new record changes it, time does not."""
    if not rec:
        return None
    result = str(rec.get("result") or "")
    m = _FAILED_AT.match(result)
    if result == "ok" or not m:
        return {"id": str(rec.get("id") or ""), "ok": result == "ok", "stopped": "", "restarted": [],
                "reason": "" if result == "ok" else result[:160],
                "line": "last deploy OK" if result == "ok" else f"last deploy: {result[:120] or 'no result'}"}
    stopped = _short_unit(m.group(1))
    mem = _MEM_FLOOR.search(m.group(2))
    reason = f"memory {mem.group(1)} MB < {mem.group(2)}" if mem else " ".join(m.group(2).split())[:120]
    units = [str(u) for u in rec.get("units") or []]
    done = units[:units.index(m.group(1))] if m.group(1) in units else []
    out = {"id": str(rec.get("id") or ""), "ok": False, "stopped": stopped, "reason": reason,
           "restarted": [_short_unit(u) for u in done], "line": f"last deploy stopped at {stopped}: {reason}"}
    f = rec.get("failure")
    if isinstance(f, dict) and f.get("class"):  # CC137: records from before CC137 have none
        import prompt_run as prun

        out.update({"class": str(f["class"]), "continue": prun.continue_command(str(f["class"])),
                    "step": f"{f.get('step')} of {f.get('of')}" if f.get("step") else ""})
    return out


def deploy_needs_row(ld: dict[str, Any] | None) -> dict[str, Any] | None:
    """CC71 (owner 11-29: "I should be notified in the Approval Desk about the deploy failed"): while the newest deploy
    failed, a Needs-you row of kind ``deploy``: what restarted, where it stopped and why; the page adds the next
    window (from ``deploy_windows``, so the board never moves with the clock)."""
    if not ld or ld.get("ok"):
        return None
    done = ", ".join(ld.get("restarted") or []) or "nothing"
    why = f"Restarted {done}; stopped at {ld.get('stopped') or '?'}: {ld.get('reason') or 'see the record'}."
    if "memory" in str(ld.get("reason") or ""):
        why += " Close idle sessions to free memory before the next window."
    return {"kind": "deploy", "ref": f"deploy {ld.get('id') or ''}".strip(), "title": "The last deploy stopped",
            "why": why[:200], "at": "", "blocks": 0, "held_refs": [], "do": ld.get("continue") or "/cc deploy-ready",
            "answer": "elsewhere",
            "where": NEEDS_WHERE["deploy"], "links": [], "quick": [], "id": "deploy"}


def deploy_asked() -> dict[str, Any] | None:
    """CC75: the newest Request deploy press since the last deploy record, ``{at, line}``; None once a deploy ran."""
    import prompt_requests as pq
    import prompt_run as prun

    asks = pq.desk_asks(prun.last_deploy())
    return {"at": _iso(asks[-1]["at"]), "line": pq.desk_ask_line(asks[-1]), "n": len(asks)} if asks else None


def desk_extras(view: View) -> tuple[dict[str, Any], list[str]]:
    """CC72: what ``board.json`` carries beside the board: status per module, proofs owed, the last deploy and the
    deploy-ready verdict (cheap checks). A part that fails is None and named; it never stops the write."""
    import prompt_run as prun

    parts: dict[str, Callable[[], Any]] = {
        "modules": lambda: project_summaries(view), "proofs_owed": lambda: proofs_owed(view),
        "last_deploy": prun.last_deploy_record, "deploy_ready": lambda: deploy_ready_cheap(view),
        "deploy_asked": deploy_asked}
    out: dict[str, Any] = {}
    errs = []
    for k, f in parts.items():
        try:
            out[k] = f()
        except Exception as e:  # noqa: BLE001 - one part never stops the board
            out[k] = None
            errs.append(f"{k} unreadable ({type(e).__name__})")
    return out, errs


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
            label = pc.status_label(p, view.runs_of(p), view.live, short=True)  # CC41 Do 7: `deployed · session live`, never `running`
            cells = [p.order or "", p.id or "", label + progress_tail(p).replace("  ", " "), run_cell(view.runs_of(p)),
                     meta_str(p, "updated")[:10], issues, p.title or p.name]
            out.append(" ".join(fit(c, w).ljust(w) for c, (_, w) in zip(cells, COLUMNS)).rstrip())
            wide = issues if len(issues) > dict(COLUMNS)["issue"] else ""  # two issues: whole on the second line
            more = [f"{label}{fit(text, 110)}" for label, text in (("⚑ owner: ", owner_ask(p)), ("commits: ", commit_cell(p)),
                                                                  ("notes: ", meta_str(p, "notes")), ("issues: ", wide),
                                                                  ("laptop: ", pc.laptop_hold(p.meta) or "")) if text]
            if more:
                out.append("      " + " · ".join(more))
        out.append("")
    return wrap_text("\n".join(out).rstrip()) + "\n"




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
        st = f"{pc.MARKS.get(status, '')} {pc.status_label(p, runs, view.live)}".strip()
        if status in ("running", "stalled"):
            who = live[0]["sid8"] if live else str(p.meta.get("session_id") or (runs[0]["sid8"] if runs else ""))[:8]
            st += f" ({who})" if who else ""
        wait = owner_waits(view).get(p.rel) if status == "stalled" else None
        if wait:  # CC122
            st += f" · waits on owner ({wait['ask_id'] or wait['kind']})"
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
        cells_bar = "█" * (pct // 20) + "░" * (5 - pct // 20)  # CC39: not the imported ``bar``
        running = ", ".join(f"{r['sid8']} {p.id or p.name}" if r else (p.id or p.name) for p, r in m["running"])
        stalled = ", ".join([f"⚠ {p.id or p.name}" for p in m["stalled"]]
                            + [f"⏳ {p.id or p.name}" for p, _w in m["waiting"]])  # CC122: waits on the owner
        blocked = ", ".join(p.id or p.name for p in m["blocked"])
        cells = [name, f"{m['finished']}/{m['total']}", f"{cells_bar} {pct}%", " · ".join(x for x in (running, stalled) if x),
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
















# --- set ------------------------------------------------------------------------------------------------


def find_prompt(view: View, ref: str) -> pc.Prompt:
    """By ``module/ID``, ``ID``, file name or path (CC35: absolute, repo-relative, or a path from before the prompt
    moved: ``_moved.json``, then its file name). Raises LookupError (unknown or ambiguous)."""
    ref = ref.strip().strip("`").strip("'\"")
    if ref.lower() == CLOSED:  # CC66: the closed-queue sentinel is never a prompt
        raise LookupError(f"{ref!r} is reserved (a closed queue), not a prompt")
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
    why_not = done_refusal(p, args) or backward_refusal(p, args) or holder_refusal(view, p, args)
    if why_not:
        print(why_not, file=sys.stderr)
        return 2
    carry = getattr(args, "carry", None)
    if carry is not None:
        why_not = carry_refusal(p, args)
        if why_not:
            print(why_not, file=sys.stderr)
            return 2
    holder = forced_holder(view, p, args)
    proof_fields = proof_cmd_fields(view, p, args)
    if proof_fields is None:
        return 2
    sweep_fields = sweep_cursor_fields(p, args)
    if sweep_fields is None:
        return 2
    proof_fields.update(sweep_fields)
    if args.dry_run:
        if carry is not None:
            print(f"--carry would write {carry_rel(view, p)} (blocked, needs_owner: {carry}) with its own issue")
        if args.status not in pc.CLOSED:
            print(f"--dry-run shows the clean-up of a finished prompt ({', '.join(pc.CLOSED)})", file=sys.stderr)
            return 2
        cleanup_after(view, p, dry_run=True)
        return 0
    tests = tests_value(p, args)
    if tests is False:
        return 2
    tests_red = red_value(view, p, args)  # CC52: the fail-first proof of an app-repo landing
    if tests_red is False:
        return 2
    progress = progress_value(p, args.progress)
    if args.tests is None and args.no_tests is None and args.status == "on-main" and not p.meta.get("tests"):
        print(f"warning: no --tests: {p.module} {p.id or p.name} lands on main with no test verdict "
              "(--tests <results file> or --no-tests \"<why>\"); deploy-plan lists it as not proven tested", file=sys.stderr)
    notes = notes_value(view, p, args)
    old_notes = str(p.meta.get("notes") or "")
    expect = {"status": (p.meta.get("status"),)} if getattr(args, "expect_status", None) else None
    if "cursor" in sweep_fields:  # CC129: two --cursor writes at once must not lose one (the second is refused)
        expect = {**(expect or {}), "cursor": (p.meta.get("cursor"),)}
    replace = getattr(args, "replace_notes", None)
    with signals_held():  # CC35 Do 2: a kill waits until the file and its commit are written
        todo = carry_todo(view, p, carry, args.proof) if carry is not None else None  # CC46 Do 5: before the parent
        if carry is not None and todo is None:
            return 2
        if replace is not None and old_notes and old_notes != replace:
            print(f"notes replaced; the old notes were: {old_notes}")  # CC34 Do 4: in full, before they go
        try:
            clear = list(args.clear or []) + (["needs_owner"] if args.needs_owner == "" else [])
            if args.status in pc.CLOSED and p.meta.get("proof_owed"):
                clear.append("proof_owed")  # CC26 Do 2: owed until done
            if holder and pc.laptop_session(p.meta) == holder:
                clear.append("host")  # CC111: forced over a laptop session: no longer the laptop's
            deployed = args.deployed or (f"none: {args.no_deploy}" if args.no_deploy and args.status == "done" else None)
            # CC41 Do 6: the Pending/Completed move happens inside the prompt's lock, with the write
            written = pc.set_status(view.spec, p.rel, args.status, clear=clear, commit=args.commit, deployed=deployed,
                                    notes=notes, needs_owner=args.needs_owner or None, tests=tests, progress=progress,
                                    proof=args.proof, expect=expect, place_it=bool(view.spec.get("status_folders")),
                                    tests_red=tests_red,
                                    **proof_fields)
            new_rel, moved = written.get("_placed") or (p.rel, [])
        except (ValueError, OSError) as e:
            print(e, file=sys.stderr)
            return 2
        if notes is None and old_notes:
            print(f"notes kept: {meta_str(p, 'notes')}  (--notes appends; --replace-notes replaces them)")
        elif notes is not None and replace is None:
            print(f"notes: {notes}")
        if holder:
            notify(holder, "forced", f"{ref_of(p)}: {p.status} → {args.status}, set over your live hold by "
                   f"{(own_sid() or 'a command')[:8]}: {args.force}", ref=ref_of(p))
        if args.status in ("pending", "blocked"):
            # The session that held it lets go, or the view still shows it running (live 10-31, A12)
            for sid in {r["sid"] for r in view.runs_of(p)}:
                release_prompt(sid, p.rel)
        if moved:
            print(f"moved to {moved[-2]}")
        print(f"{p.module} {p.id or p.name}: {p.status} → {args.status}")
        notify("" if holder else str(p.meta.get("session_id") or ""), "status", f"{ref_of(p)}: {p.status} → {args.status}, set by "
               f"{(own_sid() or 'a command')[:8]}" + (f" (proof: {args.proof})" if args.proof else ""), ref=ref_of(p))
        extra = [todo["rel"]] if todo else []  # a reused one too: an earlier run may have stopped before its commit
        sha = commit_change(view, sorted({p.module, *(["ops"] if extra else [])}), [p.rel, *moved, *extra],
                            f"docs(prompts): {p.module} {p.id or p.name} → {args.status}"
                            + (f" (owner item carried to ops {todo['id']})" if todo else ""), args.no_commit)
        owed = dict((before or {}).get("owed") or {})  # an older write's unfinished tail is carried, never dropped
        comments = list(owed.get("comments") or [])
        close = bool(args.close or todo)  # CC46: a carry closes the parent's issue, linking the owner to-do
        if args.comment or close or auto_comment(p.status, args.status, getattr(args, "no_comment", False)):
            numbers = pi.issues_of(p.meta)
            if numbers:
                body = comment_body(p, args) + (
                    f" · closed on its proven part ({args.proof}); owner item carried to "
                    + (f"#{todo['issue']}" if todo.get("issue") else "its owner to-do") + f" (`{todo['rel']}`)"
                    if todo else "")
                comments.append({"issue": str(numbers[0]), "body": body, "close": close,
                                 "explicit": bool(args.comment or close)})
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


def carry_refusal(p: pc.Prompt, args: argparse.Namespace) -> str | None:
    """CC46 Do 5: ``--carry`` only closes a prompt (done), with the proven part named and the owner item given."""
    ref = f"{p.module}/{p.id or p.name}"
    if args.status != "done":
        return f"--carry closes the proven part of {ref}: use it with done, not {args.status}"
    if not str(args.carry or "").strip():
        return "--carry needs the owner item: --carry \"<what only the owner can do>\""
    if not str(args.proof or "").strip():
        return f"--carry needs --proof \"<the proven part>\": what closes {ref} now"
    if str(p.meta.get("kind") or "") == "owner-todo":
        return f"{ref} is an owner to-do already: close it with done --no-deploy \"owner item\" --proof \"<what was done>\""
    return None


def carry_id(p: pc.Prompt) -> str:
    return f"OT-{p.module}-{p.id or p.name}"


def carry_rel(view: View, p: pc.Prompt) -> str:
    """``<Ops folder>/Pending/Ops-OT-<module>-<ID>.md`` (status blocked lives in Pending/)."""
    spec = view.spec
    folder = pc.module_folder(spec, "ops")
    base = folder.relative_to(Path(str(spec["repo"]))) if folder else Path(str(spec["root"])) / "Ops"
    if spec.get("status_folders"):
        base = base / pc.status_folder("blocked")
    return str(base / f"Ops-{carry_id(p)}.md")


def build_carry(p: pc.Prompt, item: str, proof: str, issue: str, rel: str, now: str) -> str:
    """The owner to-do prompt: blocked on the owner's item, naming its parent; closed by a session once it is done."""
    ref, oid = f"{p.module}/{p.id or p.name}", carry_id(p)
    parent_issue = (pi.issues_of(p.meta) or [None])[0]
    meta = {"module": "ops", "id": oid, "kind": "owner-todo", "status": "blocked", "needs_owner": item,
            "parent": ref, "cost": "as the owner item says (the owner's action); 0 credits for the session that records it",
            "depends_on": [], "issue": issue or "", "updated": now,
            "proof": f"the owner did it ({item}); a session records what was done"}
    meta = {k: v for k, v in meta.items() if v != ""}
    body = "\n".join([
        f"# Ops {oid}: owner to-do carried from {ref}", "",
        f"Carried on {now[:10]} by `set {ref} done --carry` (CC46): the proven part closed {ref}"
        + (f" (#{parent_issue})" if parent_issue else "") + f", `{p.rel}`.", "",
        "## Proven", proof, "",
        "## What only the owner can do", item, "",
        "## Close", f"When it is done, a session records it: `{CC_PY} set ops/{oid} done --no-deploy \"owner item\" "
        f"--proof \"<what was done>\" --close`. If it is no longer needed: `set ops/{oid} skipped --close`.", ""])
    return pc.dump_frontmatter(meta) + body


def carry_todo(view: View, p: pc.Prompt, item: str, proof: str) -> dict[str, Any] | None:
    """CC46 Do 5: write the owner to-do prompt (and its issue) for ``p``'s owner item; an existing one is reused (a
    re-run creates nothing twice). {rel, id, issue, new}, or None when it could not be written."""
    rel = carry_rel(view, p)
    path = Path(str(view.spec["repo"])) / rel
    if path.exists():
        meta = pc.parse_frontmatter(path.read_text(errors="replace"))[0]
        print(f"owner to-do exists: {rel}" + (f" (#{meta.get('issue')})" if meta.get("issue") else ""))
        return {"rel": rel, "id": carry_id(p), "issue": str(meta.get("issue") or ""), "new": False}
    ref = f"{p.module}/{p.id or p.name}"
    parent_issue = (pi.issues_of(p.meta) or [None])[0]
    issue = _create_issue(view, f"[Ops] {carry_id(p)}: owner to-do from {ref}",
                          f"Owner to-do carried from {ref}" + (f" (#{parent_issue})" if parent_issue else "")
                          + f" when its proven part closed it.\n\nWhat only the owner can do: {item}\n\nProven: {proof}"
                          + f"\n\nPrompt: {rel}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(build_carry(p, item, proof, issue, rel, pc._now_iso()))
    except OSError as e:
        print(f"owner to-do NOT written ({type(e).__name__}: {rel}); {ref} left as it was", file=sys.stderr)
        return None
    subprocess.run(["git", "-C", str(view.spec["repo"]), "add", "--", rel], capture_output=True, timeout=30)
    print(f"owner to-do: {rel}" + (f" (#{issue})" if issue else " (no issue: create it, then `issues --fix`)"))
    return {"rel": rel, "id": carry_id(p), "issue": issue, "new": True}


def proof_cmd_fields(view: View, p: pc.Prompt, args: argparse.Namespace) -> dict[str, Any] | None:
    """CC47 Do 1: ``--proof-cmd``/``--proof-account`` checked by ``prompt_proof.validate`` against the live tree's
    allowlist before anything is written; the fields to write ({} when neither is given), None (printed) if refused."""
    import prompt_proof as pf

    cmd, acct = getattr(args, "proof_cmd", None), getattr(args, "proof_account", None)
    if cmd is None and acct is None:
        return {}
    try:
        pf.validate(cmd if cmd is not None else p.meta.get("proof_cmd"),
                    acct if acct is not None else p.meta.get("proof_account"),
                    str(view.spec["repo"]), pf.options(view.spec))
    except ValueError as e:
        print(f"{ref_of(p)}: {e}; nothing written", file=sys.stderr)
        return None
    return {k: str(v).strip() for k, v in (("proof_cmd", cmd), ("proof_account", acct)) if v is not None}


SWEEP_KINDS = ("proof-sweep", "land-sweep")


def sweep_cursor_fields(p: pc.Prompt, args: argparse.Namespace) -> dict[str, Any] | None:
    """CC129: ``--cursor <ref>`` appends a ref of a sweep's ``batch:`` to its ``cursor:`` and sets ``progress:`` n/batch
    (a legacy sweep gets its ``batch:`` written from its body); ``--proof-class <class>`` writes ``proof_class:``. The
    fields to write ({} when neither is given), None (printed) if refused: nothing is written then."""
    import prompt_morning as pm
    import prompt_plan as pp

    fields: dict[str, Any] = {}
    cls = getattr(args, "proof_class", None)
    if cls is not None:
        if cls not in pp.PROOF_CLASSES:
            print(f"--proof-class {cls!r}: one of {', '.join(pp.PROOF_CLASSES)}; nothing written", file=sys.stderr)
            return None
        fields["proof_class"] = cls
    ref = str(getattr(args, "cursor", None) or "").strip()
    if not ref:
        return fields
    if str(p.meta.get("kind") or "") not in SWEEP_KINDS:
        print(f"--cursor moves a sweep's cursor; {ref_of(p)} is no sweep; nothing written", file=sys.stderr)
        return None
    batch = pm.batch_of(p)
    if ref not in batch:
        print(f"{ref} is not in {ref_of(p)}'s batch ({', '.join(batch) or 'empty'}); nothing written", file=sys.stderr)
        return None
    cursor = pm.cursor_of(p)
    cursor = cursor if ref in cursor else [*cursor, ref]
    fields.update({"cursor": cursor, "batch": batch})
    if getattr(args, "progress", None) is None:
        args.progress = f"{len(cursor)}/{len(batch)}"
    return fields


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
    live = view.live
    others = {str(s.get("worktree")).rstrip("/"): str(s["session_id"])[:8] for s in view.sessions
              if s.get("worktree") and str(s["session_id"]) in live and str(s["session_id"]) not in sids
              and s.get("prompt_file") != p.rel}
    for r in rows:
        sid = others.get(str(r["path"]).rstrip("/"))
        if sid and r["action"] == "remove":
            r["action"], r["why"] = "keep", f"live session {sid} works in it"
    released = release_sbx_reservations(p.module, str(p.id or p.name), dry_run=dry_run)  # CC41 Do 4
    if not rows:
        if not released:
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


is_backward = pc.is_backward  # CC41 Do 2: one status order (CC34's lists were here; live 11-09 23:23 PS1)


def holder_refusal(view: View, p: pc.Prompt, args: argparse.Namespace, me: str | None = None) -> str | None:
    """CC41 Do 3: a prompt another live session holds is changed only with ``--force "<why>"``. A prompt with no live
    holder stays settable by anyone. The refused holder is told nothing. CC108: a laptop hold is refused even with
    ``--force``; ``claim <ref> --release`` (or ``adopt-branch``) is the one way out, so no stale hold is left behind."""
    branch = pc.laptop_hold(p.meta)
    if branch:
        return f"{pc.laptop_refusal(ref_of(p), branch)}: nothing written (`claim {ref_of(p)} --release` gives it back)"
    holder = pc.live_holder(p.meta, view.live, me if me is not None else own_sid())
    if not holder or getattr(args, "force", None):
        return None
    if pc.laptop_session(p.meta) == holder:  # CC111: live or offline, the same way out
        return f"{pc.laptop_session_refusal(ref_of(p), p.meta, view.now)}: nothing written"
    return (f"{ref_of(p)} is held by live session {holder[:8]} ({p.status}): nothing written. Ask that session, or "
            f"if the owner said so (or it is gone in all but its tracker file), add --force \"<why>\" (the why goes "
            f"into notes and that session's inbox)")


def forced_holder(view: View, p: pc.Prompt, args: argparse.Namespace, me: str | None = None) -> str | None:
    """The live holder a ``--force`` write goes over (it gets an inbox message), else None."""
    return pc.live_holder(p.meta, view.live, me if me is not None else own_sid()) if getattr(args, "force", None) else None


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


def notes_value(view: View, p: pc.Prompt, args: argparse.Namespace, me: str | None = None) -> str | None:
    """The ``notes:`` to write (CC41 Do 5): ``--notes``/``--add-note`` and a ``--force`` reason append
    ``YYYY-MM-DD: …`` to the notes there are; ``--replace-notes`` is the only replace; None = leave them."""
    day = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d")
    force = getattr(args, "force", None)
    holder = forced_holder(view, p, args, me)
    status = getattr(args, "status", None) or "running"
    extra = [f"{day}: {x}" for x in (
        getattr(args, "notes", None),
        getattr(args, "add_note", None),
        f"forced {p.status} → {status}: {force}" if force and is_backward(p.status, status) and not holder else None,
        f"forced by {(me or own_sid() or 'a command')[:8]} over {holder[:8]}: {force}" if holder else None) if x]
    replace = getattr(args, "replace_notes", None)
    if not extra:
        return replace
    base = replace if replace is not None else str(p.meta.get("notes") or "")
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


def _app_commits(view: View, p: pc.Prompt, args: argparse.Namespace) -> list[str]:
    """CC52: the prompt's commits (its ``commits`` plus ``--commit``) that resolve in the prompts (app) repo, full shas."""
    import prompt_cleanup as pcl

    repo = str(view.spec["repo"])
    out = []
    for ref in dict.fromkeys(pc.commits_of(p.meta) + list(args.commit or [])):
        full = pcl.git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").stdout.strip()
        if full:
            out.append(full)
    return out


def _merge_base(repo: str, sha: str) -> str | None:
    """CC52: where a commit's branch left main: ``merge-base C^1 C^2`` for a merge, else ``C^1``."""
    import prompt_cleanup as pcl

    parents = pcl.git(repo, "rev-list", "--parents", "-n", "1", sha).stdout.split()[1:]
    if len(parents) >= 2:
        return pcl.git(repo, "merge-base", parents[0], parents[1]).stdout.strip() or None
    return parents[0] if parents else None


RED_EXPECTED = ("--red takes a scripts/run_tests.py --out .json of the branch's test files run on a checkout of the merge "
                "base (`git worktree add --detach <dir> <merge base>`, `git -C <dir> checkout <branch> -- <test files>`, "
                "`run_tests.py --root <dir> --out red.json …`), with at least one file failing; or --no-red \"<why>\" "
                "(a refactor, config or docs landing)")


def red_value(view: View, p: pc.Prompt, args: argparse.Namespace) -> str | None | bool:
    """CC52: the ``tests_red:`` line to store: "<SUMMARY> · <red file> · <merge base>" or "none: <why>"; None = leave
    it (or not owed); False = refused (printed). Owed by an app-repo prompt set on-main with no ``tests_red``
    yet; a prompt whose commits are only in another repo (hooks) and a --no-tests landing are exempt."""
    if args.no_red is not None:
        return f"none: {args.no_red}"
    owed = args.status == "on-main" and args.no_tests is None and not p.meta.get("tests_red")
    if args.red is None and not owed:
        return None
    shas = _app_commits(view, p, args)
    if not shas:
        if args.red is not None:
            print(f"--red: {p.module} {p.id or p.name} has no commit in {view.spec['repo']} (exempt: drop --red)",
                  file=sys.stderr)
            return False
        return None
    name = f"{p.module} {p.id or p.name}"
    if args.red is None:
        print(f"refused: {name} lands app-repo code on main with no fail-first proof. {RED_EXPECTED}", file=sys.stderr)
        return False
    path = Path(args.red).expanduser()
    if path.suffix == ".txt" and path.with_suffix(".json").is_file():
        path = path.with_suffix(".json")  # run_tests.py writes <ts>.txt and <ts>.json side by side
    try:
        data = json.loads(path.read_text(errors="replace"))
        tally = {str(k): int(v) for k, v in data["tally"].items()}
        rows = [r for r in data.get("results") or [] if isinstance(r, dict)]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print(f"--red refused: {path} is not a run_tests.py --out .json. {RED_EXPECTED}", file=sys.stderr)
        return False
    head = str(data.get("head_sha") or "")
    if len(head) < 7:
        print(f"--red refused: {path} has no head_sha (a run_tests.py from before CC52?). {RED_EXPECTED}", file=sys.stderr)
        return False
    repo = str(view.spec["repo"])
    bases = [b for b in (_merge_base(repo, s) for s in shas) if b]
    if not any(b.startswith(head) or head.startswith(b) for b in bases):
        print(f"--red refused: {path} ran on {head[:9]}, not the merge base of {name} "
              f"({', '.join(b[:9] for b in bases) or 'none found'})", file=sys.stderr)
        return False
    failed = {str(r.get("file")) for r in rows if r.get("verdict") in ("NEW-FAILURES", "BROKEN")}
    if not (tally.get("NEW-FAILURES", 0) + tally.get("BROKEN", 0)) or (rows and not failed):
        print(f"--red refused: nothing failed in {path}: a test that passes on the merge base proves nothing", file=sys.stderr)
        return False
    green = _tested_files(args)
    if green and failed and not failed & green:
        print(f"--red refused: no file that failed in {path} ({', '.join(sorted(failed))}) is one the branch ran "
              f"({', '.join(sorted(green))})", file=sys.stderr)
        return False
    summary = ("SUMMARY " + ", ".join(f"{k}={v}" for k, v in sorted(tally.items()))
               + f" | files={len(rows)} | RED")
    return f"{summary} · {path.resolve()} · {head[:9]}"


def _tested_files(args: argparse.Namespace) -> set[str]:
    """CC52: the files of the --tests .json (the green side), to check the red run is of the same files; empty when
    --tests is not such a file."""
    if not args.tests:
        return set()
    path = Path(args.tests).expanduser()
    if path.suffix == ".txt":
        path = path.with_suffix(".json")
    try:
        data = json.loads(path.read_text(errors="replace")) if path.is_file() else {}
        return {str(r["file"]) for r in data.get("results") or [] if isinstance(r, dict) and r.get("file")}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return set()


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
        args.notes or getattr(args, "add_note", None) or getattr(args, "replace_notes", None) or "") if x])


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


def issue_tidy(view: View, dry_run: bool = False) -> int:
    """CC46 Do 6: close the open issue of each done, skipped or superseded prompt, with a comment naming why
    (``--dry-run``: list them). 0 all closed (or none), 1 gh failed for one or more."""
    try:
        issues = pi.fetch_issues(str(view.spec["repo"]))
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"  issues: gh issue list failed ({type(e).__name__}); none closed")
        return 1
    found = pi.audit([p for p in view.prompts if p.has_frontmatter], issues, view.cfg)["closed_open"]
    rc = 0
    for p, n in found:
        ref = f"{p.module}/{p.id or p.name}"
        if dry_run:
            print(f"  WOULD CLOSE #{n}: {ref} is {p.status}")
            continue
        body = f"Prompt {ref} is {p.status} (`{p.rel}`); closed by `command_center.py tidy` (CC46)."
        try:
            pi.gh(str(view.spec["repo"]), "issue", "close", str(n), "--comment", body)
            print(f"  closed #{n}: {ref} is {p.status}")
        except (OSError, subprocess.SubprocessError) as e:
            print(f"  #{n} ({ref}): gh issue close failed ({type(e).__name__}); left open")
            rc = 1
    if not found:
        print("  issues: no closed prompt has an open issue")
    return rc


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
    ``run <path|module/ID>`` is the same for the caller's own session (CC35). CC108: ``--laptop``/``--release``."""
    try:
        p = find_prompt(view, args.ref)
    except LookupError as e:
        print(e, file=sys.stderr)
        return 2
    if getattr(args, "laptop", None) or getattr(args, "release", False):
        return claim_laptop(view, p, args)
    live = view.live
    sid = claim_session(getattr(args, "session", None), live)
    if sid is None:
        return 2
    # CC41 Do 3: a live holder's prompt is not handed to another session without --force "<why>" (live 11-14: L33's
    # head read as pending, so `claim --session` could take it from its live session)
    # CC116: a laptop session's claim (through the gateway) takes a laptop-held prompt, the one the hold is for (a
    # conduct-pick, or the owner's hand hold); the hold goes, its branch stays. A server session stays refused.
    pick = (getattr(args, "host", None) == "laptop" and bool(pc.laptop_hold(p.meta))
            and sid in {str(s.get("sid")) for s in (pc.laptop_heartbeat() or {}).get("sessions") or []
                        if isinstance(s, dict)})  # a session the laptop reported as its own, never a server one
    why_not = None if pick else holder_refusal(view, p, args, me=sid)
    if why_not:
        print(why_not, file=sys.stderr)
        return 2
    holder = forced_holder(view, p, args, me=sid)
    # CC111: a laptop session's claim (through cc_remote.py) says so; any other claim drops a stale host key
    extra: dict[str, Any] = {"host": "laptop" if getattr(args, "host", None) == "laptop" else None,
                             **({"holder": None} if pick else {})}
    if holder:
        live = live - {holder}  # forced: the holder counts as gone for this claim
        args.status = p.status if p.status in pc.TAKEOVER else "running"
        extra["notes"] = notes_value(view, p, args, me=sid)  # written with the claim itself, or not at all
    if p.status in pc.TAKEOVER:
        rc = take_over(view, p, sid, live, args.no_commit, rerun_line(args), extra=extra)
        if rc == 0 and holder:
            tell_forced_claim(p, sid, holder, args.force)
        if rc == 0:
            notify(sid, "claim", f"{ref_of(p)} ({p.status}) taken over for this session by {(own_sid() or 'a command')[:8]}",
                   ref=ref_of(p))
            warn_second_claim(view, p, sid)
            tail_step("plan-room", lambda: warn_plan_room(view, len(live)), say_done=False)
        return rc
    with signals_held():  # CC35 Do 2: the claim and its commit are written whole
        prev = pc.mark_running(view.spec, p.rel, sid, live - {sid}, extra=extra,
                               laptop_ok=pick or bool(holder) and pc.laptop_session(p.meta) == holder)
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
    notify(sid, "claim", f"{ref_of(p)} claimed for this session ({prev} → running) by {(own_sid() or 'a command')[:8]}",
           ref=ref_of(p))
    if holder:
        tell_forced_claim(p, sid, holder, args.force)
    warn_second_claim(view, p, sid)
    tail_step("plan-room", lambda: warn_plan_room(view, len(live)), say_done=False)
    return 0


LAPTOP_BRANCH = re.compile(r"laptop/[A-Za-z0-9._-]+")


def claim_laptop(view: View, p: pc.Prompt, args: argparse.Namespace) -> int:
    """CC108: ``claim <ref> --laptop laptop/<name>`` reserves a pending prompt for laptop hand work (``holder: laptop``,
    ``branch``; status stays pending; no session needed). ``claim <ref> --release`` removes both keys."""
    ref, branch = ref_of(p), pc.laptop_hold(p.meta)
    if getattr(args, "release", False):
        if not branch:
            print(f"{ref} has no laptop hold: nothing to release", file=sys.stderr)
            return 2
        done, what = pc.set_laptop_hold(view.spec, p.rel, None), f"laptop hold on {branch} released"
    else:
        want = str(args.laptop).strip()
        holder = pc.live_holder(p.meta, view.live, None)
        why = (f"{want!r} is not a laptop branch: name it laptop/<name> (letters, digits, . _ -)"
               if not LAPTOP_BRANCH.fullmatch(want) else
               f"{ref} is already held for laptop work on {branch}: `claim {ref} --release` first" if branch else
               f"{ref} is {p.status}: only a pending prompt can be held for the laptop" if p.status != "pending" else
               f"{ref} is held by live session {holder[:8]}: it gives it back first" if holder else None)
        if why:
            print(why, file=sys.stderr)
            return 2
        done, what = pc.set_laptop_hold(view.spec, p.rel, want), f"held for laptop work on {want}"
    with signals_held():
        if done is None:
            print(f"{ref} changed while writing: nothing written; read it again", file=sys.stderr)
            return 2
        print(f"{ref}: {what}")
        sha = commit_change(view, [p.module], [p.rel], f"docs(prompts): {p.module} {p.id or p.name} {what}",
                            args.no_commit)
        print(f"written: {p.rel} {what} {_sha_word(sha, args.no_commit)}", flush=True)
    return 0


def tell_forced_claim(p: pc.Prompt, sid: str, holder: str, why: str) -> None:
    """CC41 Do 3: the live holder a forced claim took a prompt from reads it in its inbox."""
    notify(holder, "forced", f"{ref_of(p)} ({p.status}) claimed for {sid[:8]} over your live hold by "
           f"{(own_sid() or 'a command')[:8]}: {why}", ref=ref_of(p))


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


def take_over(view: View, p: pc.Prompt, sid: str, live: set[str], no_commit: bool, rerun: str | None = None,
              extra: dict[str, Any] | None = None) -> int:
    """CC14: a new session carries on an on-branch/on-main/deployed prompt (handover). The status stays; deploy-run's
    and deploy-check's Tell: lines reach the new session (live 11-02: A12b and A04c said "(no live session)")."""
    with signals_held():
        prev = pc.take_over(view.spec, p.rel, sid, live - {sid}, extra=extra)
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


def cmd_where(view: View, args: argparse.Namespace) -> int:
    """CC57 (Control Tower v0.2.0): the config file this session reads (SESSION_TRACKER_CONFIG, else
    SESSION_TRACKER_DIR's, else ~/.claude's) and the paths it names: where /new-prompt and /new-project write."""
    import session_tracker

    repo = Path(os.path.expanduser(str(view.spec["repo"])))
    root = repo / str(view.spec["root"])
    for key, value in (("config", session_tracker.config_path()), ("repo", repo), ("prompts", root),
                       ("readme", root / "README.md"), ("project_guide", repo / "CLAUDE.md")):
        print(f"{key}: {value}")
    return 0


_watch_sleep = time.sleep  # CC138: ``watch --follow``'s poll wait (tests swap it)


def watch_feed(view: View, target: str) -> tuple[Path, dict[str, Any]]:
    """CC138: the feed file ``target`` names and its doc: a session id prefix (4+ chars) of exactly one feed, else a
    prompt (``find_prompt``) whose holder has a feed. Raises LookupError with one plain line."""
    d = session_feed.feed_dir()
    if re.fullmatch(r"[\w-]{4,}", target):
        hits = sorted(p for p in d.glob("*.json") if p.stem.startswith(target[:8]))
        if len(hits) > 1:
            raise LookupError(f"{target!r} is ambiguous: " + ", ".join(p.stem for p in hits))
        if hits:
            doc = session_feed.read(hits[0].stem)
            if doc is None:
                raise LookupError(f"the feed of session {hits[0].stem} is unreadable")
            return hits[0], doc
    try:
        p = find_prompt(view, target)
    except LookupError as e:
        raise LookupError(f"no session feed or prompt matches {target!r}") from e
    holder = str(p.meta.get("session_id") or "")
    if not holder:
        raise LookupError(f"no session holds {ref_of(p)}")
    doc = session_feed.read(holder[:8])
    if doc is None:
        raise LookupError(f"session {holder[:8]} (holds {ref_of(p)}) has no feed yet")
    return d / f"{holder[:8]}.json", doc


def watch_lines(doc: dict[str, Any], sid8: str) -> list[str]:
    """CC138: the feed as plain lines: header, ``now``, ``waits`` (recomputed from the tracker), one block per step."""
    import session_tracker

    ref, sid = str(doc.get("ref") or ""), str(doc.get("sid") or "")
    waits = str(doc.get("waits") or "")
    try:
        s = session_tracker.load_session(sid) if sid else None
        if s:
            waits = session_feed.waits_of(s, ref)
    except Exception:  # noqa: BLE001 - the stored value stands
        pass
    model = f"{doc.get('model') or '?'}/{doc.get('effort') or '?'}"
    lines = [f"{sid8}  {ref or '-'}  {model}  {doc.get('tty') or 'no tty'}  {doc.get('worktree') or '-'}  "
             f"written {doc.get('written_at') or '?'}", f"now: {doc.get('now') or '-'}", f"waits: {waits or '-'}"]
    for step in doc.get("steps") or []:
        try:
            at = datetime.fromisoformat(str(step.get("at")).replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
        except (TypeError, ValueError):
            at = "--:--:--"
        head = f"{at}  {str(step.get('kind') or '?'):<5} "
        text = str(step.get("text") or "").splitlines() or [""]
        if step.get("result"):
            text[-1] += f"  → {step['result']}"
        lines += [head + text[0], *(" " * len(head) + t for t in text[1:])]
    return [session_feed.scrub(ln) for ln in lines]


def cmd_watch(view: View, args: argparse.Namespace) -> int:
    """CC138: print a session's feed (its own PostToolUse/Stop hooks write it); ``--follow`` reprints on change.
    Read-only: nothing is written, nothing is sent to the session."""
    try:
        path, doc = watch_feed(view, args.target.strip())
    except LookupError as e:
        print(str(e).splitlines()[0], file=sys.stderr)
        return 2
    print("\n".join(watch_lines(doc, path.stem)), flush=True)
    if not args.follow:
        return 0
    seen = None
    with contextlib.suppress(OSError):
        seen = path.stat().st_mtime
    try:
        while True:
            _watch_sleep(1)
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime != seen:
                seen = mtime
                doc = session_feed.read(path.stem) or doc
                print("\n" + "\n".join(watch_lines(doc, path.stem)), flush=True)
    except KeyboardInterrupt:
        return 0


def session_prompts(view: View, sid: str | None) -> list[pc.Prompt]:
    """The open prompts ``sid`` (or a prefix of it) holds."""
    return [q for q in view.prompts if sid and str(q.meta.get("session_id") or "").startswith(sid)
            and q.status not in pc.CLOSED]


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
        mine = session_prompts(view, sid)
        if len(mine) != 1:
            print("no prompt held by this session: pass module/ID (or --session <id>)" if not mine else
                  "this session holds " + ", ".join(f"{q.module}/{q.id}" for q in mine) + ": pass module/ID",
                  file=sys.stderr)
            return 2
        p = mine[0]
    root = str(view.spec.get("sbx_root") or pcl.SBX_ROOT)
    path = reserve_sbx(root, p.module, str(p.id or p.name))
    if path is None:
        return 2
    print(path)
    return 0


SBX_RESERVATION_S = 24 * 3600  # CC41 Do 4: a reservation with no copy this old is free again


def sbx_reservations() -> Path:
    return tracker_dir() / "sbx-reservations"


def reserve_sbx(root: str, module: str, ident: str, attempts: int = 50) -> str | None:
    """CC41 Do 4: the next ``<root>/sbx-<module>-<ID>-<n>``, claimed by ``os.mkdir`` of
    ``<tracker>/sbx-reservations/<name>`` (atomic: a parallel call gets ``FileExistsError`` and tries n+1). Live 11-13:
    three parallel builders all got ``-1`` and two crashed. A reservation older than a day with no copy is removed
    first, so its number is free again."""
    import prompt_cleanup as pcl

    res = sbx_reservations()
    res.mkdir(parents=True, exist_ok=True)
    stem = f"sbx-{module.lower()}-{ident}"
    copies = {os.path.basename(c) for c in pcl.sbx_copies(module, ident, root)}
    for r in stale_sbx_reservations(root, stem):
        with contextlib.suppress(OSError):
            r.rmdir()
    held = {r.name for r in res.glob(f"{stem}-*")} | copies
    taken = [h.rsplit("-", 1)[-1] for h in held]
    n = max([int(x) for x in taken if x.isdigit()] + [0]) + 1
    for _ in range(attempts):
        name = f"{stem}-{n}"
        if name not in copies and not os.path.exists(os.path.join(root, name)):
            try:
                os.mkdir(res / name)
                return os.path.join(root, name)
            except FileExistsError:
                pass
        n += 1
    print(f"no free sandbox path for {stem} after {attempts} tries ({res})", file=sys.stderr)
    return None


def stale_sbx_reservations(root: str, stem: str = "sbx-") -> list[Path]:
    """Reservations older than ``SBX_RESERVATION_S`` whose copy does not exist."""
    out = []
    now = time.time()
    with contextlib.suppress(OSError):
        for r in sbx_reservations().glob(f"{stem}*"):
            with contextlib.suppress(OSError):
                if now - r.stat().st_mtime > SBX_RESERVATION_S and not os.path.exists(os.path.join(root, r.name)):
                    out.append(r)
    return out


def release_sbx_reservations(module: str, ident: str, dry_run: bool = False) -> list[str]:
    """``set … done`` (and tidy, for the stale ones): the prompt's reservations go; printed one by one."""
    gone = []
    with contextlib.suppress(OSError):
        for r in sorted(sbx_reservations().glob(f"sbx-{module.lower()}-{ident}-*")):
            if r.name.rsplit("-", 1)[-1].isdigit():
                if not dry_run:
                    with contextlib.suppress(OSError):
                        r.rmdir()
                gone.append(r.name)
    for name in gone:
        print(f"{'WOULD REMOVE' if dry_run else 'REMOVE'} sbx reservation {name}")
    return gone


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
        import prompt_quote as pqt

        words = (getattr(args, "owner", None) or "").strip()
        if not words:
            print('park --archive needs --owner "<the owner\'s words>": a worktree is archived and removed only on the '
                  "owner's word for it in this session", file=sys.stderr)
            return 2
        if not pqt.check(words, "park --archive"):  # CC42 Do 4
            return 2
        rec = pcl.archive(repo, wt, out_dir)
    except pcl.ArchiveRefused as e:
        print(f"KEEP {path}: {e}", file=sys.stderr)
        return 2
    print(f"archived {path} to {', '.join(rec['files'].values())} (rebuilds the same content), removed it "
          f"({rec['size'] / 1e9:.2f} GB)" + (f" and branch {rec['branch']}" if rec["branch"] else "")
          + f"\nrecord: {rec['json']}\nrestore: {rec['restore']}")
    return 0


STALE_NOTES = re.compile(r"\b(?:queued|pending|waiting|todo|blocked)\b", re.IGNORECASE)


def filed_findings(view: View, prompts: list[pc.Prompt]) -> list[str]:
    """CC78: what a session's filed prompt lacks (open ones), and each session over ``FILED_CAP`` (open or closed)."""
    import prompt_conduct as pcd
    import prompt_plan as pp

    out = []
    by_sid: dict[str, list[str]] = {}
    for p in view.prompts:
        sid = meta_str(p, "filed_by").strip()
        if sid:
            by_sid.setdefault(sid, []).append(ref_of(p))
    for p in prompts:
        sid = meta_str(p, "filed_by").strip()
        if not sid or p.status in pc.CLOSED:
            continue
        paid = pcd.paid_reason(meta_str(p, "cost"))
        head = p.path.read_bytes()[:pc.HEAD_BYTES]
        for bad, what in ((not pcd.section(pp.body_of(p), "Evidence"), "no text under ## Evidence"),
                          (paid, f"paid ({paid}): a session never files a paid prompt"),
                          (not pi.issues_of(p.meta), "no issue"),
                          (not re.search(rb"\n---\r?\n", head[3:]), f"its frontmatter passes {pc.HEAD_BYTES} bytes")):
            if bad:
                out.append(f"{ref_of(p)}: filed by {sid[:8]}: {what} ({p.rel})")
    refs = {ref_of(p) for p in prompts}
    out += [f"filed by {sid}: {len(got)} prompts, over the cap of {pcd.FILED_CAP} per session ({', '.join(got)})"
            for sid, got in sorted(by_sid.items()) if len(got) > pcd.FILED_CAP and refs & set(got)]
    return out


def audit_findings(view: View, module: str | None = None) -> list[str]:
    import prompt_deploy as pd
    import prompt_plan as pp

    prompts = [p for p in view.prompts if not module or p.module == module]
    out: list[str] = []
    hand_old: list[str] = []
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
        row = pp.proof_row(p) if raw in ("on-main", "deployed") else None
        if row is not None and not row["proof"]:  # CC128: on-main too
            out.append(f"{pi.label(p)}: {raw} with no proof (no `proof:` line, no live bullet under Done when), "
                       "so `proofs` can't say how to close it")
        key = meta_str(p, "proof_class").strip()
        if key and p.status not in pc.CLOSED and key not in pp.PROOF_CLASSES:
            out.append(f"{pi.label(p)}: proof_class \"{key}\" is not one of {', '.join(pp.PROOF_CLASSES)} ({p.rel})")
        elif key == "free-cmd" and p.status not in pc.CLOSED and not meta_str(p, "proof_cmd").strip():
            out.append(f"{pi.label(p)}: proof_class free-cmd with no proof_cmd: name the probe "
                       f"(`set {p.module}/{p.id or p.name} {raw} --proof-cmd '<probe>'`) or make it free-hand")
        deployed_at = pc._parse_iso(p.meta.get("deployed")) if raw == "deployed" else None
        if (row and row["class"] == "free-hand" and row["rank"] != "proved" and deployed_at
                and view.now - deployed_at > 7 * 86400):
            hand_old.append(f"{p.module}/{p.id or p.name}")
    if hand_old:  # CC128 (d): one line, every ref
        out.append(f"{len(hand_old)} free-hand proofs deployed more than 7 days ago (a person must do each; give it a "
                   f"proof_cmd or do it): {', '.join(hand_old)}")
    out += filed_findings(view, prompts)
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
        umap = view.unit_map()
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
    live = view.live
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
    live = view.live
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
            if state in ("live", "no-unit") and e["status"] == "on-main":
                tail.append("→ deployed with --apply")
            if e.get("reason"):
                tail.append(f"skipped {e['reason']}")
            lines.append(head + " · ".join(tail))
    return "\n".join(lines)


def cmd_deploy_check(view: View, args: argparse.Namespace) -> int:
    import prompt_deploy as pd

    try:
        umap = view.unit_map()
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


def apply_no_unit(view: View, dry_run: bool, no_commit: bool) -> list[str]:
    """CC55 Do 1: ``tidy`` and ``morning --write`` set each on-main prompt no unit runs (docs, tests, scripts)
    deployed at its landing, so it waits on no deploy: deploy-check ``--apply`` ran only after a restart, and a
    window that WAITs applies nothing. Only no-unit ones: a ``live`` one is its deploy's to set. The rels it set."""
    import prompt_deploy as pd

    try:
        umap = view.unit_map()
    except (OSError, ValueError) as e:
        print(f"no-unit apply: unit map unreadable ({e})", file=sys.stderr)
        return []
    if umap is None:
        return []
    ready = [e for e in pd.check(view.prompts, umap, pd.history_for(view.spec))
             if e["state"] == "no-unit" and e["status"] == "on-main"]
    for e in ready if dry_run else []:
        print(f"WOULD SET {e['module']} {e['id'] or e['name']} deployed: no unit runs it (landed {_hm(e['landed'])})")
    if dry_run or not ready:
        return []
    rels = apply_live(view, ready, no_commit)
    if rels:
        print("\n".join(tell_lines(view, rels)))
        mark_proof_owed(View(view.cfg, view.now), rels, no_commit)
    return rels


def apply_live(view: View, results: list[dict[str, Any]], no_commit: bool) -> list[str]:
    """``--apply``: every on-main prompt live in each unit it needs → deployed (one commit). The rels it set. CC55:
    a ``no-unit`` one (docs, tests, scripts: nothing to restart) too, deployed at its landing; before, it stayed
    on-main ("waits deploy") forever, as NF20261113k/km and CC33b did for 1-9 days."""
    ready = [e for e in results if e["state"] in ("live", "no-unit") and e["status"] == "on-main"]
    if not ready:
        print("\n--apply: nothing to set (only an on-main prompt live in every unit it needs, or needing none, "
              "moves to deployed)")
        return []
    by_rel = {p.rel: p for p in view.prompts}
    rels: list[str] = []
    applied = []
    for e in ready:
        p = by_rel[e["rel"]]
        if e["state"] == "no-unit":
            e["live_since"] = e["landed"]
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


def _live_others(view: View) -> list[tuple[str, str]]:
    """Every live session but this one: (session id, the name SendMessage reaches) (CC26 Do 1, CC40)."""
    own = os.environ.get("CLAUDE_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    live = view.live
    by_sid = {str(s["session_id"]): s for s in view.sessions}
    names = session_names(view)
    return [(s, who(s, names, by_sid)) for s in sorted(live) if not (own and s.startswith(own[:8]))]


def tell_all(view: View, text: str) -> None:
    """CC40: ``text`` into every other live session's inbox (``kind: window``), and its Tell: line printed."""
    for sid, name in _live_others(view):
        print(f"Tell: {name} · {text}" + (DELIVERED if notify(sid, "window", text) else ""))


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


@contextlib.contextmanager
def window_lock(path: str) -> Iterator[None]:
    """flock on ``<window>.lock`` (CC41 Do 6) around a write or removal of the restart-window file."""
    import fcntl

    fd = os.open(f"{path}.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def open_window(view: View, owner_ok: str, units: list[str], minutes: int = WINDOW_MIN_M,
                tell: bool = True) -> str | None:
    """CC14 Do 4: write the restart window (owner quote, units, expires) that the hooks' landing guard reads: no code
    commit or merge to main until it closes. Tell every live session (CC42: ``tell=False`` writes it silently, for the
    hold during the readiness check). Returns its path (None: not written)."""
    path = str(view.spec.get("restart_window") or "")
    if not path:
        return None  # off until prompts.restart_window names the file (the live config: /run/lock/neurogen-restart-window)
    until = datetime.fromtimestamp(time.time() + minutes * 60).astimezone()
    win = {"owner_ok": owner_ok, "units": list(units), "opened": datetime.now().astimezone().isoformat(timespec="seconds"),
           "expires": until.isoformat(timespec="seconds"), "pid": os.getpid()}
    try:
        with window_lock(path):  # CC41 Do 6: an open and a close never interleave
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w") as f:
                json.dump(win, f)
            os.replace(tmp, path)
    except OSError as e:
        print(f"restart window NOT opened ({e}): landings are not held during this run", file=sys.stderr)
        return None
    if tell:
        print(f"restart window open until {until:%H:%M} ({path}): code commits and merges to main are refused, docs pass")
        tell_all(view, f"restart window open until {until:%H:%M}: no code commits to main until 'deploy done'")
    return path


def _hold_window(view: View, owner_ok: str, plan: dict[str, Any]) -> tuple[str | None, bool]:
    """CC42 Do 5: the window opens BEFORE the readiness check, so no landing can enter between the check and the
    restarts. Returns (path, it was already open: a CC36 rerun's window, left as it is)."""
    path = str(view.spec.get("restart_window") or "")
    if not path or not plan["steps"]:
        return None, False
    if os.path.exists(path):
        return path, True
    return open_window(view, owner_ok, plan["units"], window_minutes(plan), tell=False), False


def _drop_window(path: str | None, prior: bool) -> None:
    """CC42 Do 5: the readiness check said WAIT (or nothing restarts): remove the window it opened, silently (nobody
    was told); a window that was open before this run stays."""
    if path is None or prior:
        return
    try:
        with window_lock(path):
            os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"restart window NOT removed ({e}): remove {path} by hand; it expires by itself", file=sys.stderr)


def close_window(view: View, path: str | None, done: bool, word: str | None = None) -> None:
    """Remove the window and tell every live session (CC36: deploy-run keeps it open while plan steps remain)."""
    if path is None:
        return
    try:
        with window_lock(path):
            os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"restart window NOT removed ({e}): remove {path} by hand; it expires by itself", file=sys.stderr)
    word = word or ("deploy done" if done else "deploy stopped (a step failed); window closed")
    print("")
    # CC120: printed even with no live session to tell; /deploy and the deploy windows push main only after this line
    print(f"{word}: commits to main are open again")
    tell_all(view, f"{word}: commits to main are open again")


def tell_lines(view: View, rels: list[str]) -> list[str]:
    """Who to tell that their prompt is live, and what proof it owes: the session in its frontmatter (CC9). CC40: the
    line is written into that session's inbox, live or not, so a mid-turn, renamed or ended session reads it at its
    next prompt; SendMessage is only a nudge."""
    import prompt_plan as pp

    live = view.live
    by_sid = {str(s["session_id"]): s for s in view.sessions}
    by_rel = {p.rel: p for p in view.prompts}
    names = session_names(view)
    out = []
    for rel in rels:
        p = by_rel.get(rel)
        if p is None:
            continue
        sid = str(p.meta.get("session_id") or "")
        owes = pp.proof_row(p)["proof"] or "(no proof: line)"
        ref = f"{p.module}/{p.id or p.name}"
        to = who(sid, names, by_sid) if sid and sid in live else "(no live session: proof_owed recorded)"
        sent = notify(sid, "proof", f"{ref} is deployed (live); proof owed: {owes}. When it passes: "
                      f"command_center.py set {ref} done --close", ref=ref)
        out.append(f"Tell: {to} · {ref} · owes: {owes}" + (DELIVERED if sent else ""))
    return out


def mark_proof_owed(view: View, rels: list[str], no_commit: bool) -> list[str]:
    """CC26 Do 2: each of ``rels`` (the prompts a deploy just set deployed) gets ``proof_owed: <when it deployed>``
    (once), so its proof is listed in /cc until ``set … done``, not printed once and lost (L16, L19B 11-09). CC40: live
    holder or not (the relay was the only record for a live one). One commit; the rels it marked."""
    wanted = set(rels)
    marked: list[str] = []
    for p in view.prompts:
        if p.rel not in wanted or p.status != "deployed" or p.meta.get("proof_owed"):
            continue
        stages = p.meta.get("stages") if isinstance(p.meta.get("stages"), dict) else {}
        when = next((str(v) for v in (p.meta.get("deployed"), stages.get("deployed"))
                     if pc._parse_iso(v) is not None), _iso(view.now))
        meta = pc.write_meta(Path(str(view.spec["repo"])) / p.rel, {"proof_owed": when},
                             expect={"status": ("deployed",), "proof_owed": (None,)})
        if meta is not None:
            marked.append(p.rel)
    if marked:
        print("proof_owed recorded: "
              + ", ".join(f"{p.module}/{p.id or p.name}" for p in view.prompts if p.rel in marked))
        mods = list(dict.fromkeys(p.module for p in view.prompts if p.rel in marked))
        commit_change(view, mods, marked, f"docs(prompts): proof owed ({len(marked)})", no_commit)
    return marked


PROOF_FAIL_NOTE = re.compile(r"^\d{4}-\d{2}-\d{2}: proof_cmd FAIL")


def run_proofs(view: View, rels: list[str] | None, no_commit: bool, umap: dict | None = None,
               usage: Any = None, spawn_fn: Any = None) -> int:
    """CC47 Do 2-3: the ``proof_cmd`` of each deployed prompt in ``rels`` (None: every deployed prompt that has one),
    serially, under the runner's lock and the deploy guards (no Magnus build, no freeze), each checked against
    ``ai_usage_logs``. PASS → ``set done --close`` with the proof; FAIL → a short note, its inbox gets the last 20
    lines, it stays owed. The probe's output is never printed. 1 when any failed."""
    import prompt_proof as pf

    wanted = None if rels is None else set(rels)
    todo = [p for p in view.prompts if p.status == "deployed" and str(p.meta.get("proof_cmd") or "").strip()
            and (wanted is None or p.rel in wanted)]
    if not todo:
        return 0
    import prompt_deploy as pd
    import prompt_ready as pr

    opt = pf.options(view.spec)
    repo = str(view.spec["repo"])
    if umap is None:
        umap = pd.load_map(view.spec) or {}
    lock = pf.take_lock(str(opt["lock"]))
    print(f"\nproof_cmd: {len(todo)} to run" + ("" if lock else f": the runner's lock {opt['lock']} is held, so none "
                                                     "ran (they stay owed; `proofs --run` later)"))
    if lock is None:
        return 0

    def waits() -> list[str]:
        return [f"{c['name']}: {c['detail']}" for c in pr.guards(umap, {"steps": [], "units": []}) if not c["ok"]]

    usage = usage or pf.PsqlUsage(opt)
    failed, noted = 0, []
    try:
        for q in todo:
            cur = View(view.cfg, view.now)
            p = next((x for x in cur.prompts if x.rel == q.rel), None)
            if p is None or p.status != "deployed":
                continue
            ref = ref_of(p)
            got = pf.run_one(p.meta.get("proof_cmd"), p.meta.get("proof_account"), module=p.module,
                             ident=str(p.id or p.name), repo=repo, opt=opt, now=time.time(), usage=usage,
                             guards=waits, **({"spawn_fn": spawn_fn} if spawn_fn else {}))
            where = f" · {got['log']}" if got.get("log") else ""
            if got["verdict"] == "skipped":
                print(f"  {ref}: SKIPPED ({got['why']}); stays owed")
                continue
            if got["verdict"] == "pass":
                proof = f"{got['cmd']} exit 0 · {got['usage']}{where}"
                print(f"  {ref}: PASS · {got['usage']}{where}")
                holder = pc.live_holder(p.meta, cur.live, own_sid())
                if holder:  # CC41: a live holder's prompt is never set over it; it is told instead
                    sent = notify(holder, "proof", f"{ref}: proof_cmd passed ({proof}). Set it: command_center.py set "
                                  f"{ref} done --proof \"{proof}\" --close", ref=ref)
                    print(f"  Tell: [{holder[:8]}] · {ref} · proof_cmd passed: set done --close" + (DELIVERED if sent else ""))
                    continue
                ns = parse_args(["set", p.rel, "done", "--proof", proof, "--expect-status", "deployed", "--close",
                                 *(["--no-commit"] if no_commit else [])])
                if cmd_set(View(view.cfg, view.now), ns) not in (0, 1):  # 1 = written, the close comment not posted
                    print(f"  {ref}: passed but `set done` was refused; stays owed")
                continue
            failed += 1
            note = (f"proof_cmd FAIL: {got['why']}" + (f" · {got['usage']}" if got.get("usage") else "")
                    + where).replace("; ", ", ")  # one notes segment, so the next failure can replace it
            print(f"  {ref}: FAIL ({got['why']}){where}; stays owed")
            day = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d")
            # only the latest failure is kept: the frontmatter stays under pc.HEAD_BYTES however often it fails
            kept = [x for x in str(p.meta.get("notes") or "").split("; ") if x and not PROOF_FAIL_NOTE.match(x)]
            if pc.write_meta(Path(repo) / p.rel, {"notes": "; ".join([*kept, f"{day}: {note[:300]}"])},
                             expect={"status": ("deployed",)}) is not None:
                noted.append(p)
            sid = str(p.meta.get("session_id") or "")
            lines = got.get("tail") or []
            sent = notify(sid, "proof", f"{ref}: {note}. Last {len(lines)} lines of the log:\n" + "\n".join(lines), ref=ref)
            print(f"  Tell: {('[' + sid[:8] + ']') if sid else '(no session)'} · {ref} · {note}" + (DELIVERED if sent else ""))
    finally:
        lock.close()
    if noted:
        commit_change(view, list(dict.fromkeys(p.module for p in noted)), [p.rel for p in noted],
                      f"docs(prompts): proof_cmd failed ({len(noted)})", no_commit)
    return 1 if failed else 0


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


def own_sid() -> str | None:
    """This process's session: the env var's, else the one Claude Code session it runs under."""
    import prompt_ready as pr

    own = pr.own_session()
    if own:
        return own
    try:
        ids = sorted(pr.own_session_ids())
    except OSError:
        return None
    return ids[0] if len(ids) == 1 else None


def inbox_mine(args: argparse.Namespace) -> int:
    """CC40 Do 4: this session's inbox, oldest first, read or not; the unread ones are marked read."""
    import prompt_inbox as pin

    sid = own_sid()
    if not sid:
        print("inbox --mine: no session (CLAUDE_SESSION_ID unset and no Claude Code session above this process)",
              file=sys.stderr)
        return 2
    rows = pin.load(sid)
    if args.json:
        print(json.dumps({"session": sid, "messages": rows}, indent=1, default=str))
    else:
        print(f"Inbox of {sid[:8]} · {len(rows)} messages, oldest first")
        for r in rows:
            print(f"  {'unread' if not r.get('read_at') else 'read  '} {r.get('at')} {r.get('kind')}: {r.get('text')}")
        if not rows:
            print("  none")
    pin.mark_read(sid, [r["id"] for r in rows if not r.get("read_at")])
    return 0


def cmd_ask(view: View, args: argparse.Namespace) -> int:
    """CC59: record what this session needs from the owner (``prompt_asks``); the prompt and session come from this
    session's claim (a conductor session with no claim yet: ``CC_CONDUCTOR_PROMPT``, CC61). A coordinator-launched session (``CC_CONDUCTOR=1``) then ends its turn (README, Start)."""
    import prompt_asks as pa

    sid = own_sid()
    mine = session_prompts(view, sid)
    given = os.environ.get("CC_CONDUCTOR_PROMPT") if os.environ.get("CC_CONDUCTOR") == "1" else None
    if not mine and not given and os.environ.get("CC_CONDUCTOR") == "1":  # CC95: the daemon drops the variable
        import prompt_conduct as pcd

        given = pcd.ref_of_session(sid)
    adopted = None
    if not mine and given and given.startswith("adopt/"):  # CC65: an adopted hand session that held no prompt
        import prompt_conduct as pcd

        if given not in (pcd.load_state().get("sessions") or {}):
            print(f"ask: CC_CONDUCTOR_PROMPT {given}: the conductor does not track it", file=sys.stderr)
            return 2
        adopted = given
    elif not mine and given:  # CC61: a conductor session before its claim (a resumed copy has a new id)
        try:
            mine = [find_prompt(view, given)]
        except LookupError as e:
            print(f"ask: CC_CONDUCTOR_PROMPT {given}: {e}", file=sys.stderr)
            return 2
    if len(mine) != 1 and not adopted:
        print("ask: this session holds no prompt: claim one (`run <path>`) first" if not mine else
              "ask: this session holds " + ", ".join(ref_of(q) for q in mine) + ": set all but one back first",
              file=sys.stderr)
        return 2
    if not args.text and not args.file:
        print("ask: give --text or --file", file=sys.stderr)
        return 2
    if args.kind == "cost" and args.cost is None:
        print("ask cost: give --cost <credits>", file=sys.stderr)
        return 2
    path = os.path.abspath(args.file) if args.file else None
    if path and not os.path.isfile(path):
        print(f"ask: no such file: {path}", file=sys.stderr)
        return 2
    row = pa.add(adopted or ref_of(mine[0]), sid, args.kind, text=args.text, file=path, cost=args.cost, now=view.now)
    print(f"written: ask {row['id']} {row['prompt']} {row['kind']}", flush=True)
    print("end your turn: the owner answers on the coordinator page")
    return 0


def ask_line(r: dict[str, Any]) -> str:
    cost = f" {r['cost_credits']:g} cr" if isinstance(r.get("cost_credits"), (int, float)) else ""
    what = r.get("text") or r.get("file") or ""
    state = f"{r['answer_kind']}: {r.get('answer') or ''}".rstrip(": ") if r.get("answer_kind") else "open"
    import prompt_conduct as pcd

    if r.get("answer_kind") == "approve" and r.get("answer") == pcd.AUTO_APPROVED:
        state = "auto-approved (owner toggle)"  # CC77
    return f"  {r['id']} {str(r.get('at') or '')[11:16]} {r.get('prompt')} {r.get('kind')}{cost} {what} · {state}"


def cmd_asks(view: View, args: argparse.Namespace) -> int:
    """CC59: the asks background sessions recorded, oldest first (``--open``: the unanswered ones)."""
    import prompt_asks as pa

    if args.close_finished:  # CC123: the owner's one action; the tick does the same every run
        import prompt_conduct as pcd

        lines = pcd.close_stale(pa.load(), {ref_of(p): p.status for p in view.prompts}, args.dry_run, view.now)
        print(f"{'Would close' if args.dry_run else 'Closed'} {len(lines)} card(s) on finished prompts"
              + (" (dry run: nothing changed)" if args.dry_run else ""))
        print("\n".join(f"  {x}" for x in lines) if lines else "  none")
        import shutil

        c = pcd.config(view.spec)  # CC124: then the sessions on those prompts
        c["claude_bin"] = c.get("claude_bin") or os.environ.get("CC_CLAUDE_BIN") or shutil.which("claude") or "claude"
        agents, why = read_agents(c)
        if agents is None:
            print(f"Sessions to stop: {why}")
            return 0

        def run(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
            try:
                r = subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=c["cwd"],
                                   env={**os.environ, **env})
            except (OSError, subprocess.TimeoutExpired) as e:
                return 1, type(e).__name__
            return r.returncode, (r.stdout + r.stderr)

        lines = pcd.stop_finished(pcd.finished_jobs(agents, job_prompts(view), pa.load(), own_sid()), run,
                                  c["claude_bin"], args.dry_run, lambda sid, pid: stop_refusal_for(view, sid, pid),
                                  {a["sessionId"]: a.get("pid") for a in agents if a.get("sessionId")})
        print(f"Sessions to stop ({len(lines)}) (dry run: nothing changed)" if args.dry_run
              else f"Stopped {sum(x.startswith('stopped ') for x in lines)} session(s) on finished prompts")
        print("\n".join(f"  {x}" for x in lines) if lines else "  none")
        return 0
    rows = pa.open_asks() if args.open else pa.load()
    if args.json:
        print(json.dumps({"now": _iso(view.now), "asks": rows}, indent=1, default=str))
        return 0
    import prompt_conduct as pcd

    auto = "ON" if pcd.config(view.spec).get("auto_approve_plans") else "OFF"
    print(f"Asks · {len(rows)} {'open' if args.open else 'in all'}, oldest first · auto-approve plans {auto}")
    print("\n".join(ask_line(r) for r in rows) if rows else "  none")
    filed = filed_rows(view)  # CC78
    if filed:
        print(f"\nFiled for you ({len(filed)})")
        for f in filed:
            print(f"  {f['ref']} {fit(f['title'], 70)} · filed by {f['filed_by'][:8]}" + (f" · {f['auto']}" if f["auto"] else ""))
            print("\n".join(f"      → {x}" for x in filed_commands(f["ref"])))
    return 0


def _set_conduct_key(key: str, value: Callable[[Any], Any]) -> tuple[Path, Any]:
    """Write ``prompts.conduct.<key>`` = ``value(current)`` in the tracker config, the only key it changes (locked,
    tmp + replace); (path, the new value). ``value`` may raise ValueError to write nothing."""
    import secrets

    import session_tracker

    path = Path(session_tracker.config_path())
    with open(path.with_name(path.name + ".lock"), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        cfg = json.loads(path.read_text())
        conduct = cfg.setdefault("prompts", {}).setdefault("conduct", {})
        conduct[key] = got = value(conduct.get(key))
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(2)}.tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    return path, got


def set_conduct_enabled(on: bool) -> Path:
    """CC60 ``conduct on|off``: write ``prompts.conduct.enabled``, the only key it changes."""
    return _set_conduct_key("enabled", lambda _: on)[0]


def set_auto_approve_plans(on: bool) -> Path:
    """CC77 ``conduct auto-approve on|off`` and the desk's ``auto_approve`` press: write
    ``prompts.conduct.auto_approve_plans``, the only key it changes."""
    return _set_conduct_key("auto_approve_plans", lambda _: on)[0]


def set_auto_start(on: bool) -> Path:
    """CC84 ``conduct auto-start on|off`` and the desk's ``auto_start`` press: write ``prompts.conduct.auto_start``, the
    only key it changes (Pause all is ``enabled``)."""
    return _set_conduct_key("auto_start", lambda _: on)[0]


def set_auto_approve_hold(reason: str, on: bool) -> Path:
    """CC142 ``conduct auto-approve hold <reason> on|off``: write ``prompts.conduct.auto_approve_holds.<reason>``, the
    only value it changes; ValueError (nothing written) for a reason outside ``prompt_conduct.HOLDS``."""
    import prompt_conduct as pcd

    if reason not in pcd.HOLDS:
        raise ValueError(f"no auto-approve hold {reason!r}")
    return _set_conduct_key("auto_approve_holds",
                            lambda cur: {**(cur if isinstance(cur, dict) else {}), reason: bool(on)})[0]


def set_conduct_setting(key: str, value: bool) -> Path:
    """CC142: the desk's ``setting`` press: one key of ``prompt_desk.SETTING_KEYS`` through its own setter; ValueError
    (nothing written) for any other key."""
    import prompt_desk as pdesk

    if key not in pdesk.SETTING_KEYS:
        raise ValueError(f"setting {key!r} is not allowed")
    if key.startswith("auto_approve_holds."):
        return set_auto_approve_hold(key.split(".", 1)[1], value)
    return {"auto_start": set_auto_start, "auto_approve_plans": set_auto_approve_plans,
            "enabled": set_conduct_enabled}[key](bool(value))


def set_conduct_only(edit: Callable[[list[str]], list[str]]) -> list[str]:
    """CC64: the conductor's queue ``prompts.conduct.only`` = ``edit(current)`` under the config lock; the new list."""
    return _set_conduct_key("only", lambda cur: edit(list(cur) if isinstance(cur, list) else []))[1]


CLOSED = "none"  # CC66: ``only == ["none"]`` = a closed queue: decide skips every ref not in it, so nothing starts


def queue_add(view: View, ref: str) -> str:
    """CC64 ``conduct add`` (and a Start from the page): put a prompt in the queue, by any ``find_prompt`` form,
    stored as module/ID. LookupError (unknown) or ValueError (closed: it would never start); the line to print."""
    import prompt_conduct as pcd

    p = find_prompt(view, ref)
    if p.status in pcd.FINISHED:
        raise ValueError(f"{ref_of(p)} is {p.status}: it would never start, not queued")
    laptop = pc.laptop_hold(p.meta)  # CC108
    if laptop:
        raise ValueError(f"{pc.laptop_refusal(ref_of(p), laptop)}: not queued")
    r, was = ref_of(p), []
    if _auto_open():  # CC68: a Start on the open auto queue OKs this prompt (a paid one too); the queue stays open
        starts = _set_conduct_key("owner_starts", lambda cur: (
            was.append(r in (cur or [])) or (list(cur or []) if r in (cur or []) else [*(cur or []), r])))[1]
        return f"{'already queued' if was[0] else 'queued'} {r} · {queue_line(view, [])} · owner Starts: " \
               + ", ".join(starts)

    def edit(cur: list[str]) -> list[str]:
        cur = [x for x in cur if x != CLOSED]  # CC66: a real ref replaces the closed sentinel
        was.append(r in cur)
        return cur if r in cur else [*cur, r]

    only = set_conduct_only(edit)
    return f"{'already queued' if was[0] else 'queued'} {r} · {queue_line(view, only)}"


def _auto_open() -> bool:
    """CC68: auto mode with an open queue (``only == []``), where a Start or Remove edits ``owner_starts``."""
    import prompt_conduct as pcd

    c = pcd.config(pc.prompts_cfg(load_config()))
    return c.get("cap_mode") == "auto" and not c.get("only")


def queue_remove(view: View, ref: str, open_: bool) -> str:
    """CC64 ``conduct remove``: take a ref out. CC66: taking out the last one CLOSES the queue (``["none"]``,
    nothing starts); only ``open_`` (``--open``) empties it (= anything in ``cc next``)."""
    try:
        r = ref_of(find_prompt(view, ref))
    except LookupError:
        r = ref.strip()
    if _auto_open():  # CC68: take back an owner Start; the open queue stays open
        def drop(cur: Any) -> list[str]:
            cur = list(cur or [])
            if r not in cur:
                raise ValueError(f"{r} is not queued ({queue_line(view, [])})")
            return [x for x in cur if x != r]

        _set_conduct_key("owner_starts", drop)
        return f"removed {r} · {queue_line(view, [])}"

    def edit(cur: list[str]) -> list[str]:
        if r not in cur:
            raise ValueError(f"{r} is not queued ({queue_line(view, cur)})")
        rest = [x for x in cur if x != r]
        return rest if rest or open_ else [CLOSED]

    only = set_conduct_only(edit)
    return f"removed {r} · {queue_line(view, only)}"


def queue_close() -> str:
    """CC66 ``conduct close`` (and Start nothing on the page): ``only = ["none"]``, so nothing starts."""
    set_conduct_only(lambda _: [CLOSED])
    return "queue: closed (nothing starts)"


def queue_open() -> str:
    """CC66: open the queue (``only = []``: anything in ``cc next``), only from the page's confirmed Open."""
    set_conduct_only(lambda _: [])
    return "queue: open: anything in cc next"


def queue_line(view: View, only: list[str] | None) -> str:
    """The queue in words: each ref (a finished one marked), closed, or open."""
    import prompt_conduct as pcd

    if not only:
        return "queue: open: anything in cc next"
    if only == [CLOSED]:
        return "queue: closed (nothing starts)"
    status = {ref_of(p): p.status for p in view.prompts}
    return "queue: " + ", ".join(f"{r} ({status[r]}: never starts)" if status.get(r) in pcd.FINISHED else r
                                 for r in only)


def open_needs(p: pc.Prompt) -> str:
    """What the prompt still waits on the owner for: ``owner_ask``, but "answered: <words>" asks nothing (the inbox's
    rule)."""
    ask = owner_ask(p)
    return "" if ANSWERED.match(ask) else ask


def read_agents(c: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, str | None]:
    """``claude agents --json --all``, or (None, why) when it cannot be read."""
    try:
        r = subprocess.run([c["claude_bin"], "agents", "--json", "--all"], capture_output=True, text=True,
                           timeout=60, cwd=c["cwd"])
        agents = json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return None, f"`claude agents --json` failed: {type(e).__name__}"
    if not isinstance(agents, list):
        return None, f"`claude agents --json` failed (exit {r.returncode}): {r.stderr.strip()[:200]}"
    return agents, None


def job_prompts(view: View) -> list[dict[str, Any]]:
    """CC124: each prompt's ref, status, session ids (``previous_sessions`` + ``session_id``) and file name, for
    ``prompt_conduct.finished_jobs``."""
    out = []
    for p in view.prompts:
        prev = p.meta.get("previous_sessions")
        out.append({"ref": ref_of(p), "status": p.status,
                    "sids": [str(x) for x in [*(prev if isinstance(prev, list) else []), p.meta.get("session_id")]
                             if x],
                    "file": os.path.basename(p.rel)})
    return out


def conduct_inputs(view: View, c: dict[str, Any],
                   candidates: bool = True) -> tuple[dict[str, Any] | None, str | None]:
    """What a tick decides from (``prompt_conduct.decide``), or (None, why) when ``claude agents`` cannot be read.
    CC140: ``candidates=False`` (the fast lane, which launches nothing) skips the ``cc next`` order: ~15 s live."""
    import glob

    import prompt_asks as pa
    import prompt_conduct as pcd
    import slots

    agents, why = read_agents(c)
    if agents is None:
        return None, why
    cands: list[dict[str, Any]] = []
    if candidates:
        try:
            umap = view.unit_map()
        except (OSError, ValueError):
            umap = None
        cands = conduct_candidates(view, umap)
    mem_gb, pace = tick_gauges(view)
    state = pcd.load_state()
    plans = Path(os.path.expanduser(c["plans_dir"]))
    plan_files = {}
    for e in state["sessions"].values():
        for a in agents:
            sid = a.get("sessionId")
            if sid and a.get("name") == e.get("name"):
                hits = sorted(glob.glob(str(plans / f"*{glob.escape(sid)}*.md")), key=os.path.getmtime)
                if hits:
                    plan_files[sid] = hits[-1]
    tree = pcd.proc_tree()
    hand = [a for a in agents if a.get("pid") and a.get("kind") == "interactive"]
    facts: dict[tuple[str, str], dict[str, Any]] = {}

    def stall_facts(ref: str, sid: str | None) -> dict[str, Any]:
        """CC131: read only for a session that may be stalled (decide asks), once per tick; the prompt's worktree
        names the last commit."""
        key = (ref, str(sid or ""))
        if key not in facts:
            f = pcd.stall_facts(sid, view.now)
            try:
                f.update(stall_commit(view, ref, facts))
            except Exception:  # noqa: BLE001 - a commit line is a nicety; the facts stand without it
                pass
            facts[key] = f
        return facts[key]

    return {"now": view.now, "cfg": c, "agents": agents, "asks": pa.load(),
            "status": {ref_of(p): p.status for p in view.prompts},
            "holder": {ref_of(p): str(p.meta.get("session_id") or "") for p in view.prompts if p.meta.get("session_id")},
            "live": set(view.live), "candidates": cands, "guard": slots.guard_reason(), "pace": pace,
            "plan_files": plan_files, "mem_gb": mem_gb,
            "idle_procs": pcd.idle_procs(state, agents, tree),  # CC97
            "stall_facts": stall_facts,  # CC131
            "hand_mb": (len(hand), sum(pcd.tree_mb(int(a["pid"]), tree) for a in hand)),  # reported, never closed
            "own_sid": os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID")}, None


def stall_commit(view: View, ref: str, memo: dict[Any, Any]) -> dict[str, str]:
    """CC131: ``{commit, branch, worktree}`` of the prompt's worktree (``prompt_conduct._worktree_for`` over the app's
    and the hooks repo's worktrees, listed once per tick in ``memo``), {} when none is found."""
    import prompt_conduct as pcd

    if ("worktrees",) not in memo:
        repo = Path(os.path.expanduser(str(view.spec["repo"])))
        memo[("worktrees",)] = [*git_worktrees(repo), *git_worktrees(pcd.REPO)]
    p = find_prompt(view, ref)
    wt = pcd._worktree_for({"ref": ref_of(p), "text": " ".join([meta_str(p, "notes"), meta_str(p, "progress")])},
                           memo[("worktrees",)])
    if not wt:
        return {}
    r = subprocess.run(["git", "-C", str(wt["path"]), "log", "-1", "--format=%h %s"], capture_output=True, text=True,
                       timeout=20)
    line = r.stdout.strip()[:100] if r.returncode == 0 else ""
    return {"branch": str(wt.get("branch") or ""), "worktree": str(wt["path"]), **({"commit": line} if line else {})}


def tick_gauges(view: View) -> tuple[float | None, float | None]:
    """(MemAvailable in GB, this week's usage %), each None when unread: what a tick and ``conduct-pick`` stop on."""
    import slots
    import usage_cache as uc

    kb = slots.memory().get("available_kb")  # CC68: auto mode's cap follows MemAvailable (slots' own reader)
    ucfg = (view.spec or {}).get("usage")
    pace = uc.summary(uc.load(str(ucfg.get("cache") or uc.DEFAULT_CACHE)), ucfg, view.now)["pct"] \
        if isinstance(ucfg, dict) else None
    return (None if kb is None else kb / 1048576), pace


def conduct_candidates(view: View, umap: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The prompts a tick may start (``next_prompts``' start rows), each with its open ``needs_owner`` and cost.

    CC86: when only queued prompts may start, they go first, so an unqueued one never holds a queued one by overlap.
    With ``only`` set, ``owner_starts`` does not count: ``decide`` skips a ref outside ``only``."""
    import prompt_conduct as pcd
    import prompt_plan as pp

    c = pcd.config(view.spec)
    first = frozenset(c["only"] or (c["owner_starts"] if not c["auto_start"] else []) or [])  # "none" is no ref
    by_rel = {p.rel: p for p in view.prompts}
    repo = Path(os.path.expanduser(str(view.spec["repo"])))
    return [{"ref": ref_of(by_rel[row["rel"]]), "path": str(repo / row["rel"]), "needs_owner": open_needs(by_rel[row["rel"]]),
             "cost": meta_str(by_rel[row["rel"]], "cost"),  # CC68: a paid prompt waits on the owner's Start
             **filed_fields(view, by_rel[row["rel"]])}
            for row in pp.next_prompts(view, umap, True, first)["start"] if row["rel"] in by_rel]


# --- CC78: prompts a session filed ---------------------------------------------------------------------------------

FILED_OPEN = ("pending", "blocked")


def filed_fields(view: View, p: pc.Prompt) -> dict[str, Any]:
    """What ``prompt_conduct.filed_gate`` needs of a filed prompt; {} for one with no ``filed_by``."""
    import prompt_conduct as pcd
    import prompt_plan as pp

    by = meta_str(p, "filed_by").strip()
    if not by:
        return {}
    n = sum(meta_str(q, "filed_by").strip() == by for q in view.prompts)
    return {"filed_by": by, "accepted": "yes" if meta_str(p, "accepted").strip().lower() == "yes" else "no",
            "filed_over_cap": n > pcd.FILED_CAP, "text": pp.body_of(p)}


def filed_rows(view: View) -> list[dict[str, Any]]:
    """The filed prompts not started and not accepted, oldest first: {ref, rel, title, filed_by, at, evidence, cost,
    auto} (``auto`` = why it starts without an Accept, "" when it waits)."""
    import prompt_conduct as pcd

    out = []
    for p in view.prompts:
        f = filed_fields(view, p) if p.status in FILED_OPEN else {}
        if not f or f["accepted"] == "yes":
            continue
        ok, why = pcd.filed_gate({**f, "cost": meta_str(p, "cost"), "needs_owner": open_needs(p)})
        since = _since(p)
        out.append({"ref": ref_of(p), "rel": p.rel, "title": p.title or p.name, "filed_by": f["filed_by"],
                    "at": _iso(since) if since is not None else "", "evidence": pcd.section(f["text"], "Evidence"),
                    "cost": meta_str(p, "cost"), "auto": why if ok else ""})
    return sorted(out, key=lambda r: (r["at"], r["ref"]))


def filed_commands(ref: str) -> list[str]:
    return [f"cc accept {ref}", f"cc merge {ref} --into <ref2>", f"cc drop {ref}"]


def filed_prompt(view: View, ref: str) -> pc.Prompt:
    """The open filed prompt ``ref``, else ValueError."""
    try:
        p = find_prompt(view, ref)
    except LookupError as e:
        raise ValueError(str(e)) from None
    if not meta_str(p, "filed_by").strip():
        raise ValueError(f"{ref_of(p)} has no filed_by: no session filed it, so there is nothing to accept, drop or merge")
    if p.status in pc.CLOSED:
        raise ValueError(f"{ref_of(p)} is {p.status}")
    return p


def filed_set(view: View, p: pc.Prompt, status: str, note: str) -> str:
    """``set <p> <status> --add-note <note>``, closing its issue when it has one; nothing is deleted."""
    import io

    argv = ["set", p.rel, status, "--add-note", note, *(["--close"] if pi.issues_of(p.meta) else [])]
    buf, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        rc = cmd_set(View(view.cfg, view.now), parse_args(argv))
    if rc not in (0, 1):  # 1 = written, its issue not closed
        raise ValueError(" ".join(err.getvalue().split())[:160] or f"set exit {rc}")
    return f"{ref_of(p)}: {p.status} → {status} ({note})" + (" · its issue was NOT closed" if rc else "")


def filed_accept(view: View, ref: str) -> str:
    """Write ``accepted: yes``, the only key it changes: the next tick may start the prompt."""
    import io

    p = filed_prompt(view, ref)
    if meta_str(p, "accepted").strip().lower() == "yes":
        return f"{ref_of(p)}: already accepted"
    if pc.write_meta(p.path, {"accepted": "yes"}, expect={"filed_by": (p.meta.get("filed_by"),)}) is None:
        raise ValueError(f"{p.rel} changed while writing; not accepted")
    with contextlib.redirect_stdout(io.StringIO()):
        sha = commit_change(view, [p.module], [p.rel], f"docs(prompts): {ref_of(p)} accepted by the owner", False)
    return f"{ref_of(p)}: accepted; the next tick may start it" + ("" if sha else " · NOT committed (git refused)")


def filed_drop(view: View, ref: str) -> str:
    return filed_set(view, filed_prompt(view, ref), "skipped", "dropped by the owner")


def filed_merge(view: View, ref: str, into: str) -> str:
    """``ref`` becomes superseded by the open prompt ``into``, whose issue gets one comment with its evidence."""
    import io

    import prompt_conduct as pcd
    import prompt_plan as pp
    import prompt_sync as ps

    p = filed_prompt(view, ref)
    try:
        q = find_prompt(view, into)
    except LookupError as e:
        raise ValueError(str(e)) from None
    if q.rel == p.rel:
        raise ValueError(f"{ref_of(p)} cannot be merged into itself")
    if q.status in pc.CLOSED:
        raise ValueError(f"{ref_of(q)} is {q.status}: merge into an open prompt")
    evidence = " ".join(ps.redact(pcd.section(pp.body_of(p), "Evidence")).split())[:600]
    line = filed_set(view, p, "superseded", f"superseded by {q.rel}")
    numbers = pi.issues_of(q.meta)
    if not numbers:
        return line + f" · {ref_of(q)} has no issue to tell"
    with contextlib.redirect_stdout(io.StringIO()):
        told = post_comment(view, str(numbers[0]), f"{ref_of(p)} ({p.title or p.name}) was merged into this one. "
                                                   f"Its evidence: {evidence or 'none given'}")
    return line + (f" · #{numbers[0]} told" if told else f" · #{numbers[0]} NOT told")


def cmd_filed(view: View, args: argparse.Namespace) -> int:
    """CC78: ``accept <ref>``, ``drop <ref>``, ``merge <ref> --into <ref2>``: the owner's answers to a filed prompt."""
    try:
        print(filed_merge(view, args.ref, args.into) if args.cmd == "merge" else
              filed_drop(view, args.ref) if args.cmd == "drop" else filed_accept(view, args.ref))
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    return 0


def write_needs_answer(view: View, ref: str, words: str | dict[Any, str]) -> str:
    """CC71: ``set <ref> <its status> --needs-owner "answered: <words>"`` for a decision answered on the page; a live
    holder is written over with ``--force`` (the answer lands in its inbox). Refused (ValueError): a closed prompt, or
    one that asks the owner nothing. The words are the owner's own from the page; no quote check is involved (a needs
    answer is not an owner OK for a restart, CC42 is unchanged). CC99: ``words`` may be ``{part number: words}``: the
    parts it does not name stay open with their numbers, and ``answered: …`` is written when none is left. Each answer
    also goes into the notes, up to ``NEEDS_TEXT_CAP`` characters. An unknown part or an empty answer is refused."""
    import io

    import prompt_sync as ps

    p = find_prompt(view, ref)
    if p.status in pc.CLOSED:
        raise ValueError(f"{ref_of(p)} is {p.status}")
    if not meta_str(p, "needs_owner").strip():
        raise ValueError(f"{ref_of(p)} asks the owner nothing now")
    if isinstance(words, dict):
        words, note = part_answers(p, words)
    else:
        note = f'owner answered "{fit(meta_str(p, "needs_owner"), 80)}": ' + ps.needs_words(
            re.sub(r"^answered:\s*", "", words))
    holder = pc.live_holder(p.meta, view.live, own_sid())
    argv = ["set", p.rel, p.status, f"--needs-owner={words}", f"--notes={note}",
            *(["--force", "owner answered on the Approval Desk"] if holder else [])]
    buf, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        rc = cmd_set(View(view.cfg, view.now), parse_args(argv))
    if rc not in (0, 1):  # 1 = written, a comment not posted
        raise ValueError(" ".join(err.getvalue().split())[:160] or f"set exit {rc}")
    return f"{ref_of(p)}: needs_owner {words[:80]}" + (f" (holder {holder[:8]} told)" if holder else "")


def part_answers(p: pc.Prompt, words: dict[Any, str]) -> tuple[str, str]:
    """CC99: (the new ``needs_owner``, the note) once the owner answered the parts ``words`` names."""
    import prompt_sync as ps

    ask = open_needs(p)
    lead, parts = ps.split_parts(ask)
    numbered = bool(parts)
    if not numbered:
        lead, parts = "", [(1, lead)] if lead else []
    try:
        got = {int(n): ps.needs_words(w) for n, w in words.items()}
    except (TypeError, ValueError):
        raise ValueError(f"{ref_of(p)}: an answer names a part by its number") from None
    unknown = sorted(set(got) - {n for n, _ in parts})
    if unknown or not got or not all(got.values()):
        raise ValueError(f"{ref_of(p)} has no open part {unknown[0]}" if unknown else f"{ref_of(p)}: an answer is empty")
    mark = (lambda n: f"({n}) ") if numbered else (lambda n: "")
    note = "; ".join(f'owner answered {mark(n)}"{fit(t, 80)}": {got[n]}' for n, t in parts if n in got)
    left = [(n, t) for n, t in parts if n not in got]
    if left:
        return f"{lead} ".lstrip() + "; ".join(f"({n}) {t}" for n, t in left), note
    earlier = numbered and [n for n, _ in parts] != list(range(1, len(parts) + 1))
    return ("answered: " + "; ".join(mark(n) + got[n] for n, _ in parts)
            + (" (the parts answered earlier are in the notes)" if earlier else "")), note


def git_worktrees(repo: str | Path) -> list[dict[str, Any]]:
    """CC70: ``[{path, branch}]`` from one ``git worktree list --porcelain`` ([] when git fails)."""
    try:
        r = subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], capture_output=True, text=True,
                           timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out: list[dict[str, Any]] = []
    for line in r.stdout.splitlines() if r.returncode == 0 else []:
        if line.startswith("worktree "):
            out.append({"path": line[9:].strip(), "branch": None})
        elif line.startswith("branch ") and out:
            out[-1]["branch"] = line[7:].strip().removeprefix("refs/heads/")
    return out


def adopt_inputs(view: View, refs: list[str], c: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """CC70: ``prompt_conduct.adopt_prompt_plan``'s inputs for each ref: the prompt (its notes, progress and its
    sessions' worktrees are where its branch is named), its sessions oldest first (its ``session_id``, its
    ``previous_sessions`` and every tracker record whose ``prompt_file`` is its file), the live sessions with their
    terminals and the worktrees. An unknown ref is left out (the plan refuses it)."""
    import glob

    import prompt_conduct as pcd

    if not refs:
        return {}
    repo = Path(os.path.expanduser(str(view.spec["repo"])))
    plans = Path(os.path.expanduser(c["plans_dir"]))
    wts = [*git_worktrees(repo), *git_worktrees(pcd.REPO)]  # the app repo's and the hooks repo's
    live = hand_live(view)
    kinds = {str(d.get("sessionId")): d.get("kind") for d in view._once("claude", lambda: pc.claude_sessions(with_dead=True))}
    recs = {str(s.get("session_id")): s for s in view.sessions if s.get("session_id")}
    out: dict[str, dict[str, Any]] = {}
    for ref in refs:
        try:
            p = find_prompt(view, ref)
        except LookupError:
            continue
        name = Path(p.rel).name
        sids = [str(x) for x in [*(p.meta.get("previous_sessions") or []), p.meta.get("session_id")] if x]
        sids += [sid for sid, s in recs.items() if Path(str(s.get("prompt_file") or "")).name == name
                 and sid not in sids]
        rows = []
        for sid in dict.fromkeys(sids):
            s = recs.get(sid, {})
            tp = str(s.get("transcript_path") or "")
            rows.append({"sid": sid, "transcript": bool(tp) and os.path.isfile(tp), "cwd": s.get("cwd"),
                         "has_plan": bool(glob.glob(str(plans / f"*{glob.escape(sid)}*.md"))),
                         "kind": kinds.get(sid), "started": str(s.get("started") or ""),
                         "worktree": s.get("worktree") or "", "branch": s.get("branch") or ""})
        rows.sort(key=lambda r: r["started"])
        text = " ".join([meta_str(p, "notes"), meta_str(p, "progress"),
                         *(f"{r['worktree']} {r['branch']}" for r in rows if r["worktree"])])
        out[ref_of(p)] = {"prompt": {"ref": ref_of(p), "path": str(repo / p.rel), "status": p.status,
                                     "session_id": str(p.meta.get("session_id") or ""), "text": text},
                          "sessions": rows, "live": live, "worktrees": wts}
    return out


def adopt_queue(view: View, ref: str, c: dict[str, Any], dry_run: bool = False) -> str:
    """CC70 ``conduct adopt`` (and the page's Adopt): check the plan now, then put the ref in the conductor state's
    ``adopt`` list; the next tick applies it (``decide``). The caller holds the tick lock (a tick's own page press
    runs inside it). ValueError: refused (unknown, not stuck, live holder, tracked). ``dry_run``: the plan only."""
    import prompt_conduct as pcd

    p = find_prompt(view, ref)
    r = ref_of(p)
    st = pcd.load_state()
    plan = _adopt_plan_for(view, r, c, st)
    if "refuse" in plan:
        raise ValueError(plan["refuse"])
    where = f" (branch {plan['branch']} in {plan['worktree']})" if plan.get("branch") else ""
    how = "resume its last session" if plan["how"] == "resume" else "start a fresh land-only session" + where
    lines = [f"{'dry run: ' if dry_run else ''}adopt {r}: the next tick will {how}"]
    lines += ["  " + pcd.command_line(a) for a in plan["actions"]]
    if dry_run:
        return "\n".join(lines + ["dry run: nothing queued"])
    if r not in (st.get("adopt") or []):
        st["adopt"] = [*(st.get("adopt") or []), r]
        pcd.save_state(st)
    else:
        lines[0] += " (already queued)"
    if not c.get("enabled"):
        lines.append("conduct is OFF: nothing is adopted until `conduct on`")
    return "\n".join(lines)


def _adopt_plan_for(view: View, ref: str, c: dict[str, Any], st: dict[str, Any]) -> dict[str, Any]:
    import prompt_conduct as pcd

    got = adopt_inputs(view, [ref], c).get(ref)
    if not got:
        return {"refuse": f"{ref}: unknown prompt"}
    return pcd.adopt_prompt_plan(got["prompt"], got["sessions"], got["live"], got["worktrees"], st, c, view.now)


def desk_target(agents: list[dict[str, Any]], state: dict[str, Any], sid: str
                ) -> tuple[dict[str, Any] | None, str | None]:
    """CC89: (the listed agent whose full id is ``sid``, the ref of the conductor entry it runs); (None, None) = not on
    the board. Exact ids only."""
    import prompt_conduct as pcd

    row = next((a for a in listed_agents(agents) if a["sessionId"] == sid), None)
    ref = next((r for r, e in state["sessions"].items()
                if (pcd._row_for(e, agents) or {}).get("sessionId", e.get("sid")) == sid), None)
    return row, ref


def stop_refusal_for(view: View, sid: str, pid: Any) -> str | None:
    """CC89/CC97: why session ``sid`` (process ``pid``) must not be stopped now: restart window, deploy locks, a merge
    or commit under its process, a half-done merge in either repo. The desk's stop and the tick's free share it."""
    import prompt_conduct as pcd
    import prompt_ready as pr
    import prompt_run as prun
    import session_tracker

    try:
        lock = prun.lock_path(view.unit_map())
    except (OSError, ValueError):
        lock = prun.DEPLOY_LOCK
    return pr.stop_refusal(sid, pid, session_tracker.restart_window(view.cfg, view.now),
                           [lock, pr.DEPLOY_RUN_LOCK], [os.path.expanduser(str(view.spec["repo"])), str(pcd.REPO)])


def desk_stop(view: View, c: dict[str, Any], agents: list[dict[str, Any]], sid: str,
              run: Callable[[list[str], dict[str, str]], tuple[int, str]]) -> tuple[bool, str]:
    """CC89: the desk's ``stop``: one ``claude stop`` for a listed background session, its conductor entry parked, its open
    asks closed (a review stays open: closed, the prompt would never ship). Prompt, branch and transcript stay. The caller
    holds the tick lock. The agents row is marked stopped, for this tick's board."""
    import prompt_asks as pa
    import prompt_conduct as pcd
    import prompt_sync as ps

    state, short = pcd.load_state(), pcd.short_id(sid)
    row, ref = desk_target(agents, state, sid)
    if row is None and ref is None:
        return False, f"stop {short}: not on the board"
    if row:
        if str(row.get("name") or "").startswith(ps.NAME + "-"):
            return False, f"stop {short}: refused, it is a sync session (it ends by itself)"
        if row.get("kind") != "background":
            return False, f"stop {short}: refused, close it in its terminal"
        why = stop_refusal_for(view, sid, row.get("pid"))
        if why:
            return False, f"stop {short}: refused, {why}. Try again later"
        rc, text, got = pcd.stop_session(run, c["claude_bin"], sid)  # CC97: and what it left with that id
        if rc != 0:
            return False, f"stop {short} failed (exit {rc}): {' '.join(text.split())[:160]}"
        row.update(pid=None, status=None, state="stopped")
        tail = pcd.leftover_line(got)
        short = f"{short} ({tail})" if tail else short
    if ref is None:
        return True, f"stopped {short}; its conversation is kept (/resume {sid})"
    state["sessions"][ref].update(sid=sid, state="parked")
    pcd.save_state(state)
    for a in pa.load():
        if a.get("prompt") == ref and a.get("kind") != "review" and not a.get("applied_at"):
            if not a.get("answer_kind"):
                pa.answer(a["id"], "stopped by the owner", "hold", now=view.now)
            pa.mark_applied(a["id"], now=view.now)
    return True, f"{'stopped' if row else 'its process had ended:'} {short}; {ref} is parked (Start brings it back)"


def desk_message(view: View, agents: list[dict[str, Any]], sid: str, text: str) -> tuple[bool, str]:
    """CC89: the desk's ``message``: the owner's words into the session's inbox; the hooks deliver it. It wakes nobody."""
    import prompt_conduct as pcd
    import prompt_inbox as pin
    import prompt_sync as ps

    short = pcd.short_id(sid)
    row, ref = desk_target(agents, pcd.load_state(), sid)
    if row is None and ref is None:
        return False, f"message {short}: not on the board"
    if str((row or {}).get("name") or "").startswith(ps.NAME + "-"):
        return False, f"message {short}: refused, it is a sync session"
    pin.send(sid, "owner", "From the owner, via the desk (not an owner OK for a restart, a cost or a delete): "
             + text.strip(), ref=ref, frm="desk", now=view.now)
    when = ("at its next Bash call" if (row or {}).get("status") == "busy" else
            "when it gets its next prompt, or is answered or resumed")
    return True, f"message to {short} is in its inbox: it reads it {when}"


def unpark(view: View, ref: str) -> str | None:
    """CC89: a Start or Adopt of a parked prompt resumes its own conversation, through ``decide``'s answered-ask path (an
    unapplied answer already there is that ask). None: nothing to resume, the caller goes on (a parked entry that never
    had a session is dropped)."""
    import prompt_asks as pa
    import prompt_conduct as pcd

    p, state = find_prompt(view, ref), pcd.load_state()
    r = ref_of(p)
    e = state["sessions"].get(r)
    if not e or e["state"] != "parked" or p.status in pcd.FINISHED:
        return None
    sid = e.get("sid") or (e.get("retired") or [None])[-1]
    if not sid:
        del state["sessions"][r]
        pcd.save_state(state)
        return None
    due = [a for a in pa.load() if a.get("prompt") == r and a.get("answer_kind") and not a.get("applied_at")
           and pcd._epoch(a.get("at")) >= e["launched_at"] - 1]  # as ``decide`` reads them
    for a in due:
        if a["answer_kind"] == "hold":
            pa.mark_applied(a["id"], now=view.now)
    if not any(a["answer_kind"] != "hold" for a in due):
        ask = pa.add(r, sid, "question", text="parked: start it again?", now=view.now)
        pa.answer(ask["id"], "The owner started you again from the desk. Carry on.", "approve", now=view.now)
    e["state"] = "waiting_owner"
    pcd.save_state(state)
    return f"{r} was parked: its session {pcd.short_id(sid)} resumes"


def _ref_or(view: View, ref: str) -> str:
    """The prompt's module/ID, else the ref as given."""
    try:
        return ref_of(find_prompt(view, ref))
    except LookupError:
        return ref.strip()


def adopt_unqueue(ref: str) -> bool:
    """CC70: a Cancel takes an adopt back before a tick applies it; whether it was there."""
    import prompt_conduct as pcd

    st = pcd.load_state()
    if ref not in (st.get("adopt") or []):
        return False
    st["adopt"] = [x for x in st["adopt"] if x != ref]
    pcd.save_state(st)
    return True


def desk_fns(view: View, c: dict[str, Any], inp: dict[str, Any]) -> dict[str, Callable[..., Any]]:
    """CC140: the callbacks a tick gives the page sync and ``prompt_desk.take_in``, shared with ``conduct
    --presses-only``. ``c`` and ``inp`` are the tick's own dicts: a press changes them for the rest of the run."""
    import prompt_asks as pa
    import prompt_conduct as pcd
    import prompt_sync as ps

    def pause_off() -> None:
        set_conduct_enabled(False)
        c["enabled"] = False

    def queue_op(op: str, ref: str) -> str:  # CC64/CC66: a page press changes the queue, for this tick too
        if op == "start":
            line = unpark(view, ref) or queue_add(view, ref)
        elif op == "adopt":  # CC70: inside this tick's lock; decide applies it below
            line = unpark(view, ref) or adopt_queue(view, ref, c)
        elif op == "cancel" and adopt_unqueue(_ref_or(view, ref)):
            line = f"adopt of {ps.redact(ref)[:80]} cancelled before it started"
        elif op in ("cancel", "remove"):
            try:
                line = queue_remove(view, ref, False)
            except ValueError:
                line = f"{ps.redact(ref)[:80]} was never queued: nothing to {op} · " \
                       f"{queue_line(view, pcd.config(pc.prompts_cfg(load_config())).get('only'))}"
        elif op == "close":
            line = queue_close()
        elif op == "open":
            line = queue_open()
        else:
            raise ValueError(f"unknown op {op!r}")
        now_cfg = pcd.config(pc.prompts_cfg(load_config()))
        c["only"], c["owner_starts"] = now_cfg.get("only") or [], now_cfg.get("owner_starts") or []
        return line

    def answer(i: str, t: str, k: str) -> Any:
        return pa.answer(i, t, k, now=view.now)

    def owner_answer(i: str, t: str, k: str) -> Any:  # CC123: a Retry on a finished prompt closes its card
        return pcd.owner_answer(i, t, k, lambda r: inp["status"].get(r), view.now)

    def needs_answer(ref: str, words: str) -> str:  # CC71: a decision answered on the page
        return write_needs_answer(view, ref, words)

    def auto_approve(on_: bool) -> None:  # CC77: the desk's press, for this tick too
        set_auto_approve_plans(on_)
        c["auto_approve_plans"] = on_

    def setting(key: str, on_: bool) -> tuple[bool, str]:  # CC142: the Settings tab's press, for this tick too
        if key == "enabled":  # Pause all's path and its way back
            (resume_on if on_ else pause_off)()
            return True, f"conduct: {'ON' if on_ else 'OFF'}"
        try:
            set_conduct_setting(key, on_)
        except ValueError as e:
            return False, f"setting: {e}"
        if key.startswith("auto_approve_holds."):
            hold = key.split(".", 1)[1]
            c["auto_approve_holds"] = {**c["auto_approve_holds"], hold: on_}
            words = f"auto-approve hold {hold.replace('_', ' ')}"
        else:
            c[key] = on_
            words = {"auto_start": "auto start", "auto_approve_plans": "auto-approve plans"}[key]
        return True, f"{words}: {'ON' if on_ else 'OFF'}"

    def resume_on() -> None:  # CC84: the way back from pause, for this tick too
        set_conduct_enabled(True)
        c["enabled"] = True

    def auto_start(on_: bool) -> None:  # CC84
        set_auto_start(on_)
        c["auto_start"] = on_

    def rescan() -> None:
        view.prompts = pc.scan(view.cfg)
        try:
            umap = view.unit_map()
        except (OSError, ValueError):
            umap = None
        inp["candidates"] = conduct_candidates(view, umap)
        inp["status"] = {ref_of(p): p.status for p in view.prompts}

    def filed(kind: str, ref: str, into: str | None) -> tuple[bool, str]:  # CC78: what `cc accept|drop|merge` call
        try:
            line = (filed_merge(view, ref, str(into)) if kind == "merge" else
                    filed_drop(view, ref) if kind == "drop" else filed_accept(view, ref))
        except ValueError as e:
            return False, f"{kind}: {e}"
        rescan()
        return True, f"{kind}: {line}"

    def decision(ref: str, words: str | dict[str, str]) -> tuple[bool, str]:  # CC75: CC71's, from the page
        try:
            line = write_needs_answer(view, ref, words if isinstance(words, dict) else f"answered: {words}")
        except (ValueError, LookupError) as e:
            return False, f"decision: {e}"
        rescan()
        return True, f"decision: {line}"

    def adopt(ref: str) -> tuple[bool, str]:  # CC75: CC70's; this tick holds the tick lock already
        try:
            line = adopt_queue(view, ref, c)
        except (ValueError, LookupError) as e:
            return False, f"adopt: {e}"
        return True, line.splitlines()[0]

    def deploy_request(text: str) -> tuple[bool, str]:  # CC75: a note only; no request row, nothing run
        import prompt_requests as pq

        return True, pq.desk_ask_line(pq.desk_ask(text, view.now))

    def run(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=c["cwd"],
                               env={**os.environ, **env})
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, type(e).__name__
        return r.returncode, (r.stdout + r.stderr)

    return {"pause_off": pause_off, "queue_op": queue_op, "answer": answer, "owner_answer": owner_answer,
            "needs_answer": needs_answer, "auto_approve": auto_approve, "setting": setting, "resume_on": resume_on,
            "auto_start": auto_start, "rescan": rescan, "filed": filed, "decision": decision, "adopt": adopt,
            "deploy_request": deploy_request, "run": run}


def desk_take_in(view: View, c: dict[str, Any], inp: dict[str, Any], directory: str, snap: dict[str, Any] | None,
                 fns: dict[str, Callable[..., Any]],
                 owner_answer: Callable[[str, str, str], Any] | None = None) -> dict[str, int]:
    """CC72's one ``prompt_desk.take_in`` call, for the tick and ``conduct --presses-only`` (CC140): the same checks and
    callbacks. ``owner_answer`` replaces ``fns["owner_answer"]`` (the fast lane wraps it to learn which asks it answered).
    Raises OSError when the inbox cannot be read."""
    import desk_bridge as bridge
    import prompt_asks as pa
    import prompt_desk as pdesk

    def known_ref(ref: str) -> bool:
        try:
            find_prompt(view, ref)
        except LookupError:
            return False
        return True

    server_asks = {str(a["id"]) for a in pa.load()}  # CC115: an id the server has stays the server's
    return pdesk.take_in(directory, view.now, {str(a["id"]) for a in pa.load() if not a.get("answer_kind")},
                         owner_answer or fns["owner_answer"], fns["pause_off"], fns["queue_op"], known_ref,
                         auto_approve=fns["auto_approve"], resume_on=fns["resume_on"], auto_start=fns["auto_start"],
                         stop=lambda sid: desk_stop(view, c, inp["agents"], sid, fns["run"]),
                         message=lambda sid, t: desk_message(view, inp["agents"], sid, t),
                         filed=fns["filed"], decision=fns["decision"], adopt=fns["adopt"],
                         deploy_request=fns["deploy_request"], setting=fns["setting"],
                         route=(lambda g: None if str(g.get("ask_id")) in server_asks
                                else bridge.owner(g, snap)) if snap else None)


PRESS_WAIT_S = 20.0  # CC140: how long the fast lane waits for a running tick's lock before it leaves the press
PRESS_ACTIONS = ("resume", "park", "close")  # CC140: what an answered ask may do in the fast lane
PRESS_ROUNDS = 5  # CC140: inbox passes in one run, while new presses keep landing


def presses_resume(view: View, inp: dict[str, Any], answered: set[str],
                   run: Callable[[list[str], dict[str, str]], tuple[int, str]]) -> tuple[list[str], list[str]]:
    """CC140: what the tick would do now for the asks this run answered, and nothing else: ``decide`` on the whole state,
    only its resume/park/close actions on those asks are run, and only their prompts' entries change. The cap, memory
    floor and Pause all hold a resume as in a tick (then nothing is kept and the tick resumes it). (errors, refs)."""
    import prompt_conduct as pcd

    state = pcd.load_state()
    out = pcd.decide(state, inp)
    keep = [a for a in out["actions"] if a["do"] in PRESS_ACTIONS and str(a.get("ask_id")) in answered]
    if not keep:
        return [], []
    after = out["state"].get("sessions") or {}
    sessions = state.setdefault("sessions", {})
    for ref in {a["ref"] for a in keep}:
        if ref in after:
            sessions[ref] = after[ref]
        else:
            sessions.pop(ref, None)
    errors = pcd.apply({"actions": keep, "state": state}, run, view.now, lambda _ref, _sid: 0,
                       lambda sid, pid: stop_refusal_for(view, sid, pid))
    pcd.save_state(state)
    return errors, [f"{a['do']} {a['ref']}" for a in keep]


def presses_board(directory: str, snap: dict[str, Any] | None) -> bool:
    """CC140: ``board.json``'s ``results`` from ``results.json`` (the page reads only the board); every other key stays
    the tick's, ``written_at`` too. No board yet: nothing is written (the tick makes it). True when written."""
    import desk_bridge as bridge
    import prompt_desk as pdesk

    try:
        doc = json.loads((Path(directory) / "board.json").read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict):
        return False
    doc["results"] = bridge.results(pdesk.load_results(directory), snap)[-pdesk.RESULTS_CAP:]
    pdesk.write_board(directory, doc)
    return True


def conduct_presses(view: View, args: argparse.Namespace) -> int:
    """CC140: ``conduct --presses-only``, the desk's fast lane (``cc-desk-presses.path`` runs it when the inbox changes).
    Applies the inbox with the tick's own callbacks (``desk_take_in``), resumes or parks the sessions whose asks it
    answered (``presses_resume``) and refreshes ``board.json``'s results; it launches, frees, claims and syncs nothing.
    It holds the tick lock, waiting up to ``PRESS_WAIT_S``; when a tick keeps it, it exits 0 and the tick applies the
    press. Exit 0 also when the desk is off, nothing waits or ``claude agents`` cannot be read (the tick tries again)."""
    import shutil

    import desk_bridge as bridge
    import prompt_asks as pa
    import prompt_conduct as pcd
    import prompt_desk as pdesk

    t0 = time.monotonic()
    name = "conduct --presses-only"
    dcfg = pdesk.config((view.spec or {}).get("conduct"))
    inbox = Path(dcfg["dir"]) / "inbox"
    if not dcfg["enabled"]:
        print(f"{name}: the desk is off (prompts.conduct.desk): nothing done")
        return 0
    if not (inbox.is_dir() and any(inbox.glob("*.json"))):
        print(f"{name}: no press waiting")
        return 0
    c = pcd.config(view.spec)
    c["claude_bin"] = c.get("claude_bin") or os.environ.get("CC_CLAUDE_BIN") or shutil.which("claude") or "claude"
    with pcd.tick_lock(PRESS_WAIT_S) as mine:
        if not mine:
            print(f"{name}: a tick held the lock for {PRESS_WAIT_S:g} s: the press is left for the tick")
            return 0
        waited = time.monotonic() - t0
        if waited >= 1:  # a tick ran meanwhile: what it changed, and the real time for applied_at
            view = View(view.cfg, view.now + waited)
        if not any(inbox.glob("*.json")):
            print(f"{name}: the tick applied them first")
            return 0
        inp, why = conduct_inputs(view, c, candidates=False)
        if inp is None:
            print(f"{name}: {why}: the press is left for the tick", file=sys.stderr)
            return 0
        snap = bridge.load()
        fns = desk_fns(view, c, inp)
        answered: set[str] = set()

        def owner_answer(i: str, t: str, k: str) -> Any:
            got = fns["owner_answer"](i, t, k)
            answered.add(str(i))
            return got

        counts = {"taken": 0, "bad": 0, "failed": 0, "left": 0}
        start = view.now
        for _ in range(PRESS_ROUNDS):  # a press that lands during a run gets no new trigger: take it in now
            seen = {p.name for p in inbox.glob("*.json")}
            view.now = start + (time.monotonic() - t0 - waited)
            try:
                got = desk_take_in(view, c, inp, dcfg["dir"], snap, fns, owner_answer)
            except OSError as e:
                print(f"{name}: inbox not read: {type(e).__name__}", file=sys.stderr)
                return 1
            counts = {k: (got[k] if k == "left" else counts[k] + got[k]) for k in counts}
            if not {p.name for p in inbox.glob("*.json")} - seen:
                break
        errors: list[str] = []
        done: list[str] = []
        if answered:
            inp["asks"], inp["cfg"] = pa.load(), c
            errors, done = presses_resume(view, inp, answered, fns["run"])
        if counts["taken"] or counts["bad"] or counts["failed"]:
            try:
                presses_board(dcfg["dir"], snap)
            except OSError as e:
                errors.append(f"board.json results not written: {type(e).__name__}")
    print(f"{name}: taken {counts['taken']}, bad {counts['bad']}, failed {counts['failed']}, left {counts['left']}"
          + (f"; {', '.join(done)}" if done else "") + f" ({time.monotonic() - t0:.1f} s)")
    for e in errors:
        print(f"{name}: {e}", file=sys.stderr)
    return 1 if errors else 0


def cmd_conduct(view: View, args: argparse.Namespace) -> int:
    """CC60: one conductor tick (``prompt_conduct``), ``--dry-run`` (every action printed, none run; the switch is
    ignored and named), or ``on|off`` (the kill switch). Cron runs it every 2 min under flock once CC61 installs it."""
    import shutil

    import prompt_conduct as pcd

    if args.presses_only:  # CC140: the desk's fast lane, alone
        if args.switch or args.queue or args.dry_run or args.mem_floor is not None:
            print("conduct --presses-only takes no switch, --queue, --dry-run or --mem-floor", file=sys.stderr)
            return 2
        return conduct_presses(view, args)
    if args.switch in ("on", "off"):
        path = set_conduct_enabled(args.switch == "on")
        print(f"conduct {args.switch.upper()}: prompts.conduct.enabled = {args.switch == 'on'} in {path}")
        return 0
    if args.switch == "auto-approve" and args.ref == "hold":  # CC142: one named hold
        import prompt_conduct as pcd

        more = list(getattr(args, "more", None) or [])
        reason = more[0].replace("-", "_") if more else ""
        if len(more) != 2 or reason not in pcd.HOLDS or more[1] not in ("on", "off"):
            print("conduct auto-approve hold needs migration, restart-deploy or paid, then on or off", file=sys.stderr)
            return 1
        path = set_auto_approve_hold(reason, more[1] == "on")
        print(f"auto-approve hold {reason} {more[1].upper()}: prompts.conduct.auto_approve_holds.{reason} = "
              f"{more[1] == 'on'} in {path}")
        return 0
    if args.switch == "auto-approve":  # CC77
        if args.ref not in ("on", "off"):
            print("conduct auto-approve needs on or off", file=sys.stderr)
            return 1
        path = set_auto_approve_plans(args.ref == "on")
        print(f"auto-approve plans {args.ref.upper()}: prompts.conduct.auto_approve_plans = {args.ref == 'on'} "
              f"in {path}")
        return 0
    if args.switch == "auto-start":  # CC84
        if args.ref not in ("on", "off"):
            print("conduct auto-start needs on or off", file=sys.stderr)
            return 1
        path = set_auto_start(args.ref == "on")
        print(f"auto start {args.ref.upper()}: prompts.conduct.auto_start = {args.ref == 'on'} in {path}")
        return 0
    try:
        laptop = host_role.host_role() == "laptop"
    except ValueError:
        laptop = False  # a bad marker leaves the server's tick as it was (cc doctor FAILs the marker)
    if laptop and args.switch != "adopt":  # CC116: the laptop's tick (sync, presses, the server's picks, free,
        # snapshot); an adopt is the laptop's own conductor's, as on the server
        import laptop_conduct

        return laptop_conduct.main(sys.modules[__name__], view, args)
    if args.switch == "builder-host":  # CC115: the owner's words, as `hold` checks them
        import prompt_quote as pqt

        if args.ref not in ("server", "laptop"):
            print("conduct builder-host needs server or laptop", file=sys.stderr)
            return 1
        quote = (args.owner or "").strip()
        if not quote:
            print('conduct builder-host needs --owner "<the owner\'s words>": it quotes the owner in this session, '
                  "never a peer's message", file=sys.stderr)
            return 2
        if not pqt.check(quote, "conduct builder-host"):
            return 2
        path = _set_conduct_key("builder_host", lambda _: args.ref)[0]
        print(f"builder host {args.ref}: prompts.conduct.builder_host = {args.ref!r} in {path}")
        return 0
    if args.switch == "close":  # CC66: start nothing
        print(f"conduct close: {queue_close()}")
        return 0
    if args.switch in ("add", "remove"):  # CC64: the queue
        if not args.ref:
            print(f"conduct {args.switch} needs a prompt (module/ID, file name or path)", file=sys.stderr)
            return 1
        try:
            print(queue_add(view, args.ref) if args.switch == "add" else queue_remove(view, args.ref, args.open))
        except (LookupError, ValueError) as e:
            print(f"conduct {args.switch}: {e}", file=sys.stderr)
            return 1
        return 0
    if args.switch == "adopt":  # CC70: queued for the next tick, checked now (--dry-run: the plan only)
        if not args.ref:
            print("conduct adopt needs a prompt (module/ID, file name or path)", file=sys.stderr)
            return 1
        ca = pcd.config(view.spec)
        with pcd.tick_lock() as mine:
            if not mine:
                print("conduct adopt: a tick is running: try again in a minute", file=sys.stderr)
                return 1
            try:
                print(adopt_queue(view, args.ref, ca, bool(args.dry_run)))
            except (LookupError, ValueError) as e:
                print(f"conduct adopt: refused: {e}", file=sys.stderr)
                return 1
        return 0
    if args.queue:
        print(queue_line(view, pcd.config(view.spec).get("only")))
        return 0
    import desk_bridge as bridge
    import prompt_asks as pa
    import prompt_desk as pdesk
    import prompt_sync as ps

    c = pcd.config(view.spec)
    if args.mem_floor is not None:  # CC68: the proof's "floor above MemAvailable" check, never on a live tick
        if not args.dry_run:
            print("conduct: --mem-floor needs --dry-run (the live floor is prompts.conduct.mem_floor_gb)",
                  file=sys.stderr)
            return 1
        c["mem_floor_gb"] = args.mem_floor
    c["claude_bin"] = c.get("claude_bin") or os.environ.get("CC_CLAUDE_BIN") or shutil.which("claude") or "claude"
    scfg = ps.config((view.spec or {}).get("conduct"))
    syncing = bool(scfg.get("enabled") and scfg.get("page_url"))
    sync: dict[str, Any] = {"enabled": syncing, "what": "off", "why": "sync is off (prompts.conduct.sync)", "msgs": []}
    with pcd.tick_lock() as mine:
        if not mine:
            print("conduct: another tick is running: nothing done")
            return 0
        inp, why = conduct_inputs(view, c)
        if inp is None:
            print(f"conduct: {why}: nothing done", file=sys.stderr)
            return 1
        sst = ps.load_state(scfg) if syncing else {}
        snap = bridge.load()  # CC115: the laptop's newest snapshot, once per tick

        fns = desk_fns(view, c, inp)
        if syncing and not args.dry_run:  # CC61 step 1: the page's answers first, so they resume in this tick
            applied = sst.get("needs_applied_at")
            sync["msgs"] = ps.ingest(scfg, sst, view.now, fns["owner_answer"],
                                     {str(a["id"]) for a in inp["asks"] if not a.get("answer_kind")}, fns["pause_off"],
                                     fns["queue_op"], fns["needs_answer"])
            if sync["msgs"]:
                inp["asks"] = pa.load()
            if sst.get("needs_applied_at") != applied:  # CC71: this tick decides on, and shows, the answered prompt
                fns["rescan"]()
            inp["cfg"] = c
        dcfg = pdesk.config((view.spec or {}).get("conduct"))
        desk: dict[str, Any] = {"enabled": dcfg["enabled"], "dir": dcfg["dir"], "dry_run": bool(args.dry_run)}
        if dcfg["enabled"] and not args.dry_run:  # CC72: the desk's presses too, before decide (after the Artifact's:
            try:                                 # an ask the Artifact answered first is "no longer open" here)
                desk["counts"] = desk_take_in(view, c, inp, dcfg["dir"], snap, fns)
            except OSError as e:
                desk["error"] = f"inbox not read: {type(e).__name__}"
            if (desk.get("counts") or {}).get("taken"):
                inp["asks"] = pa.load()
            inp["cfg"] = c
        on = bool(c.get("enabled"))
        if args.dry_run:
            inp["cfg"] = {**c, "enabled": True}  # what a tick would do if on
        state = pcd.load_state()
        auto: dict[str, Any] = {"on": bool(c.get("auto_approve_plans")), "lines": [], "waits": {}, "approved": []}
        if auto["on"] and (on or args.dry_run):  # CC77: after every answer of this tick, before decide
            auto.update(pcd.auto_approve_pass(
                state, inp["asks"], {ref_of(p): {"cost": meta_str(p, "cost"), "needs_owner": open_needs(p),
                                                 "title": p.title or p.name} for p in view.prompts},
                int(scfg["text_cap"]), bool(args.dry_run), fns["answer"], _iso(view.now), holds=c["auto_approve_holds"]))
            if auto["approved"]:
                inp["asks"] = pa.load()
        inp["adopt"] = adopt_inputs(view, list(state.get("adopt") or []), c)  # CC70: after this tick's presses
        out = pcd.decide(state, inp)
        out["auto"] = auto
        errors: list[str] = []
        if not args.dry_run and on:
            def claim(ref: str, sid: str) -> int:
                return cmd_claim(View(view.cfg, view.now), parse_args(["claim", ref, "--session", sid]))

            errors = pcd.apply(out, fns["run"], view.now, claim, lambda sid, pid: stop_refusal_for(view, sid, pid))
            pcd.save_state(out["state"])
            try:  # CC91: a stalled card says why; after save_state, so a failure never loses a launch
                pcd.name_causes(pa.load())
            except Exception as e:  # noqa: BLE001 - one part never stops the tick
                errors.append(f"stalled causes not written: {type(e).__name__}")
            try:  # CC123: the leftover cards on finished prompts that no entry closed (after apply: those are answered)
                out.setdefault("closed", []).extend(pcd.close_stale(pa.load(), inp["status"], False, view.now))
            except Exception as e:  # noqa: BLE001 - one part never stops the tick
                errors.append(f"finished cards not closed: {type(e).__name__}")
            try:  # CC124: the listed sessions on finished prompts (not the ones this tick's actions stopped already)
                acted = {a.get("sid") for a in out["actions"] if a.get("sid")}
                rows = [a for a in inp["agents"] if a.get("sessionId") not in acted]
                out["stopped"] = pcd.stop_finished(
                    pcd.finished_jobs(rows, job_prompts(view), pa.load(), inp["own_sid"]), fns["run"], c["claude_bin"],
                    False, lambda sid, pid: stop_refusal_for(view, sid, pid),
                    {a["sessionId"]: a.get("pid") for a in rows if a.get("sessionId")})
            except Exception as e:  # noqa: BLE001 - one part never stops the tick
                errors.append(f"finished sessions not stopped: {type(e).__name__}")
        live, bg = hand_live(view), background_work(view)  # CC69: one ps each, shared by the cards and Working now
        hand = hand_board(view, scfg, out["state"], live, bg)  # CC63: built whether the sync is on or not
        writing = dcfg["enabled"] and not args.dry_run
        beside: dict[str, Any] = {}
        built = sync_board(view, c, scfg, sst, inp, out, on, hand, live, bg, beside) if syncing or writing else None
        if syncing:
            errors += conduct_sync(view, c, scfg, sst, inp, out, on, bool(args.dry_run), sync, hand, live, bg, built)
        if writing and built:  # CC72: last, every tick that got its inputs, sync on or off
            extras, desk["part_errors"] = desk_extras(view)
            sessions = None
            try:  # CC87: beside the board, never in it (the Artifact's hash)
                sessions = sessions_block(view, inp["agents"], out["state"], live, bg)
            except Exception as e:  # noqa: BLE001 - one part never stops the board
                desk["part_errors"].append(f"sessions unreadable ({type(e).__name__})")
            if snap:  # CC115: the laptop's rows, tagged host laptop; none of them without a snapshot
                try:
                    sessions = laptop_merge(built[0], sessions, snap, view.now)
                except Exception as e:  # noqa: BLE001 - one part never stops the board
                    desk["part_errors"].append(f"laptop snapshot unreadable ({type(e).__name__})")
            blocks: dict[str, Any] = {"needs_all": None, "done_recent": None}
            for k, f in (("needs_all", lambda: needs_all_block(beside["whole"], beside["extra"], view, beside["ready_refs"])),
                         ("done_recent", lambda: done_recent(view))):  # CC99: beside the board too
                try:
                    blocks[k] = f()
                except Exception as e:  # noqa: BLE001 - one part never stops the board
                    desk["part_errors"].append(f"{k} unreadable ({type(e).__name__})")
            try:
                pdesk.write_board(dcfg["dir"], pdesk.doc(
                    view.now, built[0], extras, bridge.results(pdesk.load_results(dcfg["dir"]), snap),
                    pdesk.conductor(built[0], bool(c["auto_start"]), out["stops"],
                                    pdesk.settings_block(c, pcd.holds_24h(out["state"], view.now))),
                    sessions, **blocks))
                desk["written_at"] = view.now
            except OSError as e:
                errors.append(f"desk: board.json not written: {type(e).__name__}")
    if args.json:
        print(json.dumps({"now": _iso(view.now), "enabled": on, "dry_run": bool(args.dry_run),
                          **{k: out[k] for k in ("rows", "next", "stops", "actions")}, "adopt": out.get("adopt", []),
                          "errors": errors,
                          "sync": {k: v for k, v in sync.items() if k != "board"}, "hand": hand, "desk": desk,
                          "auto_approve": out["auto"]},
                         indent=1, default=str))
        return 1 if errors else 0
    print(conduct_report(view, c, inp, out, on, bool(args.dry_run)))
    print("\n" + sync_line(sync))
    print(desk_line(desk))
    print("\n" + hand_lines(view.now, hand))
    for e in errors:
        print(f"conduct: {e}", file=sys.stderr)
    return 1 if errors else 0


def laptop_merge(board: dict[str, Any], sessions: dict[str, Any] | None, snap: dict[str, Any],
                 now: float) -> dict[str, Any] | None:
    """CC115: the laptop snapshot's asks, Working now rows and sessions into this tick's board (``host: "laptop"``) and
    ``board["laptop_host"]`` = {received_at, offline_since}; the sessions block with its rows added."""
    import desk_bridge as bridge
    import prompt_asks as pa

    board["cards"] = board["cards"] + bridge.cards(snap, {str(a.get("id")) for a in pa.load()})
    lap = bridge.working_rows(snap)
    total = board["working_total"] + len(lap)
    board.update(working_board(board["working"] + lap), working_total=total)
    board["laptop_host"] = {"received_at": snap.get("received_at"), "offline_since": bridge.offline_since(snap, now)}
    if sessions is None:
        return None
    rows = sessions["rows"] + bridge.session_rows(snap)
    return {**sessions, "rows": rows,
            "counts": {**{g: sum(r["group"] == g for r in rows) for g in SESSION_GROUPS}, "total": len(rows)}}


def pick_branch(ref: str) -> str:
    """CC115: the branch a pick holds a prompt on, ``laptop/<module>-<id>`` (CC108's ``LAPTOP_BRANCH``)."""
    return "laptop/" + re.sub(r"[^a-z0-9._-]+", "-", ref.lower()).strip("-")


def cmd_conduct_pick(view: View, args: argparse.Namespace) -> int:
    """CC115 ``conduct-pick --slots N``: with ``prompts.conduct.builder_host`` = laptop, hold up to N of the conductor's
    candidates for the laptop, in its pick order. Each is skipped for what ``decide`` skips it for (but the server's
    cap and memory guard: N and the memory are the laptop's) and held with CC108's laptop hold under the prompt's lock, so two picks never share a ref.
    Prints ``{"picks": [{ref, path, title}]}``. It never lists ``claude agents``. CC116 ``--dry-run``: what it would
    pick, nothing held (the laptop's ``conduct --dry-run``)."""
    import prompt_conduct as pcd

    c = pcd.config(view.spec)
    if c.get("builder_host") != "laptop":
        print(f"conduct-pick: refused, the builder host is {c.get('builder_host')}: "
              "`conduct builder-host laptop --owner \"<the owner's words>\"` makes it the laptop", file=sys.stderr)
        return host_role.REFUSED_RC
    if not 1 <= args.slots <= 8:
        print("conduct-pick: --slots is 1 to 8", file=sys.stderr)
        return 2
    try:
        umap = view.unit_map()
    except (OSError, ValueError):
        umap = None
    # the server's memory guard is not the laptop's (each box has its own slots); the week's pace is the account's
    stop = "conduct is off" if not c.get("enabled") else pcd.start_stop(c, None, tick_gauges(view)[1])
    sessions = pcd.load_state().get("sessions") or {}
    holders = {ref_of(p): str(p.meta.get("session_id") or "") for p in view.prompts if p.meta.get("session_id")}
    by_ref = {ref_of(p): p for p in view.prompts}
    picks: list[dict[str, Any]] = []
    for cand in conduct_candidates(view, umap):
        p = by_ref.get(cand["ref"])
        if len(picks) >= args.slots:
            break
        if p is None or pcd.candidate_skip(cand, c, sessions, holders, set(view.live), stop)[0]:
            continue
        if not args.dry_run and pc.set_laptop_hold(view.spec, p.rel, pick_branch(cand["ref"])) is None:
            continue  # another pick held it first
        picks.append({"ref": cand["ref"], "path": cand["path"], "title": p.title or p.name})
    if picks and not args.dry_run:
        with signals_held(), contextlib.redirect_stdout(sys.stderr):  # stdout is the JSON
            commit_change(view, sorted({by_ref[x["ref"]].module for x in picks}), [by_ref[x["ref"]].rel for x in picks],
                          "docs(prompts): held for the laptop builder: " + ", ".join(x["ref"] for x in picks), False)
    print(json.dumps({"picks": picks}))
    return 0


ADOPT_ENV_DROP = ("CLAUDECODE", "CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT")


def cmd_adopt(view: View, args: argparse.Namespace) -> int:
    """CC65: hand a hand session whose terminal is gone to the conductor (``prompt_conduct.adopt_plan``): it goes on as
    ``claude --bg --resume <sid>`` with the conductor's env, and its asks reach the Approval Desk. A running process
    is stopped first only when its SSH peer is gone or dead, or with ``--force "<the owner's words>"`` (checked like
    ``--owner-ok``): exactly the pid of its session file, re-checked (sessionId and procStart), SIGTERM and a wait;
    never SIGKILL. ``--dry-run`` prints the plan and changes nothing."""
    import glob
    import shutil

    import prompt_conduct as pcd
    import prompt_quote as pqt
    import prompt_ready as pr

    want = args.sid.strip()
    known = {str(s.get("session_id")) for s in view.sessions if s.get("session_id")}
    files = view._once("claude", lambda: pc.claude_sessions(with_dead=True))
    known |= {str(d["sessionId"]) for d in files}
    hits = sorted(x for x in known if x.startswith(want)) if len(want) >= 4 else []
    if len(hits) != 1:
        print(f"adopt: {want!r} matches " + (", ".join(h[:8] for h in hits[:8]) if hits else "no session")
              + ("" if hits else " (give 4+ characters of a session id)"), file=sys.stderr)
        return 2
    sid = hits[0]
    if sid in pr.own_session_ids():
        print("adopt: that is this session: adopt another one", file=sys.stderr)
        return 2
    forced = False
    if args.force is not None:
        if not pqt.check(args.force, "adopt --force"):
            return 2
        forced = True
    c = pcd.config(view.spec)
    c["claude_bin"] = c.get("claude_bin") or os.environ.get("CC_CLAUDE_BIN") or shutil.which("claude") or "claude"
    rec = next((s for s in view.sessions if str(s.get("session_id")) == sid), {})
    mine = [d for d in files if str(d["sessionId"]) == sid]
    running = [d for d in mine if d.get("_alive")]
    held = session_prompts(view, sid)
    p = held[0] if len(held) == 1 else None
    if len(held) > 1:
        print("adopt: it holds " + ", ".join(ref_of(q) for q in held) + ": set all but one back first",
              file=sys.stderr)
        return 2
    plans = Path(os.path.expanduser(c["plans_dir"]))
    repo = Path(os.path.expanduser(str(view.spec["repo"])))
    session = {"sid": sid, "ref": ref_of(p) if p else None, "path": str(repo / p.rel) if p else None,
               "status": p.status if p else None,
               "has_plan": bool(glob.glob(str(plans / f"*{glob.escape(sid)}*.md"))),
               "cwd": (mine[0].get("cwd") if mine else None) or rec.get("cwd"),
               "kind": mine[0].get("kind") if mine else None}
    proc = {"pid": int(running[0]["pid"]), "count": len(running)} if running else None
    peer = pcd.peer_state(pcd.ss_text(), pcd.ssh_tmux(pcd.proc_tree(), proc["pid"])[0]) if proc else {"state": "gone"}
    for _ in range(60):  # a tick holds the lock for seconds: wait for it, never decide beside it
        with pcd.tick_lock() as locked:
            if not locked:
                time.sleep(1)
                continue
            st = pcd.load_state()
            plan = pcd.adopt_plan(session, proc, peer, st, forced, c, view.now)
            if "refuse" in plan:
                print(f"adopt: {plan['refuse']}", file=sys.stderr)
                return 1
            head = "dry run: " if args.dry_run else ""
            print(f"{head}adopt {sid[:8]} as {plan['ref']} ({plan['entry']['stage']}); peer {peer['state']}")
            for a in plan["actions"]:
                print(f"  stop: SIGTERM pid {a['pid']}, then wait up to 30 s (never SIGKILL)" if a["do"] == "stop"
                      else "  resume: " + " ".join(f"{k}={v}" for k, v in a["env"].items()) + " " + shlex.join(a["argv"]))
            if args.dry_run:
                print("dry run: nothing stopped, resumed or written")
                return 0
            for a in plan["actions"]:
                if a["do"] == "stop" and not _adopt_stop(a["pid"], sid, signal.SIGTERM):
                    print(f"adopt: pid {a['pid']} is still running 30 s after SIGTERM: nothing resumed. It needs "
                          f"the owner (SIGKILL is theirs to send)", file=sys.stderr)
                    return 1
                if a["do"] == "resume":
                    env = {k: v for k, v in os.environ.items() if k not in ADOPT_ENV_DROP}
                    try:
                        r = subprocess.run(a["argv"], capture_output=True, text=True, timeout=120, cwd=c["cwd"],
                                           env={**env, **a["env"]})
                        rc, text = r.returncode, r.stdout + r.stderr
                    except (OSError, subprocess.TimeoutExpired) as e:
                        rc, text = 1, type(e).__name__
                    if rc != 0:
                        print(f"adopt: resume failed (exit {rc}): {text.strip()[:300]}: nothing written",
                              file=sys.stderr)
                        return 1
            entry = plan["entry"]
            if _agent_kept_id(c, sid, entry["name"]):  # the copy kept its id: track that id, not as retired
                entry.update(sid=sid, retired=[])
            st = pcd.load_state()
            st.setdefault("sessions", {})[plan["ref"]] = entry
            pcd.save_state(st)
            print(f"adopted: {sid[:8]} runs in the background as {entry['name']}; its asks reach the Approval Desk")
            if not c.get("enabled"):
                print("conduct is OFF: the conductor answers nothing for it until `conduct on`")
            return 0
    print("adopt: a conductor tick held the lock for 60 s: nothing done, try again", file=sys.stderr)
    return 1


def _git_bounded(repo: str | Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    """``git -C repo …`` that never asks for a password and never hangs (a refused or slow call returns rc != 0)."""
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(args, 124, "", f"{type(e).__name__}: {e}")


def cmd_adopt_branch(view: View, args: argparse.Namespace) -> int:
    """CC108: bring a laptop-held prompt's pushed ``laptop/<name>`` branch into a server worktree
    (``<worktree_root>/<module>-<id>-laptop``, a local branch tracking ``origin/<branch>``, the ``venv`` symlink when
    the repo has one) and run the prompt under the caller's live session: the hold is gone, ``branch`` stays. Not the
    CC65 ``adopt`` (a hand session). Non-interactive, so a ``--bg`` session can run it (CC117)."""
    try:
        p = find_prompt(view, args.ref)
    except LookupError as e:
        print(e, file=sys.stderr)
        return 2
    ref, branch = ref_of(p), pc.laptop_hold(p.meta)
    if not branch:
        print(f"adopt-branch: {ref} has no laptop hold (`claim {ref} --laptop laptop/<name>` sets one)",
              file=sys.stderr)
        return 2
    if not LAPTOP_BRANCH.fullmatch(branch):  # a hand-written branch: key never went through claim --laptop
        print(f"adopt-branch: {branch!r} is not a laptop branch (laptop/<name>): fix the prompt's branch or "
              f"`claim {ref} --release`", file=sys.stderr)
        return 2
    sid = claim_session(None, view.live)
    if sid is None:
        print("adopt-branch: run it from a live server session (the prompt runs under it)", file=sys.stderr)
        return 2
    repos = [str(view.spec["repo"])] + [str(r["path"]) for r in view.spec.get("repos") or [] if r.get("path")]
    repo = os.path.expanduser(args.repo or repos[0])
    if os.path.realpath(repo) not in {os.path.realpath(os.path.expanduser(r)) for r in repos}:
        print(f"adopt-branch: {repo} is not a configured repo (prompts.repo or prompts.repos): " + ", ".join(repos),
              file=sys.stderr)
        return 2
    root = Path(os.path.expanduser(str(view.spec.get("worktree_root") or "/var/lib/neurogen-worktrees")))
    wt = root / f"{p.module}-{str(p.id or p.name).lower()}-laptop"
    if os.path.lexists(wt):
        print(f"adopt-branch: {wt} exists: nothing done (finish or park that worktree first)", file=sys.stderr)
        return 2
    got = _git_bounded(repo, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
    if got.returncode != 0:
        print(f"adopt-branch: {branch} is not on origin of {repo} (push it from the laptop first): "
              f"{(got.stderr or got.stdout).strip()[:200]}", file=sys.stderr)
        return 2
    if _git_bounded(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}").returncode == 0:
        print(f"adopt-branch: a local branch {branch} exists in {repo}: nothing done (delete or rename it first)",
              file=sys.stderr)
        return 2
    root.mkdir(parents=True, exist_ok=True)
    got = _git_bounded(repo, "worktree", "add", "-q", "--track", "-b", branch, str(wt), f"origin/{branch}")
    if got.returncode != 0:
        print(f"adopt-branch: git worktree add failed: {(got.stderr or got.stdout).strip()[:200]}", file=sys.stderr)
        return 2
    if os.path.isdir(os.path.join(repo, "venv")):
        os.symlink(os.path.join(repo, "venv"), wt / "venv")
    with signals_held():
        prev = pc.mark_running(view.spec, p.rel, sid, view.live - {sid}, extra={"holder": None}, laptop_ok=True)
        if prev is None:
            print(f"adopt-branch: {ref} changed (no longer pending and laptop-held): not claimed; the worktree {wt} "
                  "stays", file=sys.stderr)
            return 2
        attach_prompt(sid, p.rel, prev)
        new_rel, moved = pc.place(view.spec, p.rel, "running") if view.spec.get("status_folders") else (p.rel, [])
        sha = commit_change(view, [p.module], [p.rel, *moved],
                            f"docs(prompts): {p.module} {p.id or p.name} running ({sid[:8]}, adopted {branch})",
                            args.no_commit)
        print(f"written: {new_rel} {prev} → running ({sid[:8]}) {_sha_word(sha, args.no_commit)}", flush=True)
    main = str(view.spec.get("main_branch") or "main")
    behind = _git_bounded(wt, "rev-list", "--count", f"HEAD..{main}").stdout.strip()
    print(f"worktree: {wt} (branch {branch}, tracking origin/{branch})")
    print("next:\n"
          + (f"  1. it is {behind} commit(s) behind {main}: git -C {wt} merge {main}\n" if behind not in ("", "0") else
             f"  1. it is up to date with {main}\n")
          + f"  2. scripts/affected_tests.py --run (in {wt})\n"
          + "  3. /verify\n"
          + f"  4. land: git merge --no-ff {branch} (on {main}), then `set {ref} on-main`")
    return 0


def _adopt_stop(pid: int, sid: str, sig: int) -> bool:
    """CC65: stop exactly ``pid`` when its session file still names ``sid`` and is the same process (procStart);
    True once it is gone (30 s wait). A file that no longer matches: the process is not ours to stop, and it is not
    running as ``sid`` either, so True."""
    f = pc.sessions_dir() / f"{pid}.json"
    try:
        d = json.loads(f.read_text())
    except (OSError, ValueError):
        return not pc.pid_alive(pid)
    if str(d.get("sessionId")) != sid or not pc.record_alive(d):
        return True
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    for _ in range(60):
        if not pc.record_alive(d):
            return True
        time.sleep(0.5)
    return False


def _agent_kept_id(c: dict[str, Any], sid: str, name: str) -> bool:
    """CC65: whether ``claude agents`` lists the resumed copy under its old id (a resume may or may not mint one)."""
    try:
        r = subprocess.run([c["claude_bin"], "agents", "--json", "--all"], capture_output=True, text=True,
                           timeout=60, cwd=c["cwd"])
        rows = json.loads(r.stdout) if r.returncode == 0 else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    return any(isinstance(a, dict) and a.get("sessionId") == sid and a.get("name") == name for a in rows or [])


def hand_live(view: View) -> dict[str, dict[str, Any]]:
    """CC63: {sid: {tty, name}} for every session whose process runs. The ttys come from one ``ps`` over the live
    Claude Code session files' pids. A tracker session live by ``last_seen`` alone (no session file, ``pc.is_live``)
    runs with its tty unknown, so a running session never gets a resume line."""
    recs = {str(d["pid"]): d for d in view.claude_sessions if d.get("pid") and d.get("sessionId")}
    ttys: dict[str, str] = {}
    if recs:
        try:
            r = subprocess.run(["ps", "-o", "pid=,tty=", "-p", ",".join(recs)], capture_output=True, text=True,
                               timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            r = None
        for line in (r.stdout if r else "").splitlines():
            pid, _, tty = line.strip().partition(" ")
            if tty.strip() not in ("", "?"):
                ttys[pid] = tty.strip()
    out = {str(d["sessionId"]): {"tty": ttys.get(pid), "name": d.get("name")} for pid, d in recs.items()}
    for s in view.sessions:
        sid = str(s.get("session_id") or "")
        if sid and sid not in out and pc.is_live(s, view.now, view.alive):
            out[sid] = {"tty": None, "name": None}
    return out


def hand_board(view: View, scfg: dict[str, Any], state: dict[str, Any],
               live: dict[str, dict[str, Any]] | None = None,
               background: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """CC63: this tick's hand-session cards (``prompt_sync.hand_cards``); the conductor's own sessions (current and
    retired ids) are left out. A prompt is found by its file name, so a move to Completed/ still names it. Holders:
    the sessions an open prompt names (a hung-up one among them is lost work to resume)."""
    import prompt_sync as ps

    refs, holders = prompt_holders(view)
    running = {str(p.meta.get("session_id")) for p in view.prompts  # CC71: a holder mid-stage (else not lost)
               if p.meta.get("session_id") and str(p.meta.get("status") or p.status) in MID_STAGE}
    return ps.hand_cards(view.sessions, live if live is not None else hand_live(view), conductor_sids(state),
                         ps.last_text, view.now, scfg, refs, holders, background, unfinished=running)


def conductor_sids(state: dict[str, Any]) -> set[str]:
    """The conductor's sessions, current and retired ids."""
    return {str(x) for e in (state.get("sessions") or {}).values() for x in [e.get("sid"), *(e.get("retired") or [])]
            if x}


def prompt_holders(view: View) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    """``(refs, holders)``: {prompt file name: (ref, title)} and {holder sid: (ref, title)}, titles redacted; shared by
    the hand cards (CC63) and Working now (CC69)."""
    import prompt_sync as ps

    refs = {Path(p.rel).name: (ref_of(p), ps.redact(p.title or p.name)) for p in view.prompts}
    holders = {str(p.meta["session_id"]): (ref_of(p), ps.redact(p.title or p.name)) for p in view.prompts
               if p.meta.get("session_id") and str(p.meta.get("status") or p.status) not in HOLDERLESS}
    return refs, holders


BG_WHAT = (("sandbox tests", re.compile(r"run_sandboxed_tests|affected_tests\.py.*--sbx|--sbx\b")),
           ("tests", re.compile(r"run_tests\.py|affected_tests\.py|pytest")))
TASK_OUTPUT = re.compile(r"/tasks/[^/]+\.output$")
WORKING_CAP = 20


def background_what(cmd: str) -> str:
    """CC69: what a background command runs, in fixed words only (a command line is never shown: it may hold a
    secret)."""
    return next((w for w, rx in BG_WHAT if rx.search(cmd)), "a shell command")


def background_work(view: View) -> dict[str, str]:
    """CC69 (owner 11-29): {sid: what} for each session whose own background work runs, so a turn end that waits on it
    is not "waits for you". A ``run_in_background`` Bash command is a child of the session's process whose stdout is
    one of the session's ``tasks/*.output`` files (a foreground command writes to a pipe); a subagent is an open agent
    in the tracker (``session_tracker.open_agents``, CC10)."""
    import session_tracker as st

    recs = {str(d["pid"]): str(d["sessionId"]) for d in view.claude_sessions if d.get("pid") and d.get("sessionId")}
    out: dict[str, str] = {}
    if recs:
        try:
            r = subprocess.run(["ps", "-ww", "-o", "pid=,ppid=,args=", "--ppid", ",".join(recs)], capture_output=True,
                               text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            r = None
        for line in (r.stdout if r else "").splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3 or parts[1] not in recs:
                continue
            try:
                fd1 = os.readlink(f"/proc/{parts[0]}/fd/1")
            except OSError:
                continue
            if TASK_OUTPUT.search(fd1):
                sid, what = recs[parts[1]], background_what(parts[2])
                out[sid] = what if out.get(sid) in (None, "a shell command") else out[sid]
    for s in view.sessions:
        sid = str(s.get("session_id") or "")
        if sid and sid not in out and s.get("state") != "ended" and st.open_agents(s):
            out[sid] = "a background agent"
    return out


def working_rows(conductor_sessions: dict[str, dict[str, Any]], tracker_sessions: list[dict[str, Any]],
                 live: dict[str, dict[str, Any]], holders: dict[str, tuple[str, str]], now: float,
                 refs: dict[str, tuple[str, str]] | None = None,
                 stages: dict[str, tuple[str, str]] | None = None,
                 background: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """CC69: Working now, every live session: the conductor's first (by ref, as before), then the hand sessions that
    hold a prompt (by ref), then the live ones that hold none (oldest first, with their redacted task). A hand session
    is a tracker session in ``live`` that has not ended, is not the conductor's (current or retired id) and is not a
    ``cc-sync-*`` one (the sync session is live while it pushes: listed, each sync would launch the next). ``stages``:
    {ref: (status, updated)}. ``state``: working, waiting_owner (a turn end), permission (a dialog), idle, or
    background (a turn end while the session's own background work runs, ``background``: {sid: what}). ``since``:
    the stage's start (the page shows the time in stage). ``state``, ``tty``, ``since`` and ``what`` move every turn:
    ``prompt_sync.board_hash`` leaves them out."""
    import prompt_sync as ps

    bg = background or {}
    conductor = {str(x) for e in conductor_sessions.values() for x in [e.get("sid"), *(e.get("retired") or [])] if x}
    out = []
    for ref, e in sorted(conductor_sessions.items()):
        sid = str(e.get("sid") or "")
        state = "background" if e.get("state") == "waiting_owner" and sid in bg else e.get("state")
        at = e.get("stage_at")
        out.append({"origin": "conductor", "ref": ref, "title": "", "stage": e.get("stage"), "state": state,
                    "tty": (live.get(sid) or {}).get("tty") or None,
                    "since": _iso(float(at)) if isinstance(at, (int, float)) else "", "sid": sid[:8],
                    "what": bg.get(sid, "") if state == "background" else ""})
    held, free = [], []
    for s in tracker_sessions:
        sid = str(s.get("session_id") or "")
        run = live.get(sid)
        if (not sid or run is None or s.get("state") == "ended" or sid in conductor
                or str(run.get("name") or "").startswith(ps.NAME + "-")):
            continue
        ref, title = holders.get(sid) or ps.session_ref(s, refs, None)  # CC71: a path-titled task names its ref too
        named = sid in holders or os.path.basename(str(s.get("prompt_file") or "")) in (refs or {})
        if ref and not named and any(r["ref"] == ref for r in out + held):  # one row per prompt
            continue
        reason = " ".join(str(s.get("waiting_reason") or "").split())
        tstate = s.get("state")
        if tstate == "waiting_on_owner" and reason and not ps.INPUT_WAIT.search(reason):
            state = "permission"
        elif tstate in ("waiting_on_owner", "idle") and sid in bg:
            state = "background"
        else:
            state = {"waiting_on_owner": "waiting_owner", "idle": "idle"}.get(str(tstate), "working")
        stage, updated = (stages or {}).get(ref, ("", "")) if ref else ("", "")
        row = {"origin": "hand", "ref": ref, "title": title, "stage": stage, "state": state,
               "tty": run.get("tty") or None, "since": updated or str(s.get("started") or ""), "sid": sid[:8],
               "what": bg.get(sid, "") if state == "background" else ""}
        if ref:
            held.append(row)
        else:
            row["task"] = ps.redact(" ".join(str(s.get("task") or "").split()))[:120]
            free.append(row)
    held.sort(key=lambda r: r["ref"])
    free.sort(key=lambda r: r["since"])
    return out + held + free


def working_board(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """CC69: Working now as the board carries it: at most ``WORKING_CAP`` rows and the uncapped count."""
    return {"working": rows[:WORKING_CAP], "working_total": len(rows)}


SESSION_GROUPS = ("working", "waits_for_you", "stalled", "idle", "parked")
SESSION_TEXT_CAP = 600
ASK_WHY = {"plan": "Its plan waits for your approval.", "review": "Its finished work waits for your review.",
           "cost": "It asks you to approve a cost.", "question": "It asked you a question."}


def listed_agents(agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """CC87: the rows ``claude agents --json`` lists, out of the tick's ``--all`` ones (measured 2026-12-02: the same 45
    ids): a live process, or a background session that is not done, stopped or failed."""
    return [a for a in agents if a.get("sessionId") and (a.get("pid") or a.get("state") in ("blocked", "working"))]


def session_group(entry: dict[str, Any] | None, agent: dict[str, Any] | None, tracker: dict[str, Any],
                  ask: dict[str, Any] | None, background: str, now: float) -> tuple[str, str]:
    """CC87: (group, why) of one session; the first rule that fits wins. The agents list's ``status`` beats the
    tracker's state, which counts only when there is none."""
    import prompt_conduct as pcd
    import prompt_sync as ps

    text = " ".join(str((ask or {}).get("text") or "").split())
    status = (agent or {}).get("status")
    reason = " ".join(str(tracker.get("waiting_reason") or "").split())
    if (entry or {}).get("state") == "parked":
        return "parked", f"Parked: {entry['why']}. Start brings it back." if entry.get("why") else \
            "Parked: Start brings it back."
    if (entry or {}).get("state") == "queued":
        return "idle", "Answered: it resumes when memory and the cap allow."
    if text.startswith("stalled:"):
        return "stalled", ps.redact(text)[:160]
    if ask:
        return "waits_for_you", ASK_WHY.get(str(ask.get("kind")), "It asked you something.")
    if status == "waiting":
        return "waits_for_you", f"It waits at a {ps.redact(str((agent or {}).get('waitingFor') or 'dialog'))[:80]}."
    alive = bool((agent or {}).get("pid"))
    if alive and not status and tracker.get("state") == "waiting_on_owner" and reason \
            and not ps.INPUT_WAIT.search(reason):
        return "waits_for_you", "It waits at a permission prompt or a question."
    if status == "busy" or (alive and not status and tracker.get("state") == "working"):
        return "working", "A turn is running."
    if background:
        return "working", f"Its own background work is running: {background}."
    if (entry or {}).get("state") == "working" and agent is None \
            and now - float((entry or {}).get("stage_at") or 0) < pcd.DEFAULTS["launch_grace_s"]:
        return "working", "It is starting."
    if alive:
        return "idle", "Its turn ended and it asked nothing."
    return "stalled", "Its process is gone and it asked nothing."


def desk_session_rows(conductor_sessions: dict[str, dict[str, Any]], tracker_sessions: list[dict[str, Any]],
                      live: dict[str, dict[str, Any]], holders: dict[str, tuple[str, str]], now: float,
                      refs: dict[str, tuple[str, str]], stages: dict[str, tuple[str, str]],
                      background: dict[str, str], *, agents: list[dict[str, Any]], asks: list[dict[str, Any]],
                      titles: dict[str, str], activity: dict[str, dict[str, str]], mem: dict[str, int],
                      build_effort: str = "medium") -> dict[str, Any]:
    """CC87: ``board.json``'s ``sessions``: ``{counts, rows}``, one row per session that ``claude agents --json`` lists
    (``listed_agents``) or the conductor holds, process or not. Takes ``working_rows``' inputs, the tick's agents and
    asks, ``activity`` ({sid: ``prompt_sync.tail_activity``}) and ``mem`` ({sid: MB}). The tracker record wins; the
    transcript fills what it lacks (a conductor session has none). Groups: ``session_group``. CC133: each row has the
    transcript's last ``model`` and ``effort``; a conductor build at another effort than ``build_effort`` has
    ``effort_off`` and the mark at the end of ``why``."""
    import prompt_conduct as pcd
    import prompt_sync as ps

    by_sid = {str(a["sessionId"]): a for a in agents if a.get("sessionId")}
    trackers = {str(s.get("session_id") or ""): s for s in tracker_sessions}
    found: dict[str, tuple[str, dict[str, Any] | None, dict[str, Any] | None]] = {}  # sid: (ref, its entry, its agent)
    unborn = []
    for ref, e in sorted(conductor_sessions.items()):
        agent = pcd._row_for(e, agents) if e.get("name") else by_sid.get(str(e.get("sid")))
        sid = str((agent or {}).get("sessionId") or e.get("sid") or "")
        if sid:
            found[sid] = (ref, e, agent)
        else:
            unborn.append((sid, (ref, e, None)))
    retired = {str(x): ref for ref, e in conductor_sessions.items() for x in e.get("retired") or []}
    for a in listed_agents(agents):
        sid = str(a["sessionId"])
        found.setdefault(sid, (retired.get(sid, ""), None, a))
    open_asks = [a for a in asks if not a.get("answer_kind")]
    watch = session_feed.feed_dir()  # CC138: ``watch`` = this session has a feed (``cc watch``)
    rows = []
    for sid, (ref, e, agent) in [*found.items(), *unborn]:
        t, act = trackers.get(sid, {}), activity.get(sid, {})
        name = str((agent or {}).get("name") or "")
        origin = "sync" if name.startswith(ps.NAME + "-") else "conductor" if e or sid in retired else "hand"
        title = titles.get(ref, "")
        if not ref:
            ref, title = holders.get(sid) or ps.session_ref(t, refs, None)
        mine = [a for a in open_asks if (sid and a.get("session_id") == sid) or (e and a.get("prompt") == ref)]
        group, why = session_group(e, agent, t, mine[-1] if mine else None, background.get(sid, ""), now)
        effort = str(act.get("effort") or "")
        mark = cc_render.effort_mark(str((e or {}).get("stage") or ""), effort, build_effort) if e else ""
        started = (agent or {}).get("startedAt")
        rows.append({
            "sid": sid[:8], "sid_full": sid, "origin": origin, "ref": ref,
            "title": title or ps.redact(" ".join(str(t.get("task") or name).split()))[:120],
            "group": group, "why": f"{why} {mark}" if mark else why,
            "stage": str((e or {}).get("stage") or stages.get(ref, ("", ""))[0]),
            "tty": (live.get(sid) or {}).get("tty") or None, "process": bool((agent or {}).get("pid")),
            "mem_mb": mem.get(sid),
            "started": _iso(started / 1000) if isinstance(started, (int, float)) else str(t.get("started") or ""),
            "last_seen": str(t.get("last_seen") or act.get("last_seen") or ""),
            "last_tool": ps.redact(t.get("last_tool") or act.get("last_tool") or "")[:120],
            "last_text": ps.redact(act.get("last_text") or "")[-SESSION_TEXT_CAP:],  # redacted first: no half secret
            "cwd": str(t.get("worktree") or act.get("cwd") or (agent or {}).get("cwd") or ""),
            "branch": str(t.get("branch") or act.get("branch") or ""),
            "last_commit": ps.redact(t.get("last_commit") or "")[:160],
            "watch": (watch / f"{sid[:8]}.json").is_file() if sid else False,
            "model": str(act.get("model") or ""), "effort": effort, "effort_off": bool(mark)})
    rows.sort(key=lambda r: (SESSION_GROUPS.index(r["group"]), r["ref"], r["sid_full"]))
    counts = {g: sum(r["group"] == g for r in rows) for g in SESSION_GROUPS}
    return {"counts": {**counts, "total": len(rows)}, "rows": rows}


def sessions_block(view: View, agents: list[dict[str, Any]], state: dict[str, Any], live: dict[str, dict[str, Any]],
                   background: dict[str, str]) -> dict[str, Any]:
    """CC87: ``desk_session_rows`` with this tick's inputs read: the asks (this tick's own too), the end of each row's
    transcript and each live process's resident memory."""
    import prompt_asks as pa
    import prompt_conduct as pcd
    import prompt_quote as pqt
    import prompt_sync as ps

    refs, holders = prompt_holders(view)
    by_ref = {ref_of(p): p for p in view.prompts}
    listed, sessions = listed_agents(agents), state.get("sessions") or {}
    names = {e.get("name") for e in sessions.values()}
    sids = {str(a["sessionId"]) for a in listed} | {str(e["sid"]) for e in sessions.values() if e.get("sid")}
    activity = {}
    for sid in sids:
        path = pqt.transcript_of(sid)
        activity[sid] = ps.tail_activity(str(path)) if path else {}
    mem = {}
    for a in listed:
        try:
            pages = int(Path(f"/proc/{int(a['pid'])}/statm").read_text().split()[1])
        except (KeyError, TypeError, OSError, ValueError, IndexError):
            continue
        mem[str(a["sessionId"])] = pages * os.sysconf("SC_PAGE_SIZE") // 1048576
    return desk_session_rows(
        sessions, view.sessions, live, holders, view.now, refs,
        {r: (str(p.status or ""), str(p.meta.get("updated") or "")) for r, p in by_ref.items()}, background,
        agents=[a for a in agents if a in listed or a.get("name") in names or a.get("sessionId") in sids],
        asks=pa.load(), titles={r: ps.redact(p.title or p.name) for r, p in by_ref.items()}, activity=activity, mem=mem,
        build_effort=str(pcd.config(view.spec).get("build_effort") or ""))  # CC133


def hand_lines(now: float, hand: list[dict[str, Any]]) -> str:
    """CC63: the hand sessions waiting on the owner as the tick prints them, each with where to answer it."""
    if not hand:
        return "Hand sessions waiting on you · none"
    lines = [f"Hand sessions waiting on you ({len(hand)}: permission waits, then lost terminals, then turn ends)"]
    for h in hand:
        try:
            mins = max(0.0, (now - datetime.fromisoformat(str(h["at"])).timestamp()) / 60)
        except ValueError:
            mins = 0.0
        age = f"{mins:.0f} min" if mins < 90 else f"{mins / 60:.1f} h"
        where = (f"running on {h['tty']}: answer it in that terminal" if h["tty"] else "running (terminal unknown)") \
            if h["running"] else f"{'terminal hung up' if h['wait'] == 'lost' else 'terminal gone'}: {h['resume']}" \
            + (f" (started in {h['cwd']})" if h.get("cwd") else "") \
            + (f", or `{h['adopt']}`" if h.get("adopt") else "")  # CC65
        lines.append(f"  {h['wait']:<10} {h['sid'][:8]} {h['ref'] or '-':<14} {age:>8}  {where} · {h['name']}")
    return "\n".join(lines)


ADOPTABLE_CAP = 8
FILED_EVIDENCE_CAP = 4000  # CC78: characters of a filed prompt's evidence on the board


def adoptable_rows(view: View, by_ref: dict[str, pc.Prompt], titles: dict[str, str], started: set[str],
                   out: dict[str, Any]) -> list[dict[str, Any]]:
    """CC70: the board's "Stuck, no session": each on-branch (or stalled running) prompt with no live holder that no
    session works on, oldest first: {ref, title, branch, since (its last update: the page shows the idle time),
    queued (why an Adopt waits, "" when none was pressed)}. ``since`` is a time, not an age: ``board_hash`` keeps it."""
    import prompt_conduct as pcd
    import prompt_sync as ps

    queued = list(out["state"].get("adopt") or [])
    waits = {r["ref"]: r["why"] for r in out.get("adopt") or [] if r["verdict"] == "wait"}
    stuck = [(r, p) for r, p in by_ref.items() if p.status in pcd.ADOPTABLE and r not in started
             and not pc.live_holder(p.meta, set(view.live), None)]
    if not stuck:
        return []
    wts = [*git_worktrees(Path(os.path.expanduser(str(view.spec["repo"])))), *git_worktrees(pcd.REPO)]
    rows = []
    for r, p in stuck:
        wt = pcd._worktree_for({"ref": r, "text": meta_str(p, "notes") + " " + meta_str(p, "progress")}, wts)
        rows.append({"ref": r, "title": titles.get(r, ""), "status": p.status,
                     "branch": ps.redact(str((wt or {}).get("branch") or ""))[:80],
                     "since": str(p.meta.get("updated") or ""),
                     "queued": ps.redact(waits.get(r) or ("queued" if r in queued else ""))[:160]})
    rows.sort(key=lambda x: x["since"])
    return rows


def sync_board(view: View, c: dict[str, Any], scfg: dict[str, Any], sst: dict[str, Any], inp: dict[str, Any],
               out: dict[str, Any], on: bool, hand: list[dict[str, Any]] | None = None,
               live: dict[str, dict[str, Any]] | None = None, background: dict[str, str] | None = None,
               beside: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    """CC61: the approval page's board (strip + cards) and the screenshots still to upload. CC63: the hand-session
    cards go after the ask cards. CC69: Working now lists every live session (``working_rows``); ``conduct.working``
    and ``conduct.waiting`` still count only the conductor's (they feed the cap). CC99: ``beside`` gets what
    ``needs_all_block`` needs (``whole``, ``extra``, ``ready_refs``); the board itself is the same with or without."""
    import prompt_asks as pa
    import prompt_sync as ps
    import usage_cache as uc

    by_ref = {ref_of(p): p for p in view.prompts}
    titles = {r: ps.redact(p.title or p.name) for r, p in by_ref.items()}
    asks = pa.load()
    reviews = {str(a.get("prompt")) for a in asks if a.get("kind") == "review" and not a.get("answer_kind")}
    dw = (view.spec or {}).get("deploy_windows") or {}
    later = [t for t in sorted(dw.get("times") or []) if t > datetime.fromtimestamp(view.now).strftime("%H:%M")]
    window = (f"holds the {later[0] if later else sorted(dw['times'])[0]} deploy window" if dw.get("enabled")
              and dw.get("times") else "holds the next deploy")
    blocks = {r: window for r in reviews if r in by_ref and by_ref[r].status in ("on-main", "on-branch")}
    cards, uploads = ps.cards(asks, titles, blocks, sst.get("assets") or {}, view.now, scfg)
    ucfg = (view.spec or {}).get("usage")
    summ = uc.summary(uc.load(str(ucfg.get("cache") or uc.DEFAULT_CACHE)), ucfg, view.now) if isinstance(ucfg, dict) else {}
    today = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d")
    item = lambda r, **kw: {"ref": r, "title": titles.get(r, ""), **kw}  # noqa: E731
    calm = lambda t: calm_words(ps.redact(t))  # noqa: E731
    blocked = [item(r, why=ps.redact(owner_ask(p))[:160]) for r, p in sorted(by_ref.items()) if p.status == "blocked"]
    done = [item(r, status=p.status) for r, p in by_ref.items() if p.status in ("on-main", "deployed", "done")
            and str(p.meta.get("updated") or "").startswith(today)]
    refs, holders = prompt_holders(view)
    stages = {r: (str(p.status or ""), str(p.meta.get("updated") or "")) for r, p in by_ref.items()}
    live = hand_live(view) if live is None else live
    background = background_work(view) if background is None else background
    working = working_rows(out["state"].get("sessions", {}), view.sessions, live, holders, view.now, refs, stages,
                           background)
    for w in working:  # a conductor row's title, as before
        w["title"] = w["title"] or titles.get(w["ref"], "")
    rows = [{"ref": r, "stage": e.get("stage"), "state": e.get("state")}  # after this tick's launches
            for r, e in sorted(out["state"].get("sessions", {}).items())]
    # Owner 11-29: a queued prompt that already has a session is shown under Working now, not as "Queued" here
    started = {r["ref"] for r in rows} | {w["ref"] for w in working if w.get("ref")}
    adoptable = adoptable_rows(view, by_ref, titles, started, out)
    board = {
        "conduct": {"on": on, "cap": out.get("cap", c["cap"]),  # CC68: the effective cap (auto: follows memory)
                    "working": sum(1 for r in rows if r["state"] == "working"),
                    "waiting": sum(1 for r in rows if r["state"] == "waiting_owner"),
                    "mode": out.get("mode", "fixed"), "cap_max": c["cap_max"],
                    "mem_gb": None if inp.get("mem_gb") is None else round(inp["mem_gb"], 1),
                    "auto_approve_plans": bool(c.get("auto_approve_plans")),  # CC77
                    **({"builder_host": c["builder_host"]} if c.get("builder_host", "server") != "server" else {})},
        "pace": {"pct": summ.get("pct"), "stop": c["pace_stop_pct"], "week_gone": summ.get("week_gone_pct")},
        **working_board(working),
        "next": [item(r["ref"], why="starts now" if r["verdict"] == "start" else calm(r["why"]))
                 for r in out["next"][:5]],
        "blocked": blocked, "blocked_total": len(blocked),  # CC145: every blocked row, in ref order
        "done_today": done[:15], "done_total": len(done),
        "stops": [calm(x) for x in out["stops"]],
        "pause_applied_at": sst.get("pause_applied_at"),
        "queue": ([x for x in c["only"] if x != CLOSED] if c.get("only") else None),  # CC64: None = open
        "queue_closed": c.get("only") == [CLOSED],  # CC66: nothing starts
        "start": [item(x["ref"], cost=ps.redact(meta_str(by_ref[x["ref"]], "cost"))[:120],
                       needs_owner=ps.redact(x.get("needs_owner") or "")[:160],
                       queued=x["ref"] in (c.get("only") or []) or x["ref"] in (c.get("owner_starts") or []))
                  for x in inp["candidates"] if x["ref"] in by_ref and x["ref"] not in started][:8],
        "start_applied_at": sst.get("start_applied_at"),
        "adoptable": adoptable[:ADOPTABLE_CAP], "adoptable_total": len(adoptable),  # CC70: Stuck, no session
        "filed": [{**{k: ps.redact(f[k])[:160] for k in ("ref", "title", "filed_by", "at", "cost", "auto")},  # CC78
                   "evidence": ps.redact(f["evidence"])[:FILED_EVIDENCE_CAP]} for f in filed_rows(view)],
        "laptop": [{"ref": r, "title": titles.get(r, ""), "branch": ps.redact(b)[:120],  # CC108: read-only rows
                    "since": str(p.meta.get("updated") or "")}
                   for r, p in by_ref.items() if (b := pc.laptop_hold(p.meta))],
        "cards": cards + list(hand or []),
        "plans_approved": list(out["state"].get("plans_approved") or []),  # CC77: newest last, at most 20
    }
    waits = (out.get("auto") or {}).get("waits") or {}
    for card in cards:  # CC77: why the toggle left this plan for the owner
        if c.get("auto_approve_plans") and card.get("kind") == "plan" and card["id"] in waits and not card.get("sent"):
            card["auto_wait"] = ps.redact(waits[card["id"]])[:160]
    # CC67: what each item really holds back (owner 11-28: on every card, hand cards too) and the terminal's Needs you
    held = {k.lower(): v for k, v in held_refs(view).items()}
    for card in board["cards"]:
        refs = held.get(str(card.get("ref") or "").lower(), []) if card.get("ref") else []
        card["blocks"], card["held_refs"] = len(refs), refs[:HELD_REFS_CAP]
    statuses = {r: str(p.status or "") for r, p in by_ref.items()}
    whole: list[tuple[dict[str, Any], str]] = []
    board["needs"], board["needs_total"] = needs_items(
        needs_you_rows(view), view.now, held, {str(h.get("sid") or "") for h in hand or []}
        | set(background),  # CC69: a turn end that waits on its own background work asks the owner nothing
        str((view.spec or {}).get("repo") or "."), titles,
        {str(h["ref"]).lower() for h in hand or [] if h.get("ref")}, statuses, whole)
    extra = mark_ready(board, out, held, titles, statuses)
    import prompt_run as prun  # CC71: the strip's proofs owed and last deploy, and a failed deploy leads Needs you

    try:
        board["proofs_owed"] = len(proofs_owed(view))
    except (OSError, ValueError, KeyError):
        board["proofs_owed"] = None
    board["last_deploy"] = last_deploy_board(prun.last_deploy_record())
    board["deploy_windows"] = sorted(dw.get("times") or []) if dw.get("enabled") else []
    board["needs_applied_at"] = sst.get("needs_applied_at")
    row = deploy_needs_row(board["last_deploy"])
    if row:
        board["needs"] = [row, *board["needs"]][:NEEDS_CAP]
        board["needs_total"] += 1
        extra = [row, *extra]
    if beside is not None:
        beside.update(whole=whole, extra=extra, ready_refs={w["ref"].lower() for w in board["ready_waits"]})
    return ps.fit(board), uploads


def calm_words(text: str) -> str:
    """A board text without the numbers that move every tick (the gauge has them; the terminal report keeps them):
    the week's pace, and CC68: MemAvailable (the slots guard and auto mode's floor), so memory hovering below a
    floor never changes the board's hash and relaunches a billed sync."""
    text = re.sub(r"usage is \d+%, at or over", "usage is at or over", text)
    text = re.sub(r"Memory is [\d.]+ GB, below", "Memory is below", text)
    return re.sub(r"Memory is under pressure \([^)]*\)", "Memory is under pressure", text)


READY_DO = {"needs owner": "/cc set <ref> <status> --needs-owner \"answered: <your words>\"",
            "costs credits": "press Start in Start next (it spends credits): the conductor starts it next tick",
            "filed by a session": "/cc accept <ref>",
            "not in `only`": "not in the queue: press Start on it, or open the queue",
            "parked": "Start it again: its own session resumes"}


def mark_ready(board: dict[str, Any], out: dict[str, Any], held: dict[str, list[str]], titles: dict[str, str],
               statuses: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """CC68 (owner 11-28: "I don't create bottlenecks"): every prompt the conductor would start now but for the owner
    (``out["ready_waits"]``) and every conductor session's plan card is ``ready``. A ready prompt with no card or
    Needs-you row gets a row of kind ``ready``. Ready rows go first, before the cap; ``ready_total`` counts them.
    Returns the rows it added (CC99)."""
    import prompt_sync as ps

    waits = list(out.get("ready_waits") or [])
    board["ready_waits"] = [{"ref": w["ref"], "why": ps.redact(w["why"])[:160]} for w in waits]
    refs = {w["ref"].lower() for w in waits}
    mine = {r.lower() for r in (out.get("state") or {}).get("sessions", {})}
    ready = set()
    for card in board["cards"]:
        ref = str(card.get("ref") or "").lower()
        if ref and (ref in refs or (card.get("kind") == "plan" and ref in mine)):
            card["ready"] = True
            ready.add(ref)
    for it in board["needs"]:
        if it["ref"].lower() in refs:
            it["ready"] = True
            ready.add(it["ref"].lower())
    extra = []
    for w in waits:
        if w["ref"].lower() in ready:
            continue
        hr = held.get(w["ref"].lower(), [])
        why = ps.redact(w["why"])[:200]
        extra.append({"kind": "ready", "ref": w["ref"], "title": titles.get(w["ref"], ""), "why": why, "at": "",
                      "blocks": len(hr), "held_refs": hr[:HELD_REFS_CAP],
                      "do": next((d for k, d in READY_DO.items() if why.startswith(k)), "")
                      .replace("<ref>", w["ref"]).replace("<status>", (statuses or {}).get(w["ref"]) or "pending"),
                      "ready": True, **needs_answer_fields("ready", why, w["ref"])})
        ready.add(w["ref"].lower())
    if extra:
        rows = sorted(board["needs"], key=lambda i: not i.get("ready"))  # stable: ready first, then CC67's rank
        board["needs"] = (extra + rows)[:NEEDS_CAP]
        board["needs_total"] += len(extra)
    else:
        board["needs"] = sorted(board["needs"], key=lambda i: not i.get("ready"))
    board["ready_total"] = len(ready)
    return extra


def conduct_sync(view: View, c: dict[str, Any], scfg: dict[str, Any], sst: dict[str, Any], inp: dict[str, Any],
                 out: dict[str, Any], on: bool, dry: bool, sync: dict[str, Any],
                 hand: list[dict[str, Any]] | None = None, live: dict[str, dict[str, Any]] | None = None,
                 background: dict[str, str] | None = None,
                 built: tuple[dict[str, Any], list[str]] | None = None) -> list[str]:
    """CC61 step 3: rebuild the board, then push/poll when due (``prompt_sync.due``); failures in words. CC72:
    ``built`` is this tick's ``sync_board`` when the tick already built it (the desk's board.json is the same one)."""
    import prompt_conduct as pcd
    import prompt_sync as ps

    board, uploads = built or sync_board(view, c, scfg, sst, inp, out, on, hand, live, background)
    h = ps.board_hash(board)
    what, why = ps.due(sst, h, board, view.now, scfg)
    sync.update(what=what, why=why, cards=len(board["cards"]), uploads=len(uploads), n=sst.get("n"),
                board_error=sst.get("board_error"))  # CC82
    if dry:
        return []

    def run(argv: list[str]) -> tuple[int, str]:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=c["cwd"])
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, type(e).__name__
        return r.returncode, (r.stdout + r.stderr)

    errors = []
    if what == "timeout":
        name = (sst.get("running") or {}).get("name")
        for a in inp["agents"]:
            if a.get("name") == name and a.get("pid") and a.get("sessionId"):
                pcd.stop_session(lambda argv, env: run(argv), c["claude_bin"], a["sessionId"])  # CC97
        sync.setdefault("msgs", []).append(ps.timed_out(sst))  # CC83: pushed again next tick
        sync["board_error"] = sst["board_error"]
    full = {pcd.short_id(a["sessionId"]): a["sessionId"] for a in inp["agents"] if a.get("sessionId")}
    for sid in ps.sweep(inp["agents"], sst.get("running")):
        run([c["claude_bin"], "stop", sid])
        if sid in full:  # CC97: what the stop left with that exact id
            pcd.end_leftovers(full[sid])
    if what in ("push", "poll"):
        board["pushed_at"] = _iso(view.now)
        err = ps.launch(scfg, sst, board, uploads, h, what, view.now, c["claude_bin"], run)
        if err:
            errors.append(err)
        else:
            sync["started"] = sst["n"]
    ps.save_state(scfg, sst)
    return errors


def desk_line(desk: dict[str, Any]) -> str:
    """CC72: the tick's one ``desk:`` line: off, a dry run, or when board.json was written and the inbox's counts."""
    if not desk.get("enabled"):
        return "desk: off (prompts.conduct.desk.enabled)"
    if desk.get("dry_run"):
        return "desk: dry run: nothing written, nothing taken in"
    k = desk.get("counts") or {}
    head = (f"desk: board.json written {datetime.fromtimestamp(desk['written_at']).strftime('%H:%M:%S')}"
            if desk.get("written_at") else "desk: board.json NOT written")
    tail = [desk["error"]] if desk.get("error") else [
        f"{k.get('taken', 0)} taken in, {k.get('bad', 0)} bad, {k.get('failed', 0)} failed, {k.get('left', 0)} left"]
    tail += [f"{e}" for e in desk.get("part_errors") or []]
    return " · ".join([head, *tail])


def sync_line(sync: dict[str, Any]) -> str:
    if not sync.get("enabled"):
        return "Sync · off (prompts.conduct.sync.enabled + page_url)"
    head = f"Sync · {sync['what']}: {sync['why']} · {sync.get('cards', 0)} card(s)"
    if sync.get("started"):
        head += f" · sync {sync['started']} started"
    if sync.get("board_error"):  # CC82: the newest sync did not set the board
        head += f"\n  last push failed: sync {sync['board_error']['n']}: {sync['board_error']['error']}"
    return "\n".join([head] + [f"  {m}" for m in sync.get("msgs") or []])


def conduct_report(view: View, c: dict[str, Any], inp: dict[str, Any], out: dict[str, Any], on: bool,
                   dry: bool) -> str:
    import prompt_conduct as pcd

    counts: dict[str, int] = {}
    for r in out["rows"]:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    pace = f"{inp['pace']:.0f}%" if inp["pace"] is not None else "unknown"
    mem = inp.get("mem_gb")
    cap = (f"auto · cap {out.get('cap', 0)} of max {c['cap_max']} · memory "  # CC68
           + (f"{mem:.1f} GB" if mem is not None else "unknown") + f" (floor {float(c['mem_floor_gb']):g})"
           if out.get("mode") == "auto" else f"cap {c['cap']}")
    head = (f"Conduct · {'ON' if on else 'OFF'}" + (" · dry run: nothing is run" if dry else "")
            + f" · {cap} · working {counts.get('working', 0)} · waiting on owner {counts.get('waiting_owner', 0)}"
            + f" · queued {counts.get('queued', 0)} · parked {counts.get('parked', 0)}"
            + f" · pace {pace} (stop at {c['pace_stop_pct']}%)"
            + f" · memory {'OK' if not inp['guard'] else inp['guard']} · {queue_line(view, c.get('only'))}"
            + f" · auto start {'ON' if c['auto_start'] else 'OFF'}"
            + f" · auto-approve plans {'ON' if c.get('auto_approve_plans') else 'OFF'}")
    lines = [head, *(f"  {x}" for x in (out.get("auto") or {}).get("lines", []))]
    if dry and not on:
        lines.append("  conduct is OFF: a real tick would do nothing (this shows what it would do if on)")
    lines += ["", f"Sessions ({len(out['rows'])})"]
    lines += [f"  {r['ref']:<14} {str(r.get('sid') or '-')[:8]:<9} {r['stage']:<6} {r['state']:<14} "
              f"agent {r.get('agent') or '-'} · {(view.now - r['since']) / 60:.0f} min in stage"
              + (f" · {r['why']}" if r.get("why") else "") for r in out["rows"]] or ["  none"]
    lines += ["", f"Next (`cc next --parallel` order, {len(out['next'])})"]
    lines += [f"  {'start' if r['verdict'] == 'start' else 'skip '}  {r['ref']:<14} "
              + (f"run {r['path']}" if r["verdict"] == "start" else r["why"]) for r in out["next"]] or ["  none"]
    if out.get("adopt"):  # CC70
        lines += ["", f"Adopted ({len(out['adopt'])})"]
        lines += [f"  {r['verdict']:<6} {r['ref']:<14} {r['why']}" for r in out["adopt"]]
    if out["stops"]:
        lines += ["", "No new starts: " + "; ".join(out["stops"])]
    if out.get("recovered"):  # CC131: one line per stalled build resumed once, when its copy is claimed
        lines += ["", f"Recovered ({len(out['recovered'])})"] + [f"  {x}" for x in out["recovered"]]
    if out.get("freed"):  # CC97: what each stop and free gave back
        lines += ["", f"Freed ({len(out['freed'])})"] + [f"  {x}" for x in out["freed"]]
    if out.get("closed"):  # CC123: one line per card closed on a finished prompt
        lines += ["", f"Closed cards ({len(out['closed'])})"] + [f"  {x}" for x in out["closed"]]
    if out.get("stopped"):  # CC124: one line per session on a finished prompt
        lines += ["", f"Stopped on finished prompts ({len(out['stopped'])})"] + [f"  {x}" for x in out["stopped"]]
    if mem is not None and mem < float(c["mem_floor_gb"]) and inp.get("hand_mb"):
        n, mb = inp["hand_mb"]
        lines += ["", f"Open terminals: {n} · ~{mb / 1024:.1f} GB (never closed by the conductor)"]
    lines += ["", f"Actions ({len(out['actions'])}" + (", dry run: none run)" if dry else ")")]
    lines += [f"  {pcd.command_line(a)}" for a in out["actions"]] or ["  none"]
    return "\n".join(lines)


def cmd_inbox(view: View, args: argparse.Namespace) -> int:
    """Every open owner ask, by kind (CC18 Do 3), oldest first in each; a deploy OK on a deployed prompt was answered
    by that deploy and is listed last with the line that clears it. ``--mine`` (CC40): this session's own messages."""
    if getattr(args, "mine", False):
        return inbox_mine(args)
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
        umap = view.unit_map()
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
    return f"  {fit(r['module'] + ' ' + (r['id'] or r['name']), 22):<23}{r['rank']:<8}{r.get('class', ''):<10}{fit(what, 110)}" + (
        f"  · cost: {r['cost']}" if r["cost"] else "") + ("  · auto: proof_cmd runs at deploy" if r.get("auto") else "")


def ship_lines(plan: dict[str, Any], umap: dict[str, Any], prod: list[str] | None, query: str | None) -> list[str]:
    """What would ship: Prompts, Migrations, Not proven tested (deploy-plan and deploy-ready print the same)."""
    import prompt_deploy as pd

    head = ", ".join(prod or [])
    lines = ["", "Prompts"]
    for e in plan["prompts"]:
        label = f"{e['module']} {e['id'] or e['name'].removesuffix('.md')}"
        shas = sha_cell(e["commits"]) or "-"
        tail = (f"waits: {', '.join(pd.compact(e['waits'], umap))}" if e["waits"] else
                "live: deploy-check --apply sets it deployed" if e["state"] == "live" else
                "no-unit: deploy-check --apply sets it deployed" if e["state"] == "no-unit" else e["state"])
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
        print(json.dumps({"now": _iso(view.now), "prod_revision": head or None, **plan, "follow_ups": follow_ups()},
                         indent=1, default=str))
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
    fus = follow_ups()
    if fus:  # CC40 Do 7: the hand steps next to the restarts
        lines += ["", "Follow-up steps (by hand: deploy-run cannot do them; `requests --close <id> --owner … --proof …`)"]
        lines += [f"  {r['id']}  {r.get('prompt')} · {r.get('state')}" + (f" · {r['note']}" if r.get("note") else "")
                  for r in fus]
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
    if answer and asker:  # CC40 Do 5: the verdict reaches the requester without a relay
        notify(str(asker), "request", f"request {answer['id']} {answer.get('prompt')}: {answer.get('verdict')}",
               ref=str(answer.get("prompt") or ""))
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


_floor_sleep = time.sleep  # CC144: the floor wait's sleep (tests fake it)


def _floor_waiter(pr: Any, floor: int, every: float, wait_for: float, first: str) -> Callable[[dict[str, Any]], str | None]:
    """CC144: ``before_step`` while a sandbox holds its lock. The first step was read just before the run (no second
    read); a later step below the floor is read again every ``every`` s for up to ``wait_for`` s and goes on at the first
    read at or above it. Still low: the reason (its start is what ``failure_class`` and ``_MEM_FLOOR`` read)."""
    def check(st: dict[str, Any]) -> str | None:
        if st["unit"] == first:
            return None
        c = pr.memory(floor)
        if c["ok"]:
            return None
        reason = f"memory below the floor before {st['unit']}: {c['detail']}"
        n = int(wait_for // every) if every > 0 and wait_for > 0 else 0
        for i in range(1, n + 1):
            print(f"{reason}; waiting {every:g} s ({i} of {n})")
            _floor_sleep(every)
            c = pr.memory(floor)
            if c["ok"]:
                print(f"memory back above the floor before {st['unit']}: {c['detail']}")
                return None
            reason = f"memory below the floor before {st['unit']}: {c['detail']}"
        return reason + (f" (waited {wait_for / 60:g} min)" if n else "")
    return check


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
    import prompt_quote as pqt

    wait_s = 0.0 if args.dry_run else float(os.environ.get("CC_QUOTE_WAIT_S") or 0)  # deploy_launch.sh: /deploy
    if not pqt.check(owner_ok, "deploy-run", wait_s):  # CC42 Do 4: also on --dry-run, so an invented quote fails early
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
    held_window, prior = (None, False) if args.dry_run else _hold_window(view, owner_ok, plan)
    try:
        checks = pr.ready(view, umap, plan, prod)
    except BaseException:
        _drop_window(held_window, prior)
        raise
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
                  + (", ".join(n for _, n in _live_others(view)) or "nobody (no other live session)"))
            if sbx:
                print(f"would take the sandbox lock {sbx} if free (now {sbx_now}); if held, restart anyway with the "
                      "memory floor checked before each step (low before the first: nothing restarts; low before a "
                      "later one: waited on)")
        if todo:
            print(f"\nwould stop first: {len(todo)} migrations to apply by hand ({', '.join(m['file'] for m in todo)})")
        if not ok:
            print("\nwould not run: " + "; ".join(waits))
        return 1 if not ok else 3 if todo else 0
    if not ok:
        _drop_window(held_window, prior)
        print("\nNothing restarted. Rerun when every check is OK.")
        bad = [c for c in checks if not c["ok"]]
        cls = "memory" if bad and all(c["name"] == "memory" for c in bad) else "not-ready"  # CC144: the window retries it
        _say_failed({"class": cls, "reason": " ".join(str(waits[0] if waits else "a check WAITs").split())[:160],
                     "live": [], "not_live": list(plan["units"])})
        return 1
    if todo:
        _drop_window(held_window, prior)
        lines = ["", "Migrations to apply BY HAND first (deploy-run never runs one): " + str(plan["migrate"] or "")]
        lines += [f"  {m['file']}  ({m['module']} {m['id']}, {m['sha']})" for m in todo]
        lines += ["", f"Then rerun: {rerun}" + (f" --only {args.only}" if args.only else "")]
        print("\n".join(lines))
        _say_failed({"class": "migrations", "reason": (f"{len(todo)} migration{'s' if len(todo) != 1 else ''} to "
                     f"apply by hand: " + ", ".join(m["file"] for m in todo))[:160],
                     "live": [], "not_live": list(plan["units"])})
        return 3
    if not plan["steps"]:
        print("\nnothing to restart: every needed unit already runs these commits")
        code = _deploy_run_tail(view, args, umap, None)
        run_proofs(View(view.cfg, view.now), getattr(args, "deployed_rels", []), args.no_commit, umap=umap)
        return code
    held = _take_lock(sbx) if sbx else None
    before = None
    if sbx and held is not None:
        print(f"\nsandbox lock taken ({sbx}): no new sandbox starts during this restart")
    elif sbx:
        who = sbx_now if sbx_now.startswith("held by") else "held by another process"
        print(f"\nsandbox lock {who}: restarting anyway; memory floor checked before each step (before the first; "
              "waited on before a later one)")
        floor = int(opt.get("min_available_mb") or 0)
        first = plan["steps"][0]["unit"]
        c = pr.memory(floor) if floor else {"ok": True}
        if not c["ok"]:  # CC144: low before step 1 restarts nothing; no window opened, no record, nobody told
            reason = f"memory below the floor before {first}: {c['detail']}"
            print(f"\nNothing restarted: {reason}")
            _drop_window(held_window, prior)
            _say_failed({"class": "memory", "reason": " ".join(reason.split())[:160], "live": [],
                         "not_live": list(plan["units"])})
            return 1
        if floor:
            before = _floor_waiter(pr, floor, float(opt.get("floor_wait_every_s") or 0),
                                   float(opt.get("floor_wait_for_s") or 0), first)
    window = open_window(view, owner_ok, plan["units"], window_minutes(plan))  # rewrites the held one and tells all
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
            _say_failed((rec or {}).get("failure") or {
                "class": "locked" if rec is None else "other",
                "reason": "the deploy lock is held or unusable: nothing restarted" if rec is None
                else " ".join(str(rec.get("result") or "no result").split())[:160],
                "live": [], "not_live": list(plan["units"])})
            return code
        code = _deploy_run_tail(view, args, umap, rec)
    finally:
        _end_window(view, args, window, code, rerun, me)
    # CC47 Do 2: after the window ends (a probe never holds main closed), only when every step came up
    run_proofs(View(view.cfg, view.now), getattr(args, "deployed_rels", []), args.no_commit, umap=umap)
    return code


def _say_failed(failure: dict[str, Any]) -> None:
    """CC137: one ``FAILED: {json}`` line (class, step, reason, live / not live, the continue command) for the window's
    report line. Never the owner's quote: only plan unit names and a reason of at most 160 characters."""
    import prompt_run as prun

    f = {**failure, "continue": prun.continue_command(str(failure.get("class") or ""))}
    print(prun.FAILED_PREFIX + json.dumps(f, sort_keys=True))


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
    args.deployed_rels = rels  # CC47: the prompts this deploy set deployed run their proof_cmd after the window
    return 0


def cmd_proofs(view: View, args: argparse.Namespace) -> int:
    import prompt_plan as pp

    if args.legacy or args.close:
        return proofs_legacy(view, args)
    if getattr(args, "run", None) is not None:
        return proofs_run(view, args)
    rows = pp.proofs([p for p in view.prompts if not args.module or p.module == args.module])
    carry = getattr(args, "carry_candidates", False)
    if carry:
        rows = [r for r in rows if r.get("carry")]
    if args.json:
        print(json.dumps({"now": _iso(view.now), "proofs": rows}, indent=1, default=str))
        return 0
    stamp = datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')
    if carry:  # CC46 Do 5: a session reviews each, then closes the proven part and carries the owner item
        print(f"Carry candidates · {stamp} · {len(rows)} deployed prompts with a recorded proof and an owner item")
        for r in rows:
            ref = f"{r['module']}/{r['id'] or r['name']}"
            print(_proof_line(r))
            print(f"      owner item: {fit(r['owner_item'], 110)}")
            print(f'      → {CC_PY} set {ref} done --carry "<the owner item>" --proof "<the proven part>"')
        if not rows:
            print("  none")
        return 0
    counts = " · ".join(f"{n} {k}" for k in pp.RANKS if (n := sum(r["rank"] == k for r in rows)))
    classes = " · ".join(f"{n} {k}" for k in pp.PROOF_CLASSES if (n := sum(r["class"] == k for r in rows)))
    print(f"Proofs owed · {stamp} · {len(rows)} deployed prompts ({counts or 'none'}): proved first, owner last"
          + (f" · class: {classes}" if classes else ""))
    print("\n".join(_proof_line(r) for r in rows) if rows else "  none")
    return 0


def cmd_flow(view: View, args: argparse.Namespace) -> int:
    """CC46 Do 1: each open prompt in exactly one stage; per stage its count, its oldest age and who acts next."""
    import prompt_plan as pp

    fl = _flow(view, args.module)
    if args.json:
        print(json.dumps({"now": _iso(view.now), **fl}, indent=1, default=str))
        return 0
    print(f"Flow · {datetime.fromtimestamp(view.now).strftime('%Y-%m-%d %H:%M')} · {fl['total']} open prompts")
    for st in fl["stages"]:
        old = f" · oldest {age(st['oldest_s'])}" if st.get("oldest_s") is not None else ""
        late = sum(1 for r in st["items"] if pp.is_late(st["stage"], r.get("age_s")))
        old += f" · ⚠ {late} late" if late else ""
        print(f"{st['stage']} {st['count']}{old} · next: {st['next']}")
        items = st["items"] if args.all else st["items"][:5]
        for r in items:
            ref = f"{r['module']}/{r['id'] or r['name']}"
            extra = f" · {r['rank']}" if r.get("rank") else ""
            extra += f" · from {r['parent']}" if r.get("parent") else ""
            when = age(r["age_s"]) if r.get("age_s") is not None else "?"
            mark = "⚠" if pp.is_late(st["stage"], r.get("age_s")) else " "  # CC55 Do 6
            print(f"  {fit(ref, 28):<29}{r['status']:<10}{when:>5}{mark} {fit(r['title'] or r['name'], 60)}{extra}")
        if len(st["items"]) > len(items):
            print(f"  +{len(st['items']) - len(items)} more: flow --all")
    return 0


CC_PY = "python3 /opt/claude-code-hooks-mastery/scripts/command_center.py"  # CC46: pasteable lines


def proofs_run(view: View, args: argparse.Namespace) -> int:
    """CC47 Do 4: ``proofs --run [ref]``: the owed ``proof_cmd``s now (one prompt's, or every deployed one with one),
    under the same lock and guards as deploy-run's; never while a restart window is open (units may be down)."""
    path = str(view.spec.get("restart_window") or "")
    if path and os.path.exists(path):
        print("proofs --run: a restart window is open (units may be down); rerun after \"deploy done\"", file=sys.stderr)
        return 2
    rels = None
    if args.run:
        try:
            p = find_prompt(view, args.run)
        except LookupError as e:
            print(e, file=sys.stderr)
            return 2
        if p.status != "deployed" or not str(p.meta.get("proof_cmd") or "").strip():
            print(f"{ref_of(p)} is {p.status}" + ("" if p.meta.get("proof_cmd") else " and has no proof_cmd:")
                  + ": nothing to run (a proof_cmd runs on a deployed prompt)", file=sys.stderr)
            return 2
        rels = [p.rel]
    elif not any(p.status == "deployed" and p.meta.get("proof_cmd") for p in view.prompts):
        print("proofs --run: no deployed prompt has a proof_cmd")
        return 0
    return run_proofs(view, rels, args.no_commit)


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
        import prompt_quote as pqt

        if not pqt.check(words, "proofs --legacy --close"):  # CC42 Do 4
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


def cmd_priority(view: View, args: argparse.Namespace) -> int:
    """Owner 11-29: ``priority`` shows, ``priority set <pattern>...`` replaces and ``priority clear`` empties
    ``prompts.conduct.priority``: ``cc next`` (and so the desk) starts matching prompts first, in that order."""
    import prompt_plan as pp

    if args.action == "set" and not args.patterns:
        print("priority set: name at least one pattern (module/ID glob such as ops/CC*, or a module)", file=sys.stderr)
        return 2
    if args.action in ("set", "clear"):
        pats = [x.strip() for x in args.patterns if x.strip()] if args.action == "set" else []
        _set_conduct_key("priority", lambda _: pats)
    else:
        pats = pp.priority_of(view.spec)
    open_ = [p for p in view.prompts if p.status not in pc.CLOSED and not p.legacy]
    for pat in pats:
        if not any(pp.priority_rank([pat], p.module, p.id) == 0 for p in open_):
            print(f"warning: {pat} matches no open prompt (kept)")
    print("priority: " + (", ".join(pats) + " · then the rest by module" if pats else "none (module order)"))
    return 0


def cmd_next(view: View, args: argparse.Namespace) -> int:
    import prompt_plan as pp

    try:
        umap = view.unit_map()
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


# --- CC48: status, the progress of each project ------------------------------------------------------------

OVERLAPS_SHOWN = 2  # CC48 Do 5: a held row names its first 2 overlaps, then "+n more" (`next` names every one)
_OVERLAP = ("overlaps ", "shares units with ")


def collapse_why(why: str, shown: int = OVERLAPS_SHOWN) -> str:
    """A ``next`` held reason with its overlap parts cut to the first ``shown``, then ``+n more overlaps``."""
    parts = [x for x in str(why or "").split("; ") if x]
    laps = [x for x in parts if x.startswith(_OVERLAP)]
    rest = [x for x in parts if not x.startswith(_OVERLAP)]
    more = [f"+{len(laps) - shown} more overlap{'s' if len(laps) - shown != 1 else ''}"] if len(laps) > shown else []
    return "; ".join(rest + laps[:shown] + more)


def project_order_of(view: View) -> list[str]:
    """The modules the ``project_order`` rules name, first ones first (CC48: the summary's order)."""
    rules = (view.spec or {}).get("project_order")
    names = [str(r.get(k) or "").lower() for r in rules if isinstance(r, dict) for k in ("first", "then")] \
        if isinstance(rules, list) else []
    return list(dict.fromkeys(n for n in names if n))


def _req_word(r: dict[str, Any]) -> str:
    return f"req {str(r.get('id') or '')[-4:]} {r.get('state') or ''}".strip()


def project_status(view: View, module: str) -> dict[str, Any]:
    """CC48 Do 5: one project (module): progress, stage counts, holds, Running now, Run next + Can also start now,
    Held back (deps, project order, overlaps collapsed; blocked prompts with their notes) and what waits on a
    deploy, a proof or the owner (with the deploy request where there is one)."""
    import prompt_plan as pp
    import prompt_requests as pq

    m = next(x for x in view.modules if x["module"] == module)
    fl = pp.flow(view, module)
    nx = _next(view, parallel=True)
    holds = pp.holds_of(view)
    rules = [r for r in holds["rules"] if module in (r["first"], r["then"])]
    by_rel = {p.rel: p for p in view.prompts}
    running = []
    for p in sorted((p for p in view.prompts if p.module == module and view.work_status_of(p) == "running"),
                    key=lambda p: (pc._order_key(p.order), p.name)):
        run = next((r for r in view.runs_of(p) if r.get("live")), None)
        since = pp._since(p)
        running.append({"ref": ref_of(p), "rel": p.rel, "title": p.title, "sid8": (run or {}).get("sid8")
                        or str(p.meta.get("session_id") or "")[:8], "age_s": (view.now - since) if since else None,
                        "progress": str(p.meta.get("progress") or "")})
    start = [{**r, "ref": f"{r['module']}/{r['id'] or r['name']}", "title": by_rel[r["rel"]].title}
             for r in nx["start"] if r["module"] == module]
    held = [{"ref": f"{r['module']}/{r['id'] or r['name']}", "rel": r["rel"], "title": by_rel[r["rel"]].title,
             "why": collapse_why(r["why"]), "order": by_rel[r["rel"]].order} for r in nx["held"] if r["module"] == module]
    for p in view.prompts:  # a blocked prompt is held too, by its notes (one waiting on the owner: Waiting)
        if (p.module == module and view.work_status_of(p) == "blocked" and p.has_frontmatter and not p.legacy
                and pp.flow_stage(p) == "building"):
            note = str(p.meta.get("notes") or "no reason given").strip()
            held.append({"ref": ref_of(p), "rel": p.rel, "title": p.title, "order": p.order,
                         "why": "blocked: " + fit(note, 140), "blocked": True})
    held.sort(key=lambda r: (pc._order_key(r["order"]), r["ref"]))
    reqs = {}
    for r in view.requests:  # oldest first: the newest open request per prompt wins
        if r.get("state") not in pq.REQUEST_CLOSED:
            reqs[str(r.get("prompt") or "").lower()] = r
    waiting = []
    for st in fl["stages"]:
        if st["stage"] == "building":
            continue
        for it in st["items"]:
            ref = f"{it['module']}/{it['id'] or it['name']}"
            req = reqs.get(ref.lower())
            waiting.append({"stage": st["stage"], "ref": ref, "rel": it["rel"], "title": it["title"],
                            "age_s": it["age_s"], "rank": it.get("rank") or "", "owner_item": it.get("owner_item") or "",
                            "request": _req_word(req) if req else ""})
    stages = {st["stage"]: st["count"] for st in fl["stages"]}
    # CC55 Do 5: finish before start. A branch no session holds for 3 days whose salvage outcome is a session's job
    # (salvage or rebase: no owner question, no uncommitted or unknown work) is Run next, oldest first, ahead of any new
    # prompt: the module's new work moves to Can also start. The git judgement runs only when such a branch exists.
    stale = [(p, age_s) for mod, p, _tip, age_s in stale_branches(view) if mod == module and not owner_ask(p)]
    outcome = {r.get("ref"): r["outcome"] for r in salvage_rows(view, module)} if stale else {}
    lands = [{"ref": ref_of(p), "rel": p.rel, "title": p.title, "land": True, "age_s": age_s}
             for p, age_s in stale if outcome.get(ref_of(p)) in ("salvage", "rebase")]
    run_next, also = (lands[:1], lands[1:] + start) if lands else (start[:1], start[1:])
    return {"module": module, "finished": m["finished"], "total": m["total"], "stages": stages,
            "rules": rules, "running": running, "run_next": run_next, "also": also, "held": held,
            "waiting": waiting}


def project_summaries(view: View, modules: list[str] | None = None) -> list[dict[str, Any]]:
    """CC48 Do 5/6: one summary per project with open work, the ``project_order`` modules first (in that order),
    then by name: progress, running, the prompt to run next, how many are held."""
    order = project_order_of(view)
    names = modules or [m["module"] for m in view.modules
                        if m["finished"] < m["total"] or m["running"] or m.get("active")]
    names = sorted(names, key=lambda n: (order.index(n) if n in order else len(order), n))
    out = []
    for n in names:
        st = project_status(view, n)
        out.append({"module": n, "finished": st["finished"], "total": st["total"], "running": len(st["running"]),
                    "run_next": st["run_next"][0]["ref"] if st["run_next"] else "", "also": len(st["also"]),
                    "held": len(st["held"]), "landing": st["stages"].get("landing", 0),
                    "waits_deploy": st["stages"].get("waits deploy", 0),
                    "hold": next((r["why"] for r in st["rules"] if r["then"] == n and r["held"]), ""),
                    "holds_others": [f"{r['then']} ({len(r['held'])} held)" for r in st["rules"]
                                     if r["first"] == n and r["held"]]})
    return out


PROJECTS_SHOWN = 6  # CC48 Do 6: the landing's Projects block; `status` lists every one


def landing_projects(view: View) -> dict[str, Any] | None:
    """CC48 Do 6: the bare /cc's one line per project: the ``project_order`` ones first, then those with a prompt
    running; at most ``PROJECTS_SHOWN``, with how many other projects have open work. None when there are none."""
    try:
        open_names = [m["module"] for m in view.modules if m["finished"] < m["total"] or m["running"] or m.get("active")]
        lead = [n for n in project_order_of(view) if n in open_names]
        lead += [m["module"] for m in view.modules if m["running"] and m["module"] not in lead]
        if not lead:
            return None
        return {"rows": project_summaries(view, lead[:PROJECTS_SHOWN]),
                "more": len(open_names) - min(len(lead), PROJECTS_SHOWN)}
    except Exception:  # noqa: BLE001 - one block never breaks the view (as morning_header)
        return None


def cmd_status(view: View, args: argparse.Namespace) -> int:
    """CC48 Do 5: ``status [module]``: one project in full, or one line per project (in project order). Reads only."""
    module = (args.module or args.module_pos or "").lower() or None
    if module and module not in {m["module"] for m in view.modules}:
        print(f"no prompts in module {module!r}; modules: " + ", ".join(m["module"] for m in view.modules), file=sys.stderr)
        return 2
    if module:
        got: dict[str, Any] = project_status(view, module)
    else:
        got = {"projects": project_summaries(view)}
    if args.json:
        print(json.dumps({"now": _iso(view.now), **got}, indent=1, default=str))
        return 0
    stamp = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d %H:%M")
    w = cc_render.width()
    lines = (cc_render.status_lines(got, str(view.spec["repo"]), stamp, w) if module
             else cc_render.summary_lines(got["projects"], stamp, w))
    print("\n".join(lines))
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


def morning_report(view: View) -> str | None:
    """CC39 Do 3: today's morning report as a path relative to this repo (absolute when outside it), or None."""
    import prompt_morning as pm

    try:
        return pm.report_rel(pm.day_of(view.now))
    except Exception:  # noqa: BLE001 - one header line never breaks the view
        return None


# --- CC39: the renderers (cc_render words them) ---------------------------------------------------------------------


def render_terminal(view: View, mode: str = "landing") -> str:
    """``landing`` (the bare /cc: one screen), ``work`` (session work) or ``full`` (every pre-CC39 section)."""
    s = view_sections(view)
    if mode == "work":  # CC80: the disk line first (/var/tmp ⚠ at 80%)
        disk = cc_render.disk_line(s, view.now, warn_only=False)
        return "\n".join(([disk] if disk else []) + cc_render.work(s))
    if mode == "full":
        return cc_render.full(s, view.now, col_widths(view), not view.modules)
    morning = bool(s["header"].get("morning_report")) and cc_render.morning_first_today(view.now)
    lines = cc_render.landing(s, view.now, morning=morning)
    if not view.modules:
        lines.append("(no prompts found; check the prompts block of the tracker config)")
    return "\n".join(lines)


def render_json(view: View, with_prompts: bool = False) -> str:
    return cc_render.render_json(view, view_sections(view), with_prompts)


def render_html(view: View) -> str:
    return cc_render.render_html(view, view_sections(view))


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


def _with_note(view: View, p: pc.Prompt, text: str) -> str:
    """``p``'s notes with ``YYYY-MM-DD: text`` appended (as ``set --notes`` writes them)."""
    day = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d")
    old = str(p.meta.get("notes") or "")
    return "; ".join([old, f"{day}: {text}"] if old else [f"{day}: {text}"])


def write_sweep(view: View, args: argparse.Namespace, *, date: str, is_kind: Any, rel_new: str, sid: str,
                eligible: list[str], build: Any, noun: str, issue_title: str, issue_body: str, commit_msg: str) -> int:
    """CC29 Do 4, shared by CC55's land sweep; CC129: a batch of at most ``BATCH_MAX`` refs with a cursor.

    1. An older open sweep of the kind that is running or blocked and whose holder is gone goes back to ``pending``
       (batch and cursor kept). One a live session holds, or in any other status, is never touched, and its refs stay
       out of the new batch; so do the refs of one whose write fails (a session claimed it meanwhile).
    2. The unreached, still-eligible refs of the older pending ones go first (oldest sweep first). Each records them in
       ``carried_out:``; it is ``superseded`` (``carried_to:``, its issue closed) only once nothing is left to carry
       (a ref no longer eligible counts as resolved), else it stays pending ("N of M unreached carried …").
    3. ``eligible`` fills the batch, minus any ref in the cursor of a sweep of the kind from the last
       ``RESWEEP_DAYS``. 4. Today's own sweep: not pending = a session has it (exit 1); pending with a cursor = started,
       so it is not rewritten (exit 0); else rewritten, its carried refs kept first.
    ``build(issue, batch, carried)`` gives the text; ``is_kind(p)``: p is a sweep of this kind."""
    import prompt_morning as pm

    sweeps = [p for p in view.prompts if is_kind(p)]
    same = next((p for p in sweeps if str(p.meta.get("sweep_date") or "") == date), None)
    if same and same.status != "pending":
        print(f"{same.rel} is {same.status}: a session has it, so it is not regenerated", file=sys.stderr)
        return 1
    if same and pm.cursor_of(same):
        print(f"{same.rel} is pending with a cursor ({len(pm.cursor_of(same))}/{len(pm.batch_of(same))} written): a "
              f"session started it, so it is not rewritten; `run {same.rel}` goes on from its cursor")
        return 0
    rel = same.rel if same else rel_new
    older = [p for p in sweeps if p.status not in pc.CLOSED and p.rel != rel
             and str(p.meta.get("sweep_date") or "") < date]
    held = [p for p in older if p.status not in ("pending", "running", "blocked") or live_sid(view, p, view.live)]
    held_rels = {h.rel for h in held}
    gone = [p for p in older if p.rel not in held_rels and p.status in ("running", "blocked")]
    carry = [p for p in older if p.rel not in held_rels]
    recent = pm.recently_swept(sweeps, date)
    skip = {r for p in held for r in pm.batch_of(p)} | recent
    first: list[str] = []
    if same:  # a same-day rerun: the refs it carried in stay first (their sources may be closed already)
        try:
            first = pm.batch_of(same)[:int(str(same.meta.get("carried") or 0))]
        except ValueError:
            first = []
    issue = str(same.meta.get("issue") or "") if same else ""
    gone_notes = {p.rel: (f"session {str(p.meta['session_id'])[:8]} gone" if p.meta.get("session_id")
                          else "no session holds it") + ": back to pending with its cursor" for p in gone}
    rels: list[str] = []
    if not args.dry_run:
        for p in gone:
            notes = _with_note(view, p, gone_notes[p.rel])
            try:
                pc.set_status(view.spec, p.rel, "pending", clear=["session_id"], notes=notes,
                              expect={"status": (p.status,)})
            except (ValueError, OSError) as e:
                print(f"{p.rel}: left alone, its refs stay out of the batch ({e})")
                carry.remove(p)
                skip |= set(pm.batch_of(p))
                continue
            p.meta["notes"] = notes  # the carry note below appends to it
            for s in {r["sid"] for r in view.runs_of(p)}:
                release_prompt(s, p.rel)
            rels.append(p.rel)
            print(f"{p.module} {p.id or p.name}: {p.status} → pending ({gone_notes[p.rel]})")

    def plan() -> tuple[list[str], dict[str, list[str]], int]:
        batch, credit = pm.plan_batch(eligible, carry, skip, first=first)
        carried_in = set(first) | {r for refs in credit.values() for r in refs}
        return batch, credit, sum(1 for r in batch if r in carried_in)

    batch, credit, n_carried = plan()
    if args.dry_run:
        for p in held:
            who = live_sid(view, p, view.live)
            print(f"{p.module} {p.id}: " + (f"held by live session {who}" if who else f"{p.status}")
                  + ": not touched, its refs stay out of the batch")
        for p in gone:
            print(f"{p.module} {p.id}: {p.status} → pending ({gone_notes[p.rel]})")
        for p in carry:
            left = pm.still_to_carry(p, batch, eligible, recent)
            print(f"{p.module} {p.id}: {len(credit.get(p.rel) or [])} of {len(pm.unreached(p))} unreached carried to "
                  f"{sid}, then " + (f"pending ({len(left)} still to carry)" if left else "superseded"))
        print(build(issue or None, batch, n_carried))
        return 0
    if not issue and not args.no_issue:
        issue = _create_issue(view, issue_title, issue_body.format(rel=rel))
    path = Path(str(view.spec["repo"])) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    closed: list[tuple[pc.Prompt, str]] = []
    done: set[str] = set()
    while True:  # the sources are written after the new file; one whose write fails is dropped and the batch re-planned
        path.write_text(build(issue or None, batch, n_carried))
        failed = []
        for old in carry:
            if old.rel in done:
                continue
            took = credit.get(old.rel) or []
            unreached = pm.unreached(old)
            left = pm.still_to_carry(old, batch, eligible, recent)
            out = [*pm.carried_out_of(old), *took]
            if left:
                note = f"{len(took)} of {len(unreached)} unreached carried to {sid}; {len(left)} still to carry"
                fields = {"carried_out": out}
                status = "pending"
            else:
                note = f"superseded by {rel}: {len(took)} unreached refs carried to {sid}"
                fields = {"carried_out": out, "carried_to": sid}
                status = "superseded"
            try:
                pc.set_status(view.spec, old.rel, status, notes=_with_note(view, old, note),
                              expect={"status": ("pending",)}, **fields)
            except (ValueError, OSError) as e:
                print(f"{old.rel}: left alone, its refs stay out of the batch ({e})")
                failed.append(old)
                continue
            done.add(old.rel)
            first = [*first, *(r for r in took if r not in first)]  # a re-plan keeps what was written as carried
            skip |= set(left)  # ... and leaves what it still owns to its next carry
            rels += [old.rel, *(pc.place(view.spec, old.rel, status)[1]
                                if status in pc.CLOSED and view.spec.get("status_folders") else [])]
            print(f"{old.module} {old.id or old.name}: pending → {status} ({note})")
            if status == "superseded":
                closed.append((old, note))
        if not failed:
            break
        for old in failed:
            carry.remove(old)
            skip |= set(pm.batch_of(old))
        carry = [p for p in carry if p.rel not in done]
        batch, credit, n_carried = plan()
    print(f"{'rewrote' if same else 'wrote'} {rel}: {len(batch)} {noun} ({n_carried} carried, {len(eligible)} eligible)"
          + (f", issue #{issue}" if issue else ", no issue"))
    rels.append(rel)
    for old, note in closed:
        olds = pi.issues_of(old.meta)
        if olds and not args.no_issue:
            try:
                pi.gh(str(view.spec["repo"]), "issue", "close", str(olds[0]), "--comment",
                      f"Superseded by {sid}" + (f" (#{issue})" if issue else "") + f": `{rel}`; {note}")
            except (OSError, subprocess.SubprocessError) as e:
                print(f"#{olds[0]} NOT closed ({type(e).__name__}); close it yourself", file=sys.stderr)
    if not args.no_commit:  # a new file: a pathspec commit needs it in the index (this file only, never add -A)
        subprocess.run(["git", "-C", str(view.spec["repo"]), "add", "--", rel], capture_output=True, timeout=20)
    commit_change(view, ["ops"], rels, commit_msg.format(n=len(batch)), args.no_commit)
    return 0


def cmd_proof_sweep(view: View, args: argparse.Namespace) -> int:
    """CC29 Do 4: write today's ``Ops-PS<yyyymmdd>-Proof-Sweep.md`` + its issue; CC129: a batch of at most 15
    free-hand proofs, oldest first, an unfinished sweep's unreached refs first (``write_sweep``)."""
    import prompt_morning as pm

    date = args.date or pm.day_of(view.now)
    sid = pm.sweep_id(date)
    eligible = [r["ref"] for r in pm.eligible_rows(pm.sweep_rows(view))]
    return write_sweep(
        view, args, date=date, is_kind=pm.is_sweep, rel_new=pm.sweep_rel(view, date), sid=sid, eligible=eligible,
        build=lambda issue, batch, carried: pm.build_sweep(view, date, issue, batch, carried), noun="free-hand proofs",
        issue_title=f"[Ops] {sid}: morning proof sweep {date}",
        issue_body="Generated prompt `{rel}` (CC29, CC129): " + f"a batch of at most {pm.BATCH_MAX} of the "
                   f"{len(eligible)} free-hand proofs owed, oldest first.",
        commit_msg=f"docs(prompts): ops {sid} proof sweep for {date} ({{n}} prompts)")


def cmd_land_sweep(view: View, args: argparse.Namespace) -> int:
    """CC55 Do 4: write today's ``Ops-LS<yyyymmdd>-Land-Sweep.md`` (every stalled landing: salvage, rebase, needs
    owner) + its issue, by ``write_sweep``'s rules (the proof sweep's)."""
    import prompt_landsweep as pls
    import prompt_morning as pm

    date = args.date or pm.day_of(view.now)
    sid = pls.land_id(date)
    rows = pls.land_rows(salvage_rows(view))
    by_ref = {ref_of(p): p for p in view.prompts}
    asks = {ref: ask for ref, ask in ((r["ref"], owner_ask(by_ref[r["ref"]])) for r in rows if r["ref"] in by_ref) if ask}
    return write_sweep(
        view, args, date=date, is_kind=pls.is_land, rel_new=pls.land_rel(view, date), sid=sid,
        eligible=[r["ref"] for r in rows],
        build=lambda issue, batch, carried: pls.build_land(view, rows, date, issue, asks, batch, carried),
        noun="stalled landings", issue_title=f"[Ops] {sid}: land sweep {date}",
        issue_body="Generated prompt `{rel}` (CC55, CC129): " + f"a batch of at most {pm.BATCH_MAX} of the "
                   f"{len(rows)} stalled landings, salvage first.",
        commit_msg=f"docs(prompts): ops {sid} land sweep for {date} ({{n}} landings)")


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
    if args.write and apply_no_unit(view, False, False):  # CC55 Do 1: before the night closes what it proves
        view = View(view.cfg, view.now)
    old = [it for it in needs_you(view) if it.get("escalated")]  # CC37 Do 2
    closes = pm.night_closes(view, night_date, night, holder=lambda p: pc.live_holder(p.meta, view.live, own_sid()))
    if args.dry_run:  # CC46: what the night would close, and what it keeps, with why; writes nothing
        print(f"Night {night_date} closes (dry run):")
        print("\n".join("  " + x[2:].replace("would close", "WOULD CLOSE").replace("keeps", "KEEP", 1)
                        for x in pm.night_close_lines(closes)) or "  none")
        print("Issues of closed prompts (dry run):")
        return issue_tidy(view, dry_run=True)
    done: dict[str, str] = {}
    if args.write:  # CC46 Do 4 (owner 11-16: auto): the night closes the fixes it proves, through `set` itself
        for r in (r for r in closes if r["close"]):
            rc = main(r["args"])
            done[r["ref"]] = "closed" if rc == 0 else f"close FAILED (rc {rc}; see the morning log)"
        issue_tidy(view, dry_run=False)
    text = pm.build_report(view, date, top, night, fix_lines(view, night_date) + pm.night_close_lines(closes, done),
                           request_rows(view), old)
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
    session's worktree stays) and leftover night sandbox copies; close stale deploy requests; CC46: close the open
    issue of each done, skipped or superseded prompt. Every KEEP says why."""
    import prompt_cleanup as pcl

    sort_args = argparse.Namespace(dry_run=args.dry_run, no_commit=args.no_commit)
    cmd_sort(view, sort_args)
    if not args.dry_run:  # the sort may have moved files: read them where they are now
        view = View(view.cfg, view.now)
    if apply_no_unit(view, args.dry_run, args.no_commit):  # CC55 Do 1
        view = View(view.cfg, view.now)
    repos = [str(view.spec["repo"])] + [str(r["path"]) for r in view.spec.get("repos") or [] if r.get("path")]
    live = view.live
    live_paths = {str(s.get(k)).rstrip("/") for s in view.sessions if str(s.get("session_id")) in live
                  for k in ("worktree", "last_cwd") if s.get(k)}
    rows = pcl.tidy_plan(repos, live_paths, pcl.prompt_refs(view.prompts),
                         sbx_root=str(view.spec.get("sbx_root") or pcl.SBX_ROOT), night_lock=NIGHT_LOCK)
    for r in rows:
        if r["action"] == "keep" or args.dry_run:
            verb = "KEEP  " if r["action"] == "keep" else "WOULD REMOVE"
            print(f"{verb} {r['kind']} {r['path']}" + (f" ({r['branch']})" if r.get("branch") else "") + f": {r['why']}")
    sbx_root = str(view.spec.get("sbx_root") or pcl.SBX_ROOT)
    for r in stale_sbx_reservations(sbx_root):  # CC41 Do 4: a day old, no copy
        print(f"{'WOULD REMOVE' if args.dry_run else 'REMOVE'} sbx reservation {r.name}: over a day old, no copy")
        if not args.dry_run:
            with contextlib.suppress(OSError):
                r.rmdir()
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
    for c in stale_claims(view):  # CC43 Do 6: report only, in a dry run and a real one
        where = (f"{c['worktree']}: {c['edits']} uncommitted edit{'s' if c['edits'] != 1 else ''}"
                 if c["worktree"] and c["edits"] is not None else c["worktree"] or "no worktree")
        print(f"STALE CLAIM {c['ref']}: holder {c['sid8']} ended {age(c['ended_s'])} ago · {where} "
              f"→ {c['claim']}")
    print(("Issues of closed prompts (dry run):" if args.dry_run else "Issues of closed prompts:"))  # CC46 Do 6
    issue_tidy(view, dry_run=args.dry_run)
    return 0


NIGHT_LOCK = "/run/lock/neurogen-nightly.lock"


def salvage_rows(view: View, module: str | None = None) -> list[dict[str, Any]]:
    """CC51 Do 2: one row per stalled prompt (running with its session gone, or on-branch 3 d+ with none) and one per
    parked tree of the disk report (CC33b names its owning prompt) not already under a stalled prompt, each with its
    bucket, age, size and suggested outcome (``prompt_salvage``). Reads only."""
    import prompt_salvage as ps

    main = str(view.spec.get("main_branch") or "main")
    root = str(view.spec["repo"])
    rep = disk_report(view) or {}
    sizes = {str(r.get("path") or "").rstrip("/"): r.get("size") for r in rep.get("kept") or []
             if r.get("kind") == "worktree"}
    trees = {wt["path"].rstrip("/"): (repo, wt) for repo, wts, _refs in _repo_trees(view) for wt in wts
             if not wt.get("main")}
    repos = [repo for repo, _wts, _refs in _repo_trees(view)]

    def judge(repo: str, wt: dict[str, Any], status: str, ask: str) -> dict[str, Any]:
        path = (wt.get("path") or "").rstrip("/") or None
        t = {"path": path, "branch": wt.get("branch"), "repo": repo, "size": sizes.get(path or "")}
        t.update(ps.tree_bucket(repo, wt, main, view.now))
        t["outcome"] = ps.suggest(t["bucket"], status, ask)
        return t

    def wanted(p: pc.Prompt | None) -> bool:
        return not module or bool(p and p.module.lower() == module.lower())

    stalled = [(p, "running") for m in view.modules for p in m["stalled"]]
    stalled += [(p, "on-branch") for _mod, p, _tip, _age in stale_branches(view)]
    stalled += [(p, "running") for m in view.modules for p, _w in m["waiting"]]  # CC122
    waits = owner_waits(view)
    rows, seen = [], set()
    for p, kind in stalled:
        if not wanted(p):
            continue
        status, ask = str(p.meta.get("status") or p.status), owner_ask(p)
        rec = next((str(r["worktree"]) for r in view.runs_of(p) if r.get("worktree")), None)
        held = [w for w in prompt_work(view, p, rec) if w["ahead"] is None or w["edits"] is None or w["ahead"] or w["edits"]]
        found = []
        for w in held:
            if w["path"]:
                repo, wt = trees.get(w["path"].rstrip("/"), (w["repo"], {"path": w["path"], "head": ""}))
                found.append(judge(repo, wt, status, ask))
            else:
                found.append(judge(w["repo"], {"path": None, "head": w["name"], "branch": w["name"]}, status, ask))
        tip = (pc.commits_of(p.meta) or [None])[-1]
        if not found and tip:  # no tree or branch left (or it worked in the live tree): judge its recorded tip
            repo = next((r for r in repos if _has_commit(r, tip)), None)
            found = [judge(repo, {"path": None, "head": tip, "branch": None}, status, ask)] if repo else [
                {"path": None, "branch": None, "bucket": "unknown", "outcome": "needs owner", "size": None}]
        lead = min(found, key=lambda t: ps.OUTCOMES.index(t["outcome"])) if found else None
        since = _since(p)
        known = [t["size"] for t in found if t.get("size") and t["path"] not in seen]  # a shared tree counts once
        seen.update(t["path"] for t in found if t["path"])
        row = {"kind": kind, "ref": ref_of(p), "module": p.module, "prompt": os.path.join(root, p.rel),
               "status": status, "trees": found, "bucket": lead["bucket"] if lead else "none",
               "outcome": lead["outcome"] if lead else ps.suggest("none", status, ask),
               "age_days": None if since is None else int((view.now - since) // 86400),
               "size": sum(known) if known else None}
        row["next"] = ps.next_step(row)
        wait = waits.get(p.rel) if kind == "running" else None
        if wait:  # CC122: its session resumes on the owner's answer; releasing the claim would start a second one
            row.update(outcome="needs owner", waits=wait,
                       next=f"{wait['text']}: its session resumes on the answer; do not release the claim")
        rows.append(row)
    by_rel = {p.rel: p for p in view.prompts}
    groups, _total = parked_disk(rep)
    for rel, kept in groups:
        p = by_rel.get(str(rel)) if rel else None
        if not wanted(p):
            continue
        for k in kept:
            path = str(k.get("path") or "").rstrip("/")
            if path in seen or path not in trees or not os.path.isdir(path):
                continue  # under its stalled prompt already, or gone since the report
            repo, wt = trees[path]
            status = str(p.meta.get("status") or p.status) if p else ""
            t = judge(repo, wt, status, owner_ask(p) if p else "")
            seen.add(path)
            row = {"kind": "tree", "ref": ref_of(p) if p else None, "module": p.module if p else None,
                   "prompt": os.path.join(root, p.rel) if p else None, "status": status, **t}
            row["next"] = ps.next_step(row)
            rows.append(row)
    rows.sort(key=lambda r: (ps.OUTCOMES.index(r["outcome"]), -(r.get("age_days") or 0)))
    return rows


def _has_commit(repo: str, sha: str) -> bool:
    import prompt_cleanup as pcl

    return pcl.git(repo, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def cmd_salvage(view: View, args: argparse.Namespace) -> int:
    """CC51 Do 2: the salvage list, report only (``prompt_salvage`` words it). Never checks out, merges or writes."""
    import prompt_salvage as ps

    rows = salvage_rows(view, args.module)
    if args.json:
        print(json.dumps({"rows": rows, "totals": ps.totals(rows)}, indent=1, default=str))
    else:
        print(ps.render(rows))
    return 0


# --- owner holds and deploy requests (CC10) ------------------------------------------------------------------


def cmd_hold(view: View, args: argparse.Namespace) -> int:
    """``hold``: write ``hold: {owner, by, at}``; ``unhold``: remove it. A status commit either way; the prompt's
    deploy requests follow (open/answered → held, held → open)."""
    import prompt_quote as pqt
    import prompt_ready as pr
    import prompt_requests as pq

    holding = args.cmd == "hold"
    quote = (args.owner or "").strip()
    if not quote:
        print(f'{args.cmd} needs --owner "<the owner\'s words>": it quotes the owner in this session, never a peer\'s '
              "message", file=sys.stderr)
        return 2
    if not pqt.check(quote, args.cmd):  # CC42 Do 4: the words must be in this session's own owner messages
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
    said = f'{ref} held by the owner ("{quote}"): deploy-ready and deploy-run skip it' if holding \
        else f'{ref} unheld by the owner ("{quote}"): it can ship again'
    for sid in dict.fromkeys([str(p.meta.get("session_id") or ""), *(str(r.get("session") or "") for r in moved)]):
        notify(sid, "hold", said, ref=ref)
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
    with signals_held():  # CC35 Do 2: the queued row first, the verify gap and the page after
        row = pq.add(f"{p.module}/{p.id or p.name}", args.note, me, view.now,
                     verify=args.verify, proof_cost=args.proof_cost, kind=args.kind)
        quote = pr.hold_quote(p.meta)
        if quote is not None:
            row = pq.update(lambda r: r["id"] == row["id"], {"state": "held"})[0]
        print(f"written: request {row['id']} {row['prompt']} {row['state']}", flush=True)
        tail_start(f"request {row['id']}", None)
    print(f"request {row['id']}: {row['prompt']} ({p.status}) {row['state']} · {request_facts(row)}"
          + (f'; held by the owner ("{quote}")' if quote is not None else ""))
    # CC40 Do 5: no recipient session: /cc lists the queue, and deploy-ready --answer writes the verdict to your inbox
    print("queued: the owner reads /cc; send nothing (the verdict comes to this session's inbox)"
          + ("; a follow-up: `set … deployed` never closes it, `requests --close <id> --owner … --proof …` does"
             if args.kind == "follow-up" else ""))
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
        return close_request(view, args.close, args.owner, args.proof)
    if args.reopen:
        return reopen_request(args.reopen)
    import prompt_run as prun

    stale = stale_requests(view)
    rows = [r for r in pq.load() if args.all or r.get("state") not in pq.REQUEST_CLOSED]
    asks = pq.desk_asks(prun.last_deploy())  # CC75: Request deploy presses since the last deploy (notes, not requests)
    if args.json:
        print(json.dumps({"now": _iso(view.now), "requests": [{**r, "stale": r["id"] in stale} for r in rows],
                          "desk_asks": asks}, indent=1, default=str))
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
    if not rows:
        lines.append("  none")
    if asks:
        lines += ["", "From the desk (asks only; a restart needs the owner's OK in a session):"]
        lines += [f"  {pq.desk_ask_line(a)}" for a in asks]
    print(wrap_text("\n".join(lines)))
    return 0


def close_request(view: View, rid: str, owner: str | None, proof: str | None = None) -> int:
    """CC37 Do 3: ``requests --close <id> --owner "<words>"``: one request → done, quoting the owner in this session.
    Never without the words; an unknown id or one already done changes nothing. CC40: a follow-up also needs
    ``--proof "<what proves the step>"``."""
    import prompt_requests as pq

    words = (owner or "").strip()
    if not words:
        print('requests --close needs --owner "<the owner\'s words>": a request closes only on the owner\'s words '
              "in this session, never a peer's message", file=sys.stderr)
        return 2
    import prompt_quote as pqt

    if not pqt.check(words, "requests --close"):  # CC42 Do 4
        return 2
    row = next((r for r in pq.load() if r["id"] == rid), None)
    if row is None or row.get("state") in pq.REQUEST_CLOSED:
        print(f"request {rid}: " + ("no such request" if row is None else "already done"), file=sys.stderr)
        return 2
    step_proof = (proof or "").strip()
    if is_follow_up(row) and not step_proof:
        print(f'request {rid} is a follow-up ({row.get("note") or "a hand step"}): --close needs --proof "<what proves '
              'the step>"', file=sys.stderr)
        return 2
    pq.update(lambda r: r["id"] == rid and r.get("state") not in pq.REQUEST_CLOSED,
              {"state": "done", "deploy": "closed by owner", "owner": words, "done_at": _iso(time.time()),
               **({"proof": step_proof} if step_proof else {})})
    print(f"written: request {rid} ({row.get('prompt')}) {row.get('state')} → done, closed by the owner (\"{words}\")")
    return 0


def reopen_request(rid: str) -> int:
    """CC40 Do 7: ``requests --reopen <id>``: a done request → open again (its close is kept as ``reopened_from``)."""
    import prompt_requests as pq

    row = next((r for r in pq.load() if r["id"] == rid), None)
    if row is None or row.get("state") not in pq.REQUEST_CLOSED:
        print(f"request {rid}: " + ("no such request" if row is None else f"is {row.get('state')}, not done"),
              file=sys.stderr)
        return 2
    was = {k: row.get(k) for k in ("deploy", "done_at", "owner", "proof") if row.get(k)}
    pq.update(lambda r: r["id"] == rid, {"state": "open", "deploy": None, "done_at": None, "reopened_from": was,
                                         "reopened_at": _iso(time.time())})
    print(f"written: request {rid} ({row.get('prompt')}) done → open")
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
    done = pq.update(lambda r: r.get("prompt") in refs and r.get("state") not in pq.REQUEST_CLOSED and not is_follow_up(r),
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
    ap.add_argument("--host", choices=("laptop",), help=argparse.SUPPRESS)  # CC111: set by cc_remote.py only
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("heartbeat", help="CC111 (laptop): send this laptop's live sessions to the server now")
    view = sub.add_parser("view", help="(default) show the prompts")
    for parser in (ap, view):
        parser.add_argument("--module", help="one module's prompts")
        parser.add_argument("--all", action="store_true", help="every prompt of every module, incl. skipped")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--prompts", action="store_true", help="with --json: every prompt with its frontmatter")
        parser.add_argument("--board", action="store_true", help="regenerate the module README tables and the board")
        parser.add_argument("--html", action="store_true", help="write the HTML dashboard and print its path")
        parser.add_argument("--full", action="store_true", help="every section, as before CC39 (landing + work)")
    sub.add_parser("work", help="session work: stalled, next up, proofs owed, parked (CC39; /cc work)")
    s = sub.add_parser("set", help="set a prompt's status",
                       usage="%(prog)s <module/ID|ID|file|path> <status> [options]  "
                             "(e.g. set ops/CC35 on-main --commit SHA --tests DIR; set ops/CC35 running --progress 3/6 text)")
    s.add_argument("ref", help="ID, module/ID, file name or path")
    s.add_argument("status", choices=pc.STATUSES)
    s.add_argument("--commit", action="append", help="a sha (repeatable: every one is appended)")
    s.add_argument("--deployed")
    s.add_argument("--proof", help="what proves it live (writes `proof:`)")
    s.add_argument("--proof-cmd", dest="proof_cmd", metavar="CMD",
                   help="CC47: the free probe that proves it (writes `proof_cmd:`): argv only, a script under "
                        "tests/browser/ or tests/live_probes/; deploy-run runs it after the restart and sets done on a pass")
    s.add_argument("--proof-account", dest="proof_account", metavar="IDS",
                   help="CC47: the probe account(s) whose cookie the proof_cmd reads on stdin (318 320 321 322 323)")
    note_group = s.add_mutually_exclusive_group()
    note_group.add_argument("--notes", metavar="TEXT", help="append `YYYY-MM-DD: TEXT` to the notes (CC41: was a replace)")
    note_group.add_argument("--add-note", dest="add_note", metavar="TEXT", help="the same as --notes (CC34; kept)")
    note_group.add_argument("--replace-notes", dest="replace_notes", metavar="TEXT",
                            help="REPLACE the notes (the old ones are printed in full first)")
    s.add_argument("--expect-status", dest="expect_status", choices=pc.STATUSES,
                   help="refuse unless the prompt is still this status (CC34: decided on an older read)")
    s.add_argument("--force", metavar="WHY", help="allow a backward move along pending < running < on-branch < on-main < "
                   "deployed < done (not running → pending), out of superseded, or a change to a prompt another live "
                   "session holds (CC41); WHY goes into notes (and the holder's inbox)")
    verdict = s.add_mutually_exclusive_group()
    verdict.add_argument("--tests", metavar="FILE|DIR|TEXT",
                         help="a run_tests.py results .txt or --out .json (its SUMMARY must say OK), affected_tests' "
                              "DIR/results.json, a directory holding them (results.json, else the newest), or a verdict")
    verdict.add_argument("--no-tests", dest="no_tests", metavar="WHY", help="a landing with nothing to test (docs, config)")
    s.add_argument("--tested", metavar="SHA", help="with --tests: the commit tested (default: --commit, else its last commit)")
    red = s.add_mutually_exclusive_group()
    red.add_argument("--red", metavar="FILE", help="CC52: a run_tests.py --out .json of the branch's test files on the "
                     "merge base, one failing (BROKEN counts); owed by an app-repo prompt set on-main")
    red.add_argument("--no-red", dest="no_red", metavar="WHY", help="CC52: no fail-first proof (a refactor, config, docs)")
    s.add_argument("--progress", nargs="+", metavar="N[/M] [text]",
                   help="how far a running prompt is, e.g. --progress 3/6 text (the words after it are its text); "
                        "M defaults to its ## Do items")
    s.add_argument("--cursor", metavar="REF",
                   help="CC129, on a proof or land sweep: REF (one of its batch:) has its outcome written; appends it "
                        "to cursor: and sets progress: n/batch (refused for a ref outside the batch)")
    s.add_argument("--proof-class", dest="proof_class", metavar="CLASS",
                   help="CC129: write proof_class: (free-cmd, free-hand, paid, owner, event), e.g. a sweep's "
                        "\"needs a paid proof\" outcome")
    s.add_argument("--needs-owner", dest="needs_owner")
    s.add_argument("--clear", action="append", metavar="KEY", help="remove a frontmatter key (repeatable)")
    s.add_argument("--no-commit", action="store_true")
    s.add_argument("--comment", action="store_true", help="post one progress comment (status + commit) to its issue")
    s.add_argument("--close", action="store_true", help="close its issue with that comment (done/skipped/superseded)")
    s.add_argument("--no-comment", action="store_true",
                   help="don't post the automatic issue comment (on-main, deployed and done post one each, CC29)")
    s.add_argument("--no-deploy", dest="no_deploy", metavar="WHY",
                   help="done without deployed: docs or tooling no unit runs (writes `deployed: none: WHY`)")
    s.add_argument("--carry", metavar="OWNER_ITEM",
                   help="CC46, with done and --proof \"<the proven part>\": close what is proven and carry the owner-only "
                        "item to its own Owner to-do prompt (Ops/Pending/Ops-OT-<module>-<ID>.md, blocked, + issue); "
                        "the parent's issue closes with a link to it")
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
    pk.add_argument("--owner", metavar="QUOTE", help="with --archive: the owner's words for it in this session (CC42)")
    sub.add_parser("next-cache", help="CC56: rewrite <tracker>/next.json (the status line's next: segment) and push "
                                      "each new owner change once (cron every 10 min, deploy windows, the night)")
    sub.add_parser("where", help="CC57: the config file in use, the project repo and its prompts folder")
    wa = sub.add_parser("watch", help="CC138: what a session is doing now (its feed: last 20 steps, scrubbed); read-only")
    wa.add_argument("target", help="the session id (4+ chars of it) or the prompt it holds (module/ID or ID)")
    wa.add_argument("--follow", action="store_true", help="reprint when the feed changes (Ctrl-C ends)")
    dr_ = sub.add_parser("doctor", help="CC57: check the install (tools, config, settings, hooks, Command Center); "
                                        "PASS/WARN/FAIL, each problem with its fix")
    dr_.add_argument("--json", action="store_true")
    dr_.add_argument("--online", action="store_true", help="also check GitHub (`issues`)")
    sub.add_parser("slots", help="CCLOAD: slot holders and waiters, load, memory pressure, swap (slots.py status)")
    ak = sub.add_parser("ask", help="CC59: record what this session needs from the owner (plan, question, cost, "
                                    "review), then end the turn")
    ak.add_argument("kind", choices=["plan", "question", "cost", "review"])
    ak.add_argument("--text", help="the ask in words")
    ak.add_argument("--file", help="a file that holds it (a plan, a proof report)")
    ak.add_argument("--cost", type=float, help="credits it would spend (required for cost)")
    aks = sub.add_parser("asks", help="CC59: the asks background sessions recorded, oldest first")
    aks.add_argument("--open", action="store_true", help="only the unanswered ones")
    aks.add_argument("--json", action="store_true")
    aks.add_argument("--close-finished", action="store_true",
                     help="CC123: close the conductor's and plan cards on done/deployed/superseded/skipped prompts, "
                          "and stop the background sessions on them (CC124)")
    aks.add_argument("--dry-run", action="store_true", help="with --close-finished: list them, change nothing")
    for name, words in (("accept", "let the conductor start a prompt a session filed"),
                        ("drop", "set a filed prompt skipped (the file stays)"),
                        ("merge", "set a filed prompt superseded by an open one")):
        fl = sub.add_parser(name, help=f"CC78, the owner's answer: {words}")
        fl.add_argument("ref", help="the filed prompt (module/ID, file name or path)")
        if name == "merge":
            fl.add_argument("--into", required=True, help="the open prompt that takes it over")
    cnd = sub.add_parser("conduct", help="CC60: one conductor tick (start next prompts in background sessions, "
                                         "resume answered asks, flag stalls); on|off = the kill switch")
    cnd.add_argument("switch", nargs="?", choices=["on", "off", "add", "remove", "close", "auto-start", "auto-approve",
                                                   "adopt", "builder-host"],
                     help="on|off: the kill switch; add|remove <ref>: the queue (prompts.conduct.only, CC64); "
                          "close: start nothing (CC66); auto-start on|off: off = only what you queued starts (CC84); "
                          "auto-approve on|off: plans inside the rails (CC77); auto-approve hold "
                          "migration|restart-deploy|paid on|off: one switchable rail (CC142); "
                          "adopt <ref>: the next tick takes over an on-branch prompt with no live holder (CC70); "
                          "builder-host server|laptop --owner: who starts prompts (CC115)")
    cnd.add_argument("ref", nargs="?", help="add|remove|adopt: the prompt (module/ID, file name or path); "
                                            "auto-start|auto-approve: on or off (auto-approve: or hold); "
                                            "builder-host: server or laptop")
    cnd.add_argument("more", nargs="*", metavar="REASON ON|OFF",
                     help="auto-approve hold: migration, restart-deploy or paid, then on or off (CC142)")
    cnd.add_argument("--owner", metavar="WORDS", help="builder-host: the owner's words, quoted (checked like hold's)")
    cnd.add_argument("--open", action="store_true",
                     help="remove: empty the queue (= anything in cc next); without it the last remove closes it")
    cnd.add_argument("--queue", action="store_true", help="print the queue and exit")
    cnd.add_argument("--dry-run", action="store_true", help="print every action, run none")
    cnd.add_argument("--presses-only", dest="presses_only", action="store_true",
                     help="CC140: apply the desk's inbox now and resume what it answered; launch nothing "
                          "(cc-desk-presses.path runs it)")
    cnd.add_argument("--mem-floor", dest="mem_floor", type=float, metavar="GB",
                     help="CC68, with --dry-run only: decide as if prompts.conduct.mem_floor_gb were GB")
    cnd.add_argument("--json", action="store_true")
    pk = sub.add_parser("conduct-pick", help="CC115: with builder_host laptop, hold the next N prompts for the laptop "
                                             '(prints {"picks": [{ref, path, title}]})')
    pk.add_argument("--slots", type=int, required=True, help="how many (1-8): the laptop's free slots")
    pk.add_argument("--dry-run", action="store_true", help="CC116: print the picks, hold nothing")
    adp = sub.add_parser("adopt", help="CC65: hand a hand session whose terminal is gone to the conductor "
                                       "(claude --bg --resume; its asks reach the Approval Desk)")
    adp.add_argument("sid", help="the session id or a prefix of it (4+ characters)")
    adp.add_argument("--force", metavar="WORDS", help="the owner's words that its terminal is gone (checked like "
                                                     "--owner-ok): stop a running process whose SSH link looks alive")
    adp.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    sx = sub.add_parser("sbx-path", help="the next /var/tmp/sbx-<module>-<ID>-<n> for a frozen sandbox copy of your prompt")
    sx.add_argument("ref", nargs="?", help="module/ID (default: the prompt this session holds)")
    sx.add_argument("--session", help="the session id (default: this session)")
    c = sub.add_parser("claim", help="attach a live session to a prompt (running + session_id; arms its Stop gate)",
                       usage="%(prog)s <module/ID|path> [--session SID | --laptop laptop/<name> | --release] "
                             "[--no-commit]")
    c.add_argument("ref", help="ID, module/ID, file name or path")
    c.add_argument("--session", help="the session id or a unique prefix (default: this session, CC35)")
    c.add_argument("--force", metavar="WHY", help="take it from a live holder (CC41); WHY goes into notes and its inbox")
    c.add_argument("--laptop", metavar="BRANCH", help="CC108: hold a pending prompt for laptop hand work on "
                                                     "laptop/<name> (no session; status stays pending)")
    c.add_argument("--release", action="store_true", help="CC108: remove a laptop hold (back to plain pending)")
    c.add_argument("--no-commit", action="store_true")
    ab = sub.add_parser("adopt-branch", help="CC108: a laptop-held prompt's pushed laptop/<name> branch into a server "
                                             "worktree, the prompt running under this session")
    ab.add_argument("ref", help="ID, module/ID, file name or path")
    ab.add_argument("--repo", help="the repo the branch is in (default: prompts.repo; a prompts.repos path allowed)")
    ab.add_argument("--no-commit", action="store_true")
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
        if name == "inbox":  # CC40 Do 4
            pl.add_argument("--mine", action="store_true", help="this session's own messages (the commands' Tell: lines)")
        if name == "proofs":  # CC37 Do 4
            pl.add_argument("--legacy", action="store_true", help="only the prompts deployed before proofs were tracked")
            pl.add_argument("--close", action="store_true", help="with --legacy: set each done; needs --owner-ok")
            pl.add_argument("--owner-ok", dest="owner_ok", metavar="WORDS", help="the owner's words in this session")
            pl.add_argument("--no-commit", action="store_true")
            pl.add_argument("--carry-candidates", dest="carry_candidates", action="store_true",
                            help="CC46: deployed prompts with a recorded proof and an owner item, each with its "
                                 "`set … done --carry` line (a session reviews each; nothing is carried here)")
            pl.add_argument("--run", nargs="?", const="", default=None, metavar="REF",
                            help="CC47: run the owed proof_cmds now (one prompt's with REF), same lock and guards as "
                                 "deploy-run; a pass sets done --close")
    fw = sub.add_parser("flow", help="CC46: each open prompt in one stage (building, landing, waits deploy, proving, "
                                     "owner to-do, ready to close), with counts, oldest ages and who acts next (reads only)")
    fw.add_argument("--module")
    fw.add_argument("--all", action="store_true", help="every prompt in each stage (default: the 5 oldest)")
    fw.add_argument("--json", action="store_true")
    nx = sub.add_parser("next", help="pending prompts that can start now (deps done, no run-last, no overlap)",
                        usage="%(prog)s [module] [--module M] [--parallel] [--json]")
    nx.add_argument("module_pos", nargs="?", metavar="module", help="one module's prompts (as --module)")
    nx.add_argument("--module", help="one module's prompts")
    nx.add_argument("--parallel", action="store_true", help="every startable prompt, not just the first per module")
    nx.add_argument("--json", action="store_true")
    st = sub.add_parser("status", help="CC48: each project's progress: running now, run next, can also start, held "
                                       "back and why, waiting on deploy/proof/owner (reads only)",
                        usage="%(prog)s [module] [--module M] [--json]")
    st.add_argument("module_pos", nargs="?", metavar="module", help="one project in full (as --module)")
    st.add_argument("--module", help="one project in full")
    st.add_argument("--json", action="store_true")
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
    ls = sub.add_parser("land-sweep", help="write today's generated land-sweep prompt (every stalled landing: salvage, "
                                           "rebase, needs owner) + its issue (CC55)")
    ls.add_argument("--date", help="YYYY-MM-DD (default today)")
    ls.add_argument("--dry-run", action="store_true", help="print the prompt, write nothing")
    ls.add_argument("--no-issue", action="store_true", help="create no GitHub issue")
    ls.add_argument("--no-commit", action="store_true")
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
    sv = sub.add_parser("salvage", help="CC51: each stalled prompt and parked tree with its bucket (merged, ready, "
                                        "conflicting, uncommitted, stale), age, size and suggested outcome (reads only)")
    sv.add_argument("--module", help="only this module's prompts")
    sv.add_argument("--json", action="store_true")
    mo = sub.add_parser("morning", help="the morning report (prints; --write saves reports/morning/<date>.md)")
    mo.add_argument("--date", help="YYYY-MM-DD (default today)")
    mo.add_argument("--write", action="store_true")
    mo.add_argument("--summary", action="store_true", help="the session-start text instead")
    mo.add_argument("--dry-run", dest="dry_run", action="store_true",
                    help="CC46: what --write would close (night-proven fixes, issues of closed prompts); writes nothing")
    pr = sub.add_parser("priority", help="the desk's start order: `set <pattern>...` (ops/CC*, crm), `clear`, or show")
    pr.add_argument("action", nargs="?", choices=["show", "set", "clear"], default="show")
    pr.add_argument("patterns", nargs="*", help="set: module/ID globs or module names, first = starts first")
    ho = sub.add_parser("hold", help="the owner holds a prompt: deploy-ready WAITs on it, deploy-run refuses it")
    ho.add_argument("ref", help="module/ID, ID or file name")
    ho.add_argument("--owner", required=True, metavar="QUOTE", help="the owner's words, quoted from this session")
    ho.add_argument("--no-commit", action="store_true")
    uh = sub.add_parser("unhold", help="remove the owner's hold (only on the owner's word)")
    uh.add_argument("ref", help="module/ID, ID or file name")
    uh.add_argument("--owner", required=True, metavar="QUOTE", help="the owner's words, quoted from this session (CC42)")
    uh.add_argument("--no-commit", action="store_true")
    rq = sub.add_parser("request", help="queue a deploy request for a prompt (CC40: no recipient; the verdict comes to your inbox)")
    rq.add_argument("ref", help="module/ID, ID or file name")
    rq.add_argument("--note", help="what you need (units, timing)")
    rq.add_argument("--verify", required=True, choices=("PASS", "none", "diff-only"),
                    help="/verify on what ships: PASS, none, or diff-only (CC20)")
    rq.add_argument("--proof-cost", required=True, type=_credits, metavar="CREDITS",
                    help="this deploy's live proof, in credits (0 allowed; a separate build or run needs its own "
                         "owner OK, so it is not this cost) (CC20, CC36)")
    rq.add_argument("--kind", choices=("deploy", "follow-up"), default="deploy",
                    help="follow-up: an ops step deploy-run cannot do (a unit install); `set` never closes it (CC40)")
    rs = sub.add_parser("requests", help="the deploy requests: open, answered, held (--all: done too)")
    rs.add_argument("--all", action="store_true")
    rs.add_argument("--json", action="store_true")
    rs.add_argument("--close-stale", action="store_true",
                    help="close every open/answered request whose prompt is deployed or done (state done, deploy: by status)")
    rs.add_argument("--close", metavar="ID", help="close this one request (state done); needs --owner (CC37)")
    rs.add_argument("--owner", metavar="WORDS", help="with --close: the owner's words in this session (CC37)")
    rs.add_argument("--proof", metavar="TEXT", help="with --close on a follow-up: what proves the step (CC40)")
    rs.add_argument("--reopen", metavar="ID", help="a done request → open again (CC40)")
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


# CC110: what runs on the server only (a laptop's marker refuses them; docs/command-center.md › Host role)
SERVER_ONLY = ("deploy-run", "deploy-ready", "deploy-check", "next-cache", "hold", "unhold",
               "adopt-branch")  # CC108: it makes a server worktree


def _host_refusal(args: argparse.Namespace) -> str | None:
    if args.cmd in SERVER_ONLY:
        return host_role.refusal(args.cmd)
    if args.cmd == "proofs" and getattr(args, "run", None) is not None:
        return host_role.refusal("proofs --run")
    return None


def _main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    refused = _host_refusal(args)
    if refused:  # CC110: before anything is read or written
        print(refused, file=sys.stderr)
        return host_role.REFUSED_RC
    if args.host and os.environ.get("CC_REMOTE_GATEWAY") != "1":
        print("--host is set by the laptop gateway only (scripts/cc_remote.py)", file=sys.stderr)
        return 2
    try:
        laptop = args.cmd == "heartbeat" or (args.cmd or "view") in cc_proxy.FORWARDED and host_role.host_role() == "laptop"
    except ValueError as e:
        print(f"host: {e}", file=sys.stderr)
        return 2
    if laptop:
        return cc_proxy.main(load_config(), args)  # CC111: the server is the one writer
    now = datetime.fromisoformat(args.now).timestamp() if args.now else time.time()
    if args.cmd == "doctor":  # CC57: before the config is read, so a broken config is diagnosed, not refused
        import cc_doctor

        return cc_doctor.main(args.json, args.online)
    cfg = load_config()
    if not pc.prompts_cfg(cfg):
        print("No prompts config: add a 'prompts' block to the tracker config (see docs/command-center.md).", file=sys.stderr)
        return 2
    if args.cmd == "migrate":
        import prompt_migrate

        return prompt_migrate.main(cfg, args.module, args.dry_run, args.force)
    rc = _dispatch(View(cfg, now, all_sessions=bool(getattr(args, "all", False))), args)
    if refreshes(args):  # CC35: bounded like every tail step; a slow page never holds a write's exit
        tail_step("page", lambda: refresh_html(cfg, now if args.now else time.time()) or True, say_done=False)
        if os.environ.get("CC_NEXT_CACHE") != "0":  # CC56 (the tests set 0: conftest)
            tail_step("next", lambda: refresh_next(cfg, now if args.now else time.time()) or True, say_done=False)
    return rc


# CC19 Do 3: the commands that change what the page shows rewrite it (when ``prompts.html`` is set)
REFRESHING = ("set", "claim", "run", "hold", "unhold", "request", "deploy-check", "deploy-run", "proof-sweep", "land-sweep",
              "night-fixes", "tidy", "accept", "drop", "merge", "adopt-branch")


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


def refresh_next(cfg: dict[str, Any], now: float) -> Path | None:
    """CC56: rewrite ``<tracker>/next.json`` and push each new owner change once (``prompt_next``). A failure says so
    on stderr and never changes the command's exit code (the cache is a view, like the page)."""
    import prompt_next as pn

    try:
        path, sent = pn.refresh(cfg, now)
    except Exception as e:  # noqa: BLE001
        print(f"next.json not rewritten: {e}", file=sys.stderr)
        return None
    for key, where in sent:
        print(f"pushed {key} ({where})", file=sys.stderr)
    return path


def _dispatch(view: View, args: argparse.Namespace) -> int:
    if args.cmd == "next-cache":
        out = refresh_next(view.cfg, view.now)
        print(out if out else "next.json not rewritten (see stderr)")
        return 0 if out else 1
    if args.cmd == "set":
        return cmd_set(view, args)
    if args.cmd == "sort":
        return cmd_sort(view, args)
    if args.cmd == "prompts":
        return cmd_prompts(view, args)
    if args.cmd == "park":
        return cmd_park(view, args)
    if args.cmd == "slots":
        import slots
        print(slots.status_text())
        return 0
    if args.cmd == "sbx-path":
        return cmd_sbx_path(view, args)
    if args.cmd in ("claim", "run"):
        return cmd_claim(view, args)
    if args.cmd == "deploy-check":
        return cmd_deploy_check(view, args)
    if args.cmd == "inbox":
        return cmd_inbox(view, args)
    if args.cmd == "ask":
        return cmd_ask(view, args)
    if args.cmd == "asks":
        return cmd_asks(view, args)
    if args.cmd in ("accept", "drop", "merge"):
        return cmd_filed(view, args)
    if args.cmd == "adopt":
        return cmd_adopt(view, args)
    if args.cmd == "adopt-branch":
        return cmd_adopt_branch(view, args)
    if args.cmd == "conduct":
        return cmd_conduct(view, args)
    if args.cmd == "conduct-pick":
        return cmd_conduct_pick(view, args)
    if args.cmd == "deploy-plan":
        return cmd_deploy_plan(view, args)
    if args.cmd == "deploy-ready":
        return cmd_deploy_ready(view, args)
    if args.cmd == "deploy-run":
        return cmd_deploy_run(view, args)
    if args.cmd == "proofs":
        return cmd_proofs(view, args)
    if args.cmd == "flow":
        return cmd_flow(view, args)
    if args.cmd == "priority":
        return cmd_priority(view, args)
    if args.cmd == "next":
        return cmd_next(view, args)
    if args.cmd == "top":
        return cmd_top(view, args)
    if args.cmd == "status":
        return cmd_status(view, args)
    if args.cmd == "proof-sweep":
        return cmd_proof_sweep(view, args)
    if args.cmd == "land-sweep":
        return cmd_land_sweep(view, args)
    if args.cmd == "morning":
        return cmd_morning(view, args)
    if args.cmd == "night-fixes":
        return cmd_night_fixes(view, args)
    if args.cmd == "salvage":
        return cmd_salvage(view, args)
    if args.cmd == "tidy":
        return cmd_tidy(view, args)
    if args.cmd == "issues":
        return cmd_issues(view, args)
    if args.cmd == "audit":
        return cmd_audit(view, args)
    if args.cmd == "where":
        return cmd_where(view, args)
    if args.cmd == "watch":
        return cmd_watch(view, args)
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
    if args.cmd == "work":
        print(render_terminal(view, "work"))
        return 0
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
    print(render_terminal(view, "full" if getattr(args, "full", False) else "landing"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
