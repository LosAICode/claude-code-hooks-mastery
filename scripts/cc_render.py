"""CC39: every word the command center view prints. ``command_center.view_sections`` builds the rows as data; this
module turns them into the landing (one screen), the ``work`` view (session work), ``--full`` (the pre-CC39
sections), ``--json`` and ``--html``.

It imports no ``command_center`` at module level: ``command_center`` binds itself here at import (``bind``), so the
shared wording it owns for other commands (``request_facts``, ``proof_total``, ``owner_ask`` …) is read from that
module at call time, monkeypatches included.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

import prompt_center as pc

CC: Any = None  # the command_center module, set by ``bind``


def bind(module: Any) -> None:
    global CC
    CC = module


# --- text helpers ------------------------------------------------------------------------------------------------

WIDTH = 120  # CC18: the owner's terminal; CC39: the cap
PIPE_WIDTH = 100  # CC39 Do 9: stdout is no terminal (a Bash tool, a pipe)
LANDING_LINES = 45  # CC39: the bare landing fits one screen; CC45 (owner 11-15): Needs you and run lines may pass it
TOP_MIN = 3  # CC45: Top keeps this many rows (with their run lines) however long Needs you is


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


def _char_cols(ch: str) -> int:
    if unicodedata.combining(ch) or ch in "‍️":
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def cols(text: str) -> int:
    """Display columns: an East-Asian wide or full-width character (🔵, ⏰) takes 2; ANSI escapes take none."""
    return sum(_char_cols(ch) for ch in re.sub(r"\x1b\[[0-9;]*m", "", text))


def clip(text: str, width: int) -> str:
    """``text`` cut to ``width`` display columns, ending in ``…`` when cut (CC39: the landing never wraps)."""
    if cols(text) <= width:
        return text
    out, used = [], 0
    for ch in text:
        w = _char_cols(ch)
        if used + w > width - 1:
            break
        out.append(ch)
        used += w
    return "".join(out).rstrip() + "…"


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


def bar(done: int, total: int, cells: int = 10) -> str:
    """CC18 Do 11: ``[██████░░░░]``, a cell per tenth, rounded half up."""
    full = min(cells, int(done * cells / total + 0.5)) if total else 0
    return "[" + "█" * full + "░" * (cells - full) + "]"


def _isatty() -> bool:
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def width() -> int:
    """CC39 Do 9: the terminal's width capped at 120; 100 when stdout is no terminal."""
    if not _isatty():
        return PIPE_WIDTH
    return max(40, min(WIDTH, shutil.get_terminal_size(fallback=(PIPE_WIDTH, 24)).columns))


def colour_on() -> bool:
    return _isatty() and not os.environ.get("NO_COLOR")


_COLOURS = {"waiting": "36", "blocked": "31", "owner-todo": "33", "held": "31", "decision": "35", "restart plan": "33", "verify": "33",
            "deploy request": "33", "stale request": "33", "memory": "2", "running": "36", "on-main": "34",
            "deployed": "33", "done": "32", "pending": "2", "stalled": "33", "on-branch": "35"}


def paint(line: str, word: str, key: str, on: bool) -> str:
    """``line`` with its first ``word`` in the colour of ``key`` (a kind or status), when colour is on."""
    code = _COLOURS.get(key)
    if not on or not code or not word or word not in line:
        return line
    return line.replace(word, f"\x1b[{code}m{word}\x1b[0m", 1)


def _counted(pairs: list[tuple[int, str, str]]) -> str:
    return " · ".join(f"{n} {one if n == 1 else many}" for n, one, many in pairs if n)


# --- rows → words ------------------------------------------------------------------------------------------------


def module_line(m: dict[str, Any], mod_w: int = 14, who: bool = True) -> str:
    """A module's bar and counts; ``who`` (the pre-CC39 form) names each running prompt and its session."""
    c = m["counts"]
    parts = [f"{bar(m['finished'], m['total'])} {m['finished']}/{m['total']} done"]
    if c.get("on-main"):
        parts.append(f"{c['on-main']} on main (held)")
    if c.get("on-branch"):
        parts.append(f"{c['on-branch']} on branch")
    if m["running"]:
        if who:
            # CC33 Do 7: which prompt each session holds (live 11-13: "8d837ce4, 17m, 8d837ce4, 17m" hid HF14 and HF16)
            names = ", ".join(f"{p.id or p.name}@{r['sid8']} {age(r['age_s'])}" if r else f"{p.id or p.name}@?"
                              for p, r in m["running"])
            sids = [r["sid8"] for _, r in m["running"] if r]
            twice = "".join(f" ⚠ {sid}: {sids.count(sid)} prompts" for sid in dict.fromkeys(sids) if sids.count(sid) > 1)
            parts.append(f"{len(m['running'])} running ({names}){twice}")
        else:
            parts.append(f"{len(m['running'])} running")
    if m.get("active"):
        if who:
            parts.append(f"{len(m['active'])} active (" + ", ".join(f"{r['sid8']}, {age(r['age_s'])}" for _, r in m["active"]) + ")")
        else:
            parts.append(f"{len(m['active'])} active")
    if c.get("pending"):
        parts.append(f"{c['pending']} pending")
    if c.get("blocked"):
        parts.append(f"{c['blocked']} blocked")
    if c.get("stalled"):
        parts.append(f"{c['stalled']} stalled")
    return f"{m['module']:<{mod_w}}" + " · ".join(parts)


def _row(module: str, p: pc.Prompt, tail: str, mod_w: int = 14) -> str:
    return f"  {module:<{mod_w}}{(p.id or ''):<7}{fit(p.title or p.name, 36):<36}  {tail}".rstrip()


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


def doing(r: dict[str, Any]) -> str:
    """What a WAITING session was doing: its last tool without the ``Tool: `` prefix, cut at 60 (CC18 Do 6)."""
    tool = str(r.get("last_tool") or "").strip()
    return fit(re.sub(r"^[\w.-]+:\s+", "", tool), 60) if tool else ""


def model_short(model: str) -> str:
    """``claude-opus-5-5`` → ``opus``; anything else as it is."""
    m = re.match(r"claude-([a-z]+)", str(model or ""))
    return m.group(1) if m else str(model or "")


def usage_parts(u: dict[str, Any] | None, cost: bool = True) -> list[str]:
    """CC24: ``ctx 182k``, ``opus`` (CC133: ``opus/medium``), ``$74`` from the usage cache's row, then the flags: past
    300k of context (the existing hand-off rule), a Fable session that touched code (an Edit/Write on a non-doc path)
    this turn, and (CC133) a conductor build off the rule's effort (``effort_mark``).
    CC39: the landing leaves the cost out (today's total is in its header)."""
    import usage_cache as uc

    if not u:
        return []
    parts, ctx, model = [], u.get("ctx"), str(u.get("model") or "")
    if isinstance(ctx, int):
        parts.append(f"ctx {ctx / 1000:.0f}k")
    if model:
        parts.append(model_effort(model, u.get("effort")))
    if cost and isinstance(u.get("cost_today"), (int, float)):
        parts.append(f"${u['cost_today']:,.0f}")
    if isinstance(ctx, int) and ctx > uc.PAST_CONTEXT:
        parts.append("⚠ past 300k: hand off and start fresh")
    if "fable" in model.lower() and u.get("code_edits"):
        parts.append("⚠ Fable editing code")
    mark = effort_mark(str(u.get("stage") or ""), str(u.get("effort") or ""), str(u.get("build_effort") or ""))
    if mark:
        parts.append(mark)
    return parts


def model_effort(model: str, effort: Any = "") -> str:
    """CC133: ``opus/medium``; ``opus`` when the effort is unknown."""
    return model_short(model) + (f"/{effort}" if effort else "")


def effort_mark(stage: str, effort: str, build_effort: str) -> str:
    """CC133: ``⚠ build at high (rule: medium)`` for a conductor session at stage ``build`` whose last call ran at
    another effort than the rule's; "" when either effort is unknown or it is not a build."""
    if stage != "build" or not effort or not build_effort or effort == build_effort:
        return ""
    return f"⚠ build at {effort} (rule: {build_effort})"


def session_line(r: dict[str, Any], cost: bool = True) -> str:
    where = r.get("branch") or os.path.basename(str(r.get("worktree") or "")) or ""
    real = r.get("waiting_on") and r["waiting_on"] != CC.GENERIC_WAIT
    on = doing(r) if r.get("state") == "WAITING ON YOU" and not real else ""
    extras = [*usage_parts(r.get("usage"), cost),
              f"waits on: {r['waiting_on']}" if real else (f"on: {on}" if on else ""), f"@{where}" if where else "",
              f"last {str(r['last_commit']).split()[0]}" if str(r.get("last_commit") or "").strip() else ""]
    return f"  {r['sid8']}  {r['state']} {age(r['age_s'])}  {session_what(r)}" + "".join(f" · {x}" for x in extras if x)


def item_label(it: dict[str, Any]) -> str:
    """``waiting 5m``, ``decision 2d``; CC37 Do 2: a decision past 7 days reads ``decision ⏰ 8d``."""
    if it["kind"] not in ("waiting", "decision") or it["age_s"] is None:
        return it["kind"]
    return it["kind"] + (" ⏰" if it.get("escalated") else "") + f" {age(it['age_s'])}"


VERIFY_ACTION = 'run /verify, then python3 /opt/claude-code-hooks-mastery/scripts/verify_record.py --summary "<verify result>"'
RESTART_ACTION = 'deploy-run --owner-ok "<your words>"'


def _waiting_what(row: dict[str, Any]) -> str:
    d = doing(row)
    return (f"waits on: {row['waiting_on']}" if row.get("waiting_on")
            else (f"on: {d}" if d else "waits for your answer"))


def restart_detail(row: dict[str, Any]) -> str:
    n = row["n"]
    return " · ".join(x for x in (
        f"{n} request{'s' if n != 1 else ''} → {', '.join(row['unit_names']) or 'nothing to restart'}",
        row["also_ships"] and "also ships: " + ", ".join(row["also_ships"]),
        row["no_restart"] and "no restart for " + ", ".join(row["no_restart"]),
        *(f"guard first: {g}" for g in row["guards"])) if x)


def proof_text(x: dict[str, Any]) -> str:
    """A restart plan's proof as ``deploy-plan``/``--full`` print it: the proof line, its cost, who asked, their notes."""
    asked = f" · asked by {', '.join(x['asked_by'])}" + (
        " · " + " / ".join(fit(str(n), 100) for n in x["notes"]) if x["notes"] else "")
    return (f"{x['prompt']}: {x['proof'] or '(no proof line)'}"
            + (f" · {CC._cost(x['cost'])} cr" if CC._is_cost(x["cost"]) else "") + asked)


def legacy_item(row: dict[str, Any]) -> dict[str, Any]:
    """A Needs you row with the pre-CC39 ``detail`` and ``action`` texts (and a restart plan's ``proofs`` lines), as
    ``needs_you`` and ``--json`` have always returned them."""
    k = row["kind"]
    it = dict(row)
    if k == "verify":
        detail, action = row["summary"], VERIFY_ACTION
    elif k == "restart plan":
        detail, action = restart_detail(row), RESTART_ACTION
        it["proofs"] = [proof_text(x) for x in row["proof_rows"]]
    elif k == "deploy request":
        note = row["note"]
        cut = fit(note, 100) + (" (`requests` has it whole)" if len(note) > 100 else "")
        detail = " · ".join(x for x in (row["session"], f"{age(row['age_s'])} ago" if row["age_s"] is not None else "",
                                        CC.request_facts(row), cut) if x)
        action = f"deploy-ready --answer {row['id']}"
    elif k == "stale request":
        detail = f"{row['id']} · {row['stale']} · {CC.request_facts(row)}"
        action = f'requests --close {row["id"]} --owner "<your words>"'
    elif k == "waiting":
        detail = f"{row['session']} · {_waiting_what(row)}"
        action = row.get("attach") or f"answer in session {row['session']}"  # owner 12-03: the line that opens it
    elif k == "held":
        detail, action = f'held by the owner ("{row["quote"]}")', f'unhold {row["ref"]} --owner "<your words>"'
    elif k == "blocked":
        detail = row["reason"] or "no reason given"
        action = f"answer in session {row['session']}" if row.get("session") else f"run {row['rel']} (after your OK)"
    elif k == "owner-todo":  # CC46 Do 5
        detail = (row["reason"] or "no item given") + (f" (carried from {row['parent']})" if row.get("parent") else "")
        action = f'do it; then a session: set {row["ref"]} done --no-deploy "owner item" --proof "<what was done>" --close'
    elif k == "decision":
        detail = (f"({row['status']}) " if row["status"] != "pending" else "") + row["ask"]
        action = (f"answer in session {row['session']}" if row.get("session")
                  else f'set {row["ref"]} --needs-owner "answered: <your words>"')
    elif k == "filed":  # CC78
        detail = f"{row['title']} (filed by session {row['filed_by'][:8]})"
        action = f"accept {row['ref']} (or drop {row['ref']}, merge {row['ref']} --into <ref2>)"
    elif k == "memory":
        detail = (f'MEMORY.md {row["kb"]:.0f} KB > {row["cap"]:.0f} KB: move the oldest "Current work" lines to '
                  "memory_index_more.md")
        action = "a session moves them (/cc never edits memory)"
    else:
        detail, action = str(row.get("detail") or ""), str(row.get("action") or "")
    it["detail"], it["action"] = detail, action
    return it


def needs_you_lines(items: list[dict[str, Any]], ref_w: int, total: str | None = None, width_: int = WIDTH) -> list[str]:
    """The pre-CC39 Needs you block (``--full``): one line per item, then its action (``→ …``); ``total`` (CC20: the
    queued requests' proof cost) under the heading. CC39: numbered 1..n over what is shown."""
    if not items:
        return []
    items = [it if "detail" in it else legacy_item(it) for it in items]
    out = ["", f"Needs you ({len(items)})"] + ([f"  {total}"] if total else [])
    shown = hidden = n = 0
    for it in items:
        if it["kind"] == "decision":
            shown += 1
            if shown > CC.DECISIONS_SHOWN:
                hidden += 1
                continue
        n += 1
        label = item_label(it)
        head = f"  {n:>2}  {label:<15} " + ("" if it["kind"] == "restart plan"  # its detail and proofs name each prompt
                                             else f"{it['ref']:<{ref_w}} ")
        detail = it["detail"] if it["kind"] in ("deploy request", "restart plan") else fit(it["detail"], max(20, width_ - len(head)))
        out += [head + detail, f"       → {it['action']}"]  # a request note is cut at 100 already; it wraps
        out += [f"         proof: {x}" for x in it.get("proofs") or []]
    if hidden:
        out.append(f"  + {hidden} more decision{'s' if hidden != 1 else ''}: `inbox` lists every one")
    return out


def _kinds(items: list[dict[str, Any]]) -> dict[str, int]:
    return {kind: sum(it["kind"] == kind for it in items)
            for kind in ("verify", "restart plan", "deploy request", "stale request", "waiting", "held", "blocked",
                         "decision", "owner-todo", "filed", "memory")}


def _needs_counts(items: list[dict[str, Any]], short: bool = False) -> str:
    """By kind, zeros left out; ``short`` keeps every number in fewer columns (CC39: the header never drops one)."""
    k = _kinds(items)
    if short:
        return _counted([(k["verify"], "verify", "verify"), (k["restart plan"], "restart plan", "restart plans"),
                         (k["deploy request"], "request", "requests"), (k["waiting"], "waiting", "waiting"),
                         (k["held"], "held", "held"), (k["blocked"], "blocked", "blocked"),
                         (k["decision"], "decision", "decisions"), (k["owner-todo"], "to-do", "to-dos"),
                         (k["filed"], "filed", "filed"),
                         (k["stale request"], "stale", "stale"), (k["memory"], "MEMORY.md", "MEMORY.md")])
    return _counted([(k["verify"], "verify to run", "verify to run"),
                     (k["restart plan"], "restart plan", "restart plans"),
                     (k["deploy request"], "deploy request", "deploy requests"), (k["waiting"], "waiting", "waiting"),
                     (k["held"], "held", "held"), (k["blocked"], "blocked", "blocked"),
                     (k["decision"], "decision", "decisions"), (k["owner-todo"], "owner to-do", "owner to-dos"),
                     (k["filed"], "filed prompt", "filed prompts"),
                     (k["stale request"], "stale request", "stale requests"),
                     (k["memory"], "MEMORY.md over cap", "MEMORY.md over cap")])


def _fit_parts(parts: list[tuple[str, bool]], w: int) -> str:
    """`` · ``-joined parts in their order: every required one, and each optional one while the line still fits."""
    keep = [need for _, need in parts]
    for i, (_, need) in enumerate(parts):
        if not need:
            keep[i] = True
            if cols(" · ".join(p for (p, _), k in zip(parts, keep) if k)) > w:
                keep[i] = False
    return " · ".join(p for (p, _), k in zip(parts, keep) if k)


def disk_header(rep: dict[str, Any], now: float, extra: list[str] | None = None) -> str:
    """``Disk · / 74% · /var/tmp 96% ⚠ · report 04:30`` (⚠ at / >= 85 %, /var/tmp >= 80 %; a report older than 36 h
    says so), then CC23's hygiene parts (MEMORY.md, ~/.claude/projects) from the usage cache. /var/tmp and /tmp are
    one disk: a report from before CC80 has only ``/tmp``."""
    parts = []
    df = rep.get("df") or {}
    for mount, warn in CC.DISK_WARN.items():
        d = df.get(mount) or (df.get("/tmp") if mount == "/var/tmp" else None)
        if d:
            parts.append(f"{mount} {d['pct']:.0f}%" + (" ⚠" if d["pct"] >= warn else ""))
    when = pc._parse_iso(str(rep.get("generated") or ""))
    stamp = datetime.fromtimestamp(when).strftime("%m-%d %H:%M") if when else "?"
    stale = " (stale: the 04:30 clean-up did not run)" if when and now - when > 36 * 3600 else ""
    return "Disk · " + " · ".join(parts) + f" · report {stamp}{stale}" + "".join(f" · {x}" for x in extra or [])


def disk_line(s: dict[str, Any], now: float, warn_only: bool) -> str | None:
    """The disk / hygiene line. ``warn_only`` (the landing): only when something is over its threshold, and without
    the MEMORY.md part when MEMORY.md is a Needs you item already."""
    d = s["header"]["disk"]
    rep, hyg = d.get("report"), list(d.get("hygiene") or [])
    if warn_only:
        mem_item = any(it["kind"] == "memory" for it in s["needs_you"])
        hyg = [x for x in hyg if "⚠" in x and not (mem_item and x.startswith("MEMORY.md"))]
        line = disk_header(rep, now, hyg) if rep else ("Disk · " + " · ".join(hyg) if hyg else None)
        return line if line and ("⚠" in line or "stale" in line) else None
    return disk_header(rep, now, hyg) if rep else ("Disk · " + " · ".join(hyg) if hyg else None)


def landing_header(s: dict[str, Any], now: float, w: int) -> list[str]:
    """CC39 Do 3: three lines, each number once: what needs the owner; sessions and the work queue; deploy + plan.
    CC46: a fourth, the Flow: line (each open prompt in one stage), when the view has one."""
    h, sessions, queue = s["header"], s["session_counts"], s["work_queue"]["counts"]
    stamp = datetime.fromtimestamp(now).strftime("%m-%d %H:%M")
    needs = _needs_counts(s["needs_you"])
    one = f"Command center {stamp} · " + (f"Needs you: {needs}" if needs else "Nothing needs you")
    if cols(one) > w:  # every number stays: the title goes first, then the long words
        one = f"{stamp} · Needs you: {needs}"
    if cols(one) > w:
        one = f"{stamp} · Needs you: {_needs_counts(s['needs_you'], short=True)}"
    sess = [(f"Sessions {sessions['live']} live" if sessions["live"] else "Sessions: none live", True)]
    sess += [(f"{sessions['working']} working", False)] if sessions["working"] else []
    sess += [(f"{sessions['no_prompt']} without a prompt", False)] if sessions["no_prompt"] else []
    work = [(f"{n} {word}", True) for n, word in ((queue["running"], "running"), (queue["stalled"], "stalled"),
                                                  (queue["parked"], "parked"),
                                                  (queue["proofs_owed"], "proofs owed" if queue["proofs_owed"] != 1 else "proof owed"),
                                                  (queue["startable"], "startable")) if n]
    if queue.get("stale_claims"):  # CC43 Do 6: of the stalled, how many holders ended over a day ago (tidy names them)
        work = [(f"{t} ({queue['stale_claims']} ended)" if t.endswith(" stalled") else t, need) for t, need in work]
    if work:
        work[0] = ("Queue " + work[0][0], True)
    two = _fit_parts(sess + (work or [("Queue empty", True)]), w)
    deploy = str(h.get("deploy") or "Deploy: no unit map").split(" · ")
    plan = str(h.get("plan") or "").split(" · ") if h.get("plan") else []
    three = _fit_parts([(x, i == 0) for i, x in enumerate(deploy)] + [(x, i == 0) for i, x in enumerate(plan)], w)
    four = flow_line(s, now, w)
    return [clip(one, w), clip(two, w), clip(three, w)] + ([clip(four, w)] if four else [])


_FLOW_SHORT = {"building": "build", "landing": "land", "waits deploy": "deploy", "proving": "prove",
               "owner to-do": "owner", "ready to close": "close"}


def flow_line(s: dict[str, Any], now: float, w: int) -> str | None:
    """CC46: ``Flow: building N (oldest Xd) · landing N (…) · …``: each open prompt in one stage, with the stage's
    count and its oldest age; the short words when the long ones do not fit. Who acts next: ``/cc flow``."""
    fl = s.get("flow")
    if not fl:
        return None

    def part(st: dict[str, Any], word: str, short: bool) -> str:
        if not st["count"]:
            return f"{word} 0"
        old = age(st["oldest_s"]) if st.get("oldest_s") is not None else "?"
        return f"{word} {st['count']}/{old}" if short else f"{word} {st['count']} ({old})"

    long = "Flow: " + " · ".join(part(st, st["stage"], False) for st in fl["stages"])
    if cols(long) <= w:
        return long
    short = "Flow: " + " · ".join(part(st, _FLOW_SHORT.get(st["stage"], st["stage"]), True) for st in fl["stages"])
    if cols(short) <= w:
        return short
    return "Flow: " + " · ".join(f"{_FLOW_SHORT.get(st['stage'], st['stage'])} {st['count']}" for st in fl["stages"])


# --- the landing ------------------------------------------------------------------------------------------------

_HINTS = {
    "verify": "Verify → " + VERIFY_ACTION.replace("python3 /opt/claude-code-hooks-mastery/scripts/", ""),
    "deploy request": "Deploy requests → deploy-ready --answer <id>",
    "stale request": 'Stale requests (answered, never run) → requests --close <id> --owner "<your words>"',
    "escalated": 'Decisions ⏰ 7 d+ → set <ref> --needs-owner "answered: <your words>" (or answer in its session)',
    "waiting": "Waiting → answer in that session",
    "held": 'Held → unhold <ref> --owner "<your words>"',
    "blocked": "Blocked → answer in its session, or paste its run line after your OK",
    "decision": 'Decisions → set <ref> --needs-owner "answered: <your words>" (or answer in its session)',
    "owner-todo": 'Owner to-do ({n}) → do the item; then a session records it (set <ref> done --no-deploy …)',
    "filed": "Filed for you ({n}) → accept <ref> | merge <ref> --into <ref2> | drop <ref>",
    "memory": "MEMORY.md → a session moves the oldest \"Current work\" lines (/cc never edits memory)",
}


RUN_PREFIX = "      → run "
NO_RUN = ("on-main", "deployed")  # CC46: a `run` there takes the prompt over and finds nothing to do


def run_line(s: dict[str, Any], rel: str) -> str:
    """CC45 (owner 11-15): the line to paste, with the prompt's absolute path; never clipped (a cut path cannot be
    pasted), so the terminal wraps it."""
    return RUN_PREFIX + str(Path(str(s.get("repo") or ".")) / rel)


def _group(it: dict[str, Any]) -> str:
    return "escalated" if it["kind"] == "decision" and it.get("escalated") else it["kind"]


def needs_you_block(s: dict[str, Any], w: int, on: bool) -> tuple[list[str], set[str], set[str]]:
    """CC39 Do 4: the landing's Needs you: one heading per run of one kind, carrying its hint once; one line per row,
    numbered 1..n over what is shown; a restart plan in 3 lines; at most ``DECISIONS_SHOWN`` decisions, then
    ``+N more: inbox``. Returns (lines, refs printed, session ids printed)."""
    items = s["needs_you"]
    if not items:
        return ["Nothing needs you"], set(), set()
    refs: set[str] = set()
    sids: set[str] = set()
    out = [f"Needs you ({len(items)})"]
    n = shown = 0
    hidden = max(0, sum(it["kind"] == "decision" for it in items) - CC.DECISIONS_SHOWN)
    last = None
    for it in items:
        k = it["kind"]
        if k == "decision":
            shown += 1
            if shown > CC.DECISIONS_SHOWN:
                if shown == CC.DECISIONS_SHOWN + 1:  # where the first one left out would be
                    out.append(f"    +{hidden} more: inbox")
                last = "hidden"
                continue
        g = _group(it)
        if g != last and k not in ("restart plan",):
            hint = _HINTS.get(g, k).replace("{n}", str(sum(x["kind"] == k for x in items)))  # CC46: Owner to-do (N)
            out.append(paint(clip("  " + hint, w), hint.split(" →")[0], k, on))
        last = g
        n += 1
        num = f"{n:>3} "
        when = age(it["age_s"]) if it.get("age_s") is not None and k in ("waiting", "decision") else ""
        when = ("⏰" if it.get("escalated") else "") + when
        if k == "restart plan":
            refs.update(r.lower() for r in it["ref"].split(", ") if r)
            out.append(paint(clip(f"{num}restart plan · {it['n']} request{'s' if it['n'] != 1 else ''} ({it['ref']}) → "
                                  + " · ".join(x for x in (", ".join(it["unit_names"]) or "nothing to restart",
                                                           it["also_ships"] and "also ships: " + ", ".join(it["also_ships"]),
                                                           *(f"guard first: {g}" for g in it["guards"])) if x), w),
                             "restart plan", k, on))
            total = CC.proof_total(s["open_requests"]) or "no proofs"
            out.append(clip(f"      {total} · deploy-plan has each proof", w))
            out.append(clip(f"      → {RESTART_ACTION}", w))
            continue
        if k == "verify":
            body = f"main · {it['summary']}"
        elif k == "deploy request":
            body = f"{it['ref']} · {it['id']} · {CC.request_facts(it)}"
        elif k == "stale request":
            body = f"{it['ref']} · {it['id']} · {it['stale']}"
        elif k == "waiting":
            body = f"{it['ref']} · {it['session']} · {_waiting_what(it)}"
            sids.add(it["session"])
        elif k == "held":
            body = f'{it["ref"]} · "{it["quote"]}"'
        elif k == "blocked":
            sid = it.get("session")
            body = f"{it['ref']} · {it['reason'] or 'no reason given'}" + (f" · in {sid}" if sid and sid not in sids else "")
            sids.update([sid] if sid else [])
        elif k == "owner-todo":  # CC46 Do 5: the owner does it; no run line (a session only records it)
            body = f"{it['ref']} · {it['reason'] or 'no item given'}" + (f" · from {it['parent']}" if it.get("parent") else "")
        elif k == "decision":
            sid = it.get("session")
            body = (f"{it['ref']} · " + (f"({it['status']}) " if it["status"] != "pending" else "") + it["ask"]
                    + (f" · in {sid}" if sid and sid not in sids else ""))
            sids.update([sid] if sid else [])
        elif k == "filed":
            body = f"{it['ref']} · {it['title']} · filed by {it['filed_by'][:8]}"
        elif k == "memory":
            body = f'MEMORY.md {it["kb"]:.0f} KB > {it["cap"]:.0f} KB'
        else:
            body = it["ref"]
        if it.get("ref") and "/" in str(it["ref"]):
            refs.add(str(it["ref"]).lower())
        out.append(clip(f"{num}{when + ' ' if when else ''}{body}", w))
        if k in ("blocked", "decision") and it.get("rel") and not it.get("session"):
            out.append(run_line(s, it["rel"]))  # CC45: a live session is answered there, never taken over
    return out, refs, sids


def landing(s: dict[str, Any], now: float, w: int | None = None, morning: bool = True, on: bool | None = None) -> list[str]:
    """CC39: the bare /cc, at most ``LANDING_LINES`` lines of at most ``w`` columns: the header, Needs you and
    Sessions in full, the work queue as one line of drill-downs; Top shows what fits (0-5 rows), Modules one line
    each when they fit, else one line in all (owner 11-14)."""
    w = width() if w is None else w
    on = colour_on() if on is None else on
    out = landing_header(s, now, w)
    out += projects_block(s, w)  # CC48 Do 6
    disk = disk_line(s, now, warn_only=True)
    if disk:
        out.append(disk)
    rel = s["header"].get("morning_report")
    if morning and rel:
        out.append(f"Morning {datetime.fromtimestamp(now).strftime('%Y-%m-%d')} · report {rel}")
    ny, refs, sids = needs_you_block(s, w, on)
    out += ny
    # Sessions: the live ones Needs you has not named
    rest, under = [], 0
    for r in s["sessions"]:
        ref = None
        if r.get("prompt"):
            q = r["prompt"]
            ref = f"{q['module']}/{q['id'] or q['rel'].rsplit('/', 1)[-1]}".lower()
        if r["sid8"] in sids or (ref and ref in refs):
            under += 1
            continue
        rest.append(r)
    if s["sessions"]:
        out.append(f"Sessions · {len(rest)} more live" + (f" ({under} under Needs you)" if under else ""))
        for r in rest:
            out.append(clip(session_line(r, cost=False), w))
            sids.add(r["sid8"])
            if r.get("prompt"):
                q = r["prompt"]
                refs.add(f"{q['module']}/{q['id'] or q['rel'].rsplit('/', 1)[-1]}".lower())
    else:
        out.append("Sessions: none live")
    q = s["work_queue"]
    c = q["counts"]
    gb = q["disk"]["total"]
    drills = [x for x in (
        (("stalled & parked" if c["parked"] or gb else "stalled") if c["stalled"] else ("parked" if c["parked"] or gb else ""))
        + (f" {gb / 1e9:.1f} GB" if gb else "") + (": /cc work" if c["stalled"] or c["parked"] or gb else ""),
        "proofs owed: proofs" if c["proofs_owed"] else "", "startable: next" if c["startable"] else "") if x]
    wq = len(out)  # its counts are in the header; the Top pointer joins it when Top gets no rows
    out.append("")
    # flexible: Modules, then Top in what is left
    busy = s["modules"]["busy"]
    others = [m for m in s["modules"]["open"] + s["modules"]["finished"] if m not in busy]
    mod_w = max([len(m["module"]) for m in busy] + [10]) + 1
    mods = ["Modules"] + [clip(module_line(m, mod_w, who=False), w) for m in busy]
    if others:
        quiet = [f"{m['module']} {m['finished']}/{m['total']}" for m in others if m["finished"] < m["total"]]
        done = [m["module"] for m in others if m["finished"] >= m["total"]]
        mods.append(clip(" · ".join(x for x in ("Quiet: " + " · ".join(quiet) if quiet else "",
                                                "Finished: " + ", ".join(done) if done else "") if x), w))
    room = LANDING_LINES - len(out)
    if len(mods) > room:
        names = ", ".join(m["module"] for m in busy)
        mods = [clip(f"Modules: {len(busy)} with work · {len(others)} more → --all ({names})", w)]
    room -= len(mods)
    tops = [r for r in q.get("top_all") or q["top"] if (r["module"] + "/" + (r["id"] or r["name"])).lower() not in refs]
    k = min(len(tops), max(TOP_MIN, min(5, (room - 1) // 2)))  # CC45: each row has its run line; 3 rows at least
    if not k and q.get("top_total"):
        drills.append("ranked: /cc-top")
    out[wq] = clip("Work queue → " + " · ".join(drills) if drills else "Work queue: empty", w)
    if k:
        out.append(f"Top {k} of {q['top_total']} open (/cc-top for more)")
        for r in tops[:k]:
            ref = r["module"] + "/" + (r["id"] or r["name"])
            mark = pc.MARKS.get(r["status"], "?")
            line = clip(f"  #{r['rank']} {ref} {mark} {r['status']} · {fit(r['title'] or r['name'], 40)} · {r['why']}", w)
            out.append(paint(line, r["status"], r["status"], on))
            if r.get("rel") and r["status"] not in NO_RUN:  # CC46: on main or live, it waits on a deploy or a proof
                out.append(run_line(s, r["rel"]))
    out += mods
    return [x if "\x1b" in x or x.startswith(RUN_PREFIX) else clip(x, w) for x in out]


# --- CC48: status, each project's progress ----------------------------------------------------------------

STATUS_STAGES = (("landing", "landing"), ("waits deploy", "waits deploy"), ("proving", "proving"),
                 ("owner to-do", "owner"), ("ready to close", "to close"))


def summary_line(r: dict[str, Any], mod_w: int = 10) -> str:
    """``crm  [███░░░░░░░] 7/24 · 1 running · next CRM20 (+1) · 11 held · 2 landing · 5 waits deploy``."""
    parts = [f"{r['module']:<{mod_w}}{bar(r['finished'], r['total'])} {r['finished']}/{r['total']}"]
    parts += [f"{r['running']} running"] if r["running"] else []
    parts += [f"next {r['run_next']}" + (f" (+{r['also']})" if r["also"] else "")] if r["run_next"] else ["nothing startable"]
    parts += [f"{r['held']} held"] if r["held"] else []
    parts += [f"{r['landing']} landing"] if r.get("landing") else []
    parts += [f"{r['waits_deploy']} waits deploy"] if r.get("waits_deploy") else []
    parts += [r["hold"]] if r.get("hold") else []
    parts += ["holds " + ", ".join(r["holds_others"])] if r.get("holds_others") else []
    return " · ".join(parts)


def projects_block(s: dict[str, Any], w: int) -> list[str]:
    """CC48 Do 6: the landing's Projects: one clipped line each (``/cc status <module>`` has the whole project)."""
    pr = s.get("projects")
    if not pr or not pr.get("rows"):
        return []
    mod_w = max(len(r["module"]) for r in pr["rows"]) + 2
    more = f" · {pr['more']} more: /cc status" if pr.get("more") else ""
    return [clip(f"Projects (/cc status <module> for one in full){more}", w)] + [
        clip("  " + summary_line(r, mod_w), w) for r in pr["rows"]]


def summary_lines(rows: list[dict[str, Any]], stamp: str, w: int) -> list[str]:
    """CC48: ``status`` with no module: one line per project, in project order."""
    mod_w = max([len(r["module"]) for r in rows[:6]] + [8]) + 2  # the project-order ones lead; a long tail name wraps
    out = [f"Projects · {stamp} · {len(rows)} with open work (status <module> for one in full)"]
    out += ["  " + summary_line(r, mod_w) for r in rows] or ["  none"]
    return wrapped(out, w)


def status_lines(d: dict[str, Any], repo: str, stamp: str, w: int) -> list[str]:
    """CC48 Do 5: one project in full. The run lines are absolute and never clipped (CC45)."""
    import prompt_plan as pp

    s = {"repo": repo}
    stages = " · ".join(f"{d['stages'].get(k, 0)} {word}" for k, word in STATUS_STAGES if d["stages"].get(k))
    out = [f"{d['module']} · {stamp} · {bar(d['finished'], d['total'])} {d['finished']}/{d['total']} done"
           + (f" · {d['stages'].get('building', 0)} to build" if d["stages"].get("building") else "")
           + (f" · {stages}" if stages else "")]
    for r in d["rules"]:
        if r["then"] == d["module"]:
            what = ", ".join(r["held"]) or "nothing open"
            out.append(f"  {r['why']}: holds {what}" + (f" · not held ({r['first']} needs them): "
                                                         + ", ".join(r["exempt"]) if r["exempt"] else ""))
        else:
            out.append(f"  {r['then']} waits on this: {r['open']} of {r['total']} open (" + ", ".join(r["open_ids"]) + ")"
                       if r["open"] else f"  {r['then']} no longer waits on this")
    out += ["", f"Running now ({len(d['running'])})"]
    for r in d["running"]:
        when = age(r["age_s"]) if r.get("age_s") is not None else "?"
        prog = f" · {fit(r['progress'], 60)}" if r.get("progress") else ""
        out.append(f"  {r['ref']:<22}{r['sid8'] or '?':<10}{when:>5}  {fit(r['title'] or '', 60)}{prog}")
    if not d["running"]:
        out.append("  none")
    out += ["", "Run next"]
    for r in d["run_next"]:
        if r.get("land"):  # CC55 Do 5: finish before start
            when = age(r["age_s"]) if r.get("age_s") is not None else "?"
            out.append(f"  {r['ref']:<22}land it ({when} on a branch, no session): {fit(r['title'] or '', 70)}")
        else:
            out.append(f"  {r['ref']:<22}{fit(r['title'] or '', 90)}")
        out.append(run_line(s, r["rel"]))
    if not d["run_next"]:
        out.append("  nothing can start now (Held back says why)")
    if d["also"]:
        out += ["", f"Can also start now ({len(d['also'])}, in parallel)"]
        for r in d["also"]:
            out.append(f"  {r['ref']:<22}{fit(r['title'] or '', 90)}")
            out.append(run_line(s, r["rel"]))
    out += ["", f"Held back ({len(d['held'])})"]
    for r in d["held"]:
        out.append(f"  {r['ref']:<22}{r['why']}")
    if not d["held"]:
        out.append("  none")
    out += ["", f"Waiting on land / deploy / proof / owner ({len(d['waiting'])})"]
    for r in d["waiting"]:
        when = age(r["age_s"]) if r.get("age_s") is not None else "?"
        rank = r.get("rank") if r.get("rank") != "owner" else ""  # the stage says owner already
        tail = " · ".join(x for x in (r.get("request"), rank, r.get("owner_item") and fit(r["owner_item"], 120)) if x)
        late = "⚠" if pp.is_late(r["stage"], r.get("age_s")) else ""  # CC55 Do 6
        out.append(f"  {r['ref']:<22}{r['stage']:<15}{when:>5}{late}" + (f"  {tail}" if tail else ""))
    if not d["waiting"]:
        out.append("  none")
    return wrapped(out, w)


def wrapped(lines: list[str], w: int) -> list[str]:
    """CC48: every line wrapped at ``w`` (a held reason is the point of the view: never clipped); run lines whole."""
    return [part for x in lines for part in ([x] if x.startswith(RUN_PREFIX) else wrap(x, w))]


# --- work: what sessions do ---------------------------------------------------------------------------------------


def stalled_action_text(ref: str, facts: dict[str, Any]) -> str:
    """CC18 Do 7 / CC33: what a session does with a stalled row, from ``command_center.stalled_facts``."""
    if facts["kind"] == "land":
        return f"land it (merge --no-ff) or park {facts.get('linked') or '<worktree>'} --archive --owner \"<owner's words>\""
    if facts["kind"] == "pending":
        return f"set {ref} pending"
    act = f"claim {ref} --session <yours> to resume, or " + (f"park {facts['linked']} --archive --owner \"<owner's words>\"" if facts.get("linked")
                                                             else f"set {ref} on-branch")
    return act + "".join(f" · {work_text(w)}" for w in facts.get("work") or [])


def work_text(w: dict[str, Any]) -> str:
    if w["ahead"] is None or w["edits"] is None:
        return f"{w['name']} commits: unreadable ⚠"
    bits = ([f"+{w['ahead']}"] if w["ahead"] else []) + (
        [f"{w['edits']} edit{'s' if w['edits'] != 1 else ''}"] if w["edits"] else [])
    return f"{w['name']} " + ", ".join(bits)


def stalled_tail(r: dict[str, Any]) -> str:
    if r["on_branch"]:
        return f"on-branch {r['days']}d, land or park · tip {r['tip']}"
    run = r.get("run")
    if run:
        return f"{run['sid8']}  {run['state']} {age(run['age_s'])} ago"
    return f"{r['session8']}  no tracker file"


def next_flag(ask: str, kind: str) -> str:
    """The Next up tail: ⚑ for what the owner must answer, ``waits on …`` for a dependency note (CC18 Do 3)."""
    if not ask:
        return ""
    if kind == "dependency":
        return f"⚑ {ask}" if ask.lower().startswith("waits on") else f"⚑ waits on: {ask}"
    return f"⚑ proof: {ask}" if kind == "proof" else f"⚑ needs owner: {ask}"


def _stem(ident: str) -> str:
    return re.sub(r"[a-z]+$", "", ident)


def _shared(texts: list[str]) -> str:
    """The words every text starts with, else the words every text ends with ("" when neither)."""
    split = [t.split() for t in texts]
    pre = []
    for words in zip(*split):
        if len(set(words)) != 1:
            break
        pre.append(words[0])
    if pre:
        return " ".join(pre) + " …"
    suf = []
    for words in zip(*(list(reversed(x)) for x in split)):
        if len(set(words)) != 1:
            break
        suf.append(words[0])
    return ("… " + " ".join(reversed(suf))) if suf else ""


def grouped(rows: list[tuple[str, str, str]], min_group: int = 3) -> list[str]:
    """CC39 Do 8: (module, id, text) rows; ``min_group``+ rows of one module whose ids share a stem (the id without its
    trailing letters) and some leading or trailing words become ONE line ``module/<stem>… ×N (a b c …): <shared>``."""
    by: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
    for row in rows:
        by.setdefault((row[0], _stem(row[1])), []).append(row)
    out, done = [], set()
    for row in rows:
        key = (row[0], _stem(row[1]))
        group = by[key]
        if key in done:
            continue
        shared = _shared([t for _, _, t in group]) if len(group) >= min_group and key[1] != row[1] else ""
        if shared:
            done.add(key)
            tails = " ".join(i[len(key[1]):] for _, i, _ in group)
            out.append(f"  {key[0]}/{key[1]}… ×{len(group)} ({tails}): {shared}")
        else:
            out.append(f"  {row[0]}/{row[1]} · {row[2]}")
    return out


WAITING_HEAD = ("Waiting on the owner ({n}) → running, its session quiet on an open ask: it resumes on the answer; "
                "do not release the claim")


def work(s: dict[str, Any], w: int | None = None) -> list[str]:
    """CC39 Do 8: ``command_center.py work`` (``/cc work``): the session work the landing only counts. Each section
    says its hint once; repeated rows are grouped."""
    w = width() if w is None else w
    q = s["work_queue"]
    blocks: list[list[str]] = []
    if q["stalled"]:
        k = q["counts"].get("stale_claims") or 0  # CC43 Do 6
        ended = (", 1 holder ended > 1 d: tidy names it" if k == 1 else
                 f", {k} holders ended > 1 d: tidy names them" if k else "")
        block = [f"Stalled ({len(q['stalled'])}{ended}) → running with its session gone: claim <ref> --session <yours> to "
                 "resume, park <worktree> --archive, or set <ref> on-branch (nothing on it: set <ref> pending); "
                 "on-branch 3 d+ with no session: land it (merge --no-ff) or park it"]
        for r in q["stalled"]:
            ref = f"{r['module']}/{r['prompt'].id or r['prompt'].name}"
            f = r["facts"]
            if f["kind"] == "land":
                what = stalled_tail(r).replace(", land or park", "") + (f" · park {f['linked']}" if f.get("linked") else "")
            elif f["kind"] == "pending":
                what = stalled_tail(r) + " · nothing on it: set pending"
            else:
                what = stalled_tail(r) + (f" · park {f['linked']}" if f.get("linked") else " · no worktree: set on-branch") + \
                    "".join(f" · {work_text(x)}" for x in f.get("work") or [])
            block.append(f"  {ref} · {fit(r['prompt'].title or r['prompt'].name, 40)} · {what}")
        blocks.append(block)
    if q.get("waiting"):  # CC122
        blocks.append([WAITING_HEAD.format(n=len(q["waiting"]))]
                      + [f"  {CC.ref_of(r['prompt'])} · {fit(r['prompt'].title or r['prompt'].name, 40)} · "
                         f"{r['wait']['text']}" for r in q["waiting"]])
    if q["next"]:
        blocks.append([f"Next up ({q['counts']['startable']} startable) → run <path> to start; `next` says why the rest wait"]
                      + [f"  {r['module']}/{r['prompt'].id or r['prompt'].name} · {fit(r['prompt'].title or r['prompt'].name, 50)}"
                         + (f" · {next_flag(r['ask'], r['ask_kind'])}" if r["ask"] else "") for r in q["next"]])
    if q.get("laptop"):  # CC108
        blocks.append([f"On the laptop ({len(q['laptop'])}) → adopt-branch <ref> once its branch is pushed; "
                       "claim <ref> --release gives it back"]
                      + [f"  {r['module']}/{r['prompt'].id or r['prompt'].name} · "
                         f"{fit(r['prompt'].title or r['prompt'].name, 50)} · laptop: {r['branch']}" for r in q["laptop"]])
    if q["proofs_owed"]:
        n = q["proofs_owed"]
        owed = q.get("owed") or []
        blocks.append([f"Proofs owed ({n} deployed; {len(owed)} with no live session) → prove it, then set <ref> done; "
                       "`proofs` has each whole"]
                      + grouped([(r["module"], str(r["prompt"]), f"{r['days']} d · {r['proof']}") for r in owed]))
    if q["parked"]:
        blocks.append(["Parked (on-branch, no live session, unmoved 24 h+) → land it, or let it wait"]
                      + [f"  {r['module']}/{r['prompt'].id or r['prompt'].name} · tip {r['tip']} · {age(r['age_s'])}"
                         for r in q["parked"]])
    groups, total = q["disk"]["groups"], q["disk"]["total"]
    if groups:
        block = [f"Parked, {total / 1e9:.1f} GB (worktrees with unmerged commits, untouched {CC.PARKED_DISK_DAYS} d+) → "
                 "`park <path> --archive --owner \"<your words>\"` = patch file, then remove"]
        for prompt, rows in groups:
            block.append(f"  {os.path.basename(prompt) if prompt else '(no prompt names it)'}")
            block += [f"    {r['age_days']:>4.0f} d  {(r['size'] or 0) / 1e9:5.2f} GB  {r['path']}"
                      + (f" ({r['branch']}, {r['unmerged']} unmerged)" if r.get("branch") else f" ({r['unmerged']} unmerged)")
                      for r in rows]
        blocks.append(block)
    if not blocks:
        return ["Work queue: nothing stalled, startable, owed or parked"]
    out: list[str] = []
    for i, block in enumerate(blocks):
        out += ([""] if i else []) + block
    return wrap_text("\n".join(out), w).split("\n")


# --- --full: the pre-CC39 sections -----------------------------------------------------------------------------


def top_line(r: dict[str, Any], ref_w: int = 21, width_: int = WIDTH) -> str:
    ref = r["module"] + "/" + (r["id"] or r["name"])
    head = f"{r['rank']:>3}  {fit(ref, ref_w - 1):<{ref_w}}{pc.MARKS.get(r['status'], '?')} {r['status']:<10}"
    return head + f"{fit(r['title'] or r['name'], 36):<37}" + fit(r["why"], max(30, width_ - 2 - len(head) - 37))


def work_queue_lines(s: dict[str, Any], mod_w: int, ref_w: int, width_: int = WIDTH) -> list[str]:
    """The pre-CC39 Work queue: Stalled (each with its action), Top 5, Next up, Parked, Proofs owed, Parked GB."""
    q = s["work_queue"]
    blocks: list[list[str]] = []
    if q["stalled"]:
        blocks.append([f"  Stalled ({len(q['stalled'])}): running with its session gone, or on-branch 3 d+ with none"]
                      + [x for r in q["stalled"]
                         for x in ("  " + _row(r["module"], r["prompt"], stalled_tail(r), mod_w),
                                   f"         → {stalled_action_text(CC.ref_of(r['prompt']), r['facts'])}")])
    if q.get("waiting"):  # CC122
        blocks.append(["  " + WAITING_HEAD.format(n=len(q["waiting"]))]
                      + ["  " + _row(r["module"], r["prompt"], r["wait"]["text"], mod_w) for r in q["waiting"]])
    if q["top"]:
        blocks.append([f"  Top 5 of {q['top_total']} open prompts (`/cc-top` for more)"]
                      + ["  " + top_line(r, ref_w, width_) for r in q["top"]])
    if q["next"]:
        blocks.append([f"  Next up ({q['counts']['startable']} startable; `next` says why the rest wait)"]
                      + ["  " + _row(r["module"], r["prompt"], next_flag(r["ask"], r["ask_kind"]), mod_w) for r in q["next"]])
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
        block = [f"  Parked, {total / 1e9:.1f} GB (worktrees with unmerged commits, untouched {CC.PARKED_DISK_DAYS} d+; "
                 "`park <path> --archive --owner \"<your words>\"` = patch file, then remove)"]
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


def full(s: dict[str, Any], now: float, col_w: tuple[int, int], no_modules: bool, w: int | None = None) -> str:
    """CC39: ``--full``: the landing's header, then every pre-CC39 section in the old order with the old words, at the
    old 120 columns."""
    w = WIDTH if w is None else w
    mod_w, ref_w = col_w
    lines = landing_header(s, now, w)
    lines += [x for x in (disk_line(s, now, warn_only=False), s["header"].get("morning")) if x]
    lines += needs_you_lines(s["needs_you"], ref_w, CC.proof_total(s["open_requests"]), w)
    if s["sessions"]:
        lines += ["", "Sessions"] + [session_line(r) for r in s["sessions"]]
    queue_lines = work_queue_lines(s, mod_w, ref_w, w)
    if queue_lines:
        lines += ["", "Work queue"] + queue_lines
    closed = s["modules"]["finished"]
    lines += ["", "Modules"] + [module_line(m, mod_w) for m in s["modules"]["open"]]
    if closed:
        lines.append("Finished: " + " · ".join(f"{m['module']} {m['total']}" for m in closed))
    if no_modules:
        lines.append("(no prompts found; check the prompts block of the tracker config)")
    return wrap_text("\n".join(lines), w)


# --- --json ----------------------------------------------------------------------------------------------------


def json_data(view: Any, s: dict[str, Any], with_prompts: bool = False) -> dict[str, Any]:
    mods = view.modules
    live = view.live

    def brief(p: pc.Prompt) -> dict[str, Any]:
        sid = p.meta.get("session_id")
        return {"module": p.module, "id": p.id, "name": p.name, "rel": p.rel, "session_id": sid,
                "session_live": bool(sid) and str(sid) in live, "updated": p.meta.get("updated"),
                "progress": p.meta.get("progress")}

    data: dict[str, Any] = {
        "now": datetime.fromtimestamp(view.now).astimezone().isoformat(timespec="seconds"),
        "modules": [{"module": m["module"], "total": m["total"], "finished": m["finished"], "counts": m["counts"],
                     "next": m["next"].id if m["next"] else None} for m in mods],
        "running": [{**brief(p), "session": r["sid8"] if r else None, "state": r["state"] if r else None,
                     "age_s": r["age_s"] if r else None} for m in mods for p, r in m["running"]],
        "stalled": [brief(p) for m in mods for p in m["stalled"]],
        "waiting": [{**brief(p), "waits": w} for m in mods for p, w in m["waiting"]],  # CC122
        "blocked": [{**brief(p), "needs_owner": CC.meta_str(p, "needs_owner")} for m in mods for p in m["blocked"]],
        "sessions": s["sessions"],
        "parked": [{**brief(r["prompt"]), "tip": r["tip"], "age_s": r["age_s"]} for r in s["work_queue"]["parked"]],
        "stale_branches": [{**brief(p), "tip": tip, "age_s": secs} for _, p, tip, secs in CC.stale_branches(view)],
    }
    data["session_counts"] = s["session_counts"]
    data["needs_you"] = [legacy_item(it) for it in s["needs_you"]]  # CC18: new keys only; every CC17 key above stays
    data["needs_you_rows"] = s["needs_you"]  # CC39: the rows as data
    data["work_queue"] = s["work_queue"]["counts"]
    rep = s["disk_report"]
    if rep:
        groups, total = s["work_queue"]["disk"]["groups"], s["work_queue"]["disk"]["total"]
        data["disk"] = {"df": rep.get("df"), "generated": rep.get("generated"), "parked_bytes": total,
                        "parked": [r for _, rows in groups for r in rows]}
    if s["usage"] and s["usage"]["summary"]:
        data["usage"] = s["usage"]["summary"]  # CC23
    page = landing(s, view.now, PIPE_WIDTH, morning=False, on=False)
    data["landing"] = {"lines": len(page), "width": PIPE_WIDTH}  # CC39
    if with_prompts:
        data["prompts"] = [{"module": p.module, "id": p.id, "name": p.name, "rel": p.rel, "title": p.title,
                            "status": p.status, "effective": view.status_of(p), "legacy": bool(p.legacy),
                            "meta": p.meta} for p in view.prompts]
    return data


def render_json(view: Any, s: dict[str, Any], with_prompts: bool = False) -> str:
    return json.dumps(json_data(view, s, with_prompts), indent=1, default=str)


# --- --html ----------------------------------------------------------------------------------------------------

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


def render_html(view: Any, s: dict[str, Any]) -> str:
    """CC19 Do 2: the page at parity with ``--full``, from the same ``view_sections``: chips, Needs you (numbered,
    each action in <code>), Sessions, Work queue, modules last (finished ones in one card). No external asset."""
    e = html.escape
    hdr = s["header"]
    stamp = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d %H:%M")
    one, two, *_ = landing_header(s, view.now, 10**6)  # CC39: the terminal's header, uncut
    chip_lines = [one.split(" · ", 1)[1], two] + [x for x in (hdr["deploy"], hdr["plan"], flow_line(s, view.now, 10**6),
                                                              disk_line(s, view.now, False), hdr.get("morning")) if x]
    chips = "".join(f"<span class='chip{' warn' if ('WAIT' in x or '⚠' in x) else ''}'>{e(x)}</span>" for x in chip_lines)
    cards: list[str] = []

    items, lis, shown, hidden, n = [legacy_item(it) for it in s["needs_you"]], [], 0, 0, 0
    for it in items:
        if it["kind"] == "decision":
            shown += 1
            if shown > CC.DECISIONS_SHOWN:
                hidden += 1
                continue
        n += 1
        lis.append(f"<li value={n} data-ref='{e(it['ref'])}'><span class='kind kind-{e(it['kind'].replace(' ', '-'))}'>"
                   f"{e(item_label(it))}</span> <b>{e(it['ref'])}</b> <span class=muted>{e(it['detail'])}</span>"
                   f"<code class=act>{e(it['action'])}</code>"
                   + "".join(f"<div class=muted>proof: {e(x)}</div>" for x in it.get("proofs") or []) + "</li>")
    more = (f"<p class=muted>+ {hidden} more decision{'s' if hidden != 1 else ''}: <code>inbox</code> lists every one</p>"
            if hidden else "")
    body = f"<ol class=ny>{''.join(lis)}</ol>{more}" if lis else "<p class=muted>Nothing needs you.</p>"
    total_text = CC.proof_total(s["open_requests"])
    total = f"<p class=muted>{e(total_text)}</p>" if total_text else ""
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
                         f"<tr><td>{_h_prompt(r['prompt'], r['module'])}<br><span class=muted>{e(stalled_tail(r))}</span>"
                         f"<code class=act>{e(stalled_action_text(CC.ref_of(r['prompt']), r['facts']))}</code></td></tr>"
                         for r in q["stalled"]]))
    if q.get("waiting"):  # CC122
        parts.append(f"<h3>Waiting on the owner ({len(q['waiting'])})</h3><p class=muted>its session resumes on the "
                     "owner's answer: do not release the claim</p>" + _h_table([
                         f"<tr><td>{_h_prompt(r['prompt'], r['module'])}<br><span class=muted>{e(r['wait']['text'])}"
                         "</span></td></tr>" for r in q["waiting"]]))
    if q["top"]:
        parts.append(f"<h3>Top 5 of {q['top_total']} open prompts</h3>" + _h_table([
            f"<tr><td class=muted>{r['rank']}</td><td>{e(r['module'])} <b>{e(r['id'] or r['name'])}</b> "
            f"{e(r['title'] or r['name'])}</td><td class='s s-{e(r['status'])}'>{e(pc.MARKS.get(r['status'], ''))} "
            f"{e(r['status'])}</td><td class=muted>{e(r['why'])}</td></tr>" for r in q["top"]]))
    if q["next"]:
        parts.append(f"<h3>Next up ({q['counts']['startable']} startable)</h3>" + _h_table([
            f"<tr><td>{_h_prompt(r['prompt'], r['module'])}</td><td>{e(next_flag(r['ask'], r['ask_kind']))}</td></tr>"
            for r in q["next"]]))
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
                     f"untouched {CC.PARKED_DISK_DAYS} d+; <code>park &lt;path&gt; --archive</code></p>" + _h_table([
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
            who = CC.run_cell(view.runs_of(p))
            if status == "stalled" and not who:
                who = str(p.meta.get("session_id") or "")[:8]
            rows.append(
                f"<tr><td class=muted>{e(p.order or '')}</td><td>{_h_prompt(p)}</td>"
                f"<td class='s s-{e(status)}'>{e(pc.MARKS.get(status, ''))} {e(status)}{e(CC.progress_tail(p).replace('  ', ' '))}</td>"
                f"<td>{e(who)}</td><td>{e(CC.owner_ask(p))}</td><td><code>{e(CC.commit_cell(p))}</code></td></tr>")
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


# --- the morning line: once a day ---------------------------------------------------------------------------------


def _seen_path() -> Path | None:
    import prompt_deploy as pd

    p = pd.cache_path()
    return p.parent / "landing-seen.json" if p else None


def morning_first_today(now: float) -> bool:
    """CC39 Do 3: True on the day's first bare landing (and records it); False after. No cache (``off``): always
    True and nothing is written."""
    path = _seen_path()
    day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    if path is None:
        return True
    try:
        seen = json.loads(path.read_text()).get("morning")
    except (OSError, ValueError, AttributeError):
        seen = None
    if seen == day:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"morning": day}))
        os.replace(tmp, path)
    except OSError:
        pass
    return True
