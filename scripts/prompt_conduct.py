"""The conductor (CC60): each tick starts the next prompts in brand-new background sessions and moves them on.

One tick (``command_center.py conduct``, cron every 2 min under ``flock``; CC61 installs it) does, per prompt it
launched (``<tracker>/conductor.json``), what the session's state says, then starts new prompts:

- an answered ask (``prompt_asks``) not yet applied → ``claude stop`` + ``claude --bg --resume`` with the answer.
  A resume with new flags starts a COPY with a NEW session id (CC58), found next tick by the session's name and
  re-claimed (the copy's first message is no ``run`` line). Approving a plan resumes the build on Opus in
  ``dontAsk``, which the owner chose for build turns; ``hold`` parks the prompt (no resume). A resume waits for
  memory and the cap like a start (state ``queued``, oldest answer first, its ask unapplied until it resumes).
- an open ask → waiting on the owner (does not count toward the cap).
- CC131: busy past its stage's time limit, or ended with no ask and the prompt not finished, is a stall only when the
  session is quiet (no transcript write for ``quiet_minutes``) and nothing is in flight. A first stall is resumed once
  with ``RECOVER`` (no card; over ``recover_fresh_tokens`` of context: ``HANDOFF_TEXT``, then a fresh build session);
  a second files one ``stalled`` card (Adopt / Stop). A build that set its prompt back to pending is parked. Waiting
  at a dialog → a ``plan`` ask with its plan file, or a question.
- a finished prompt (on-main, deployed, done, …) with no ask left → its session is stopped and forgotten (one task
  per session); an open or answered ask comes first (a review asked at on-main is answered into the session).

Starts: while working < ``cap``, memory is OK (``slots.guard_reason``) and the week's pace is under ``pace_stop_pct``
(``usage_cache.summary``; no data = no start), in ``cc next --parallel`` order (``prompt_plan.next_prompts``: deps,
holds, run-last, overlaps, live holders), skipping ``needs_owner`` prompts and any the conductor already tracks
(and, when ``only`` lists refs, every other one: CC61's cap-1 proof).
CC68 Enhanced Auto Mode (``cap_mode: auto``): the cap follows memory. A tick starts at most ONE more session, while
MemAvailable >= ``mem_floor_gb`` (2.5 GB), up to ``cap_max`` (4), and never stops a running one. A prompt whose
``cost`` says it spends credits or runs a build (``paid_reason``) waits for the owner's Start (``only`` or
``owner_starts``). Each prompt skipped only for the owner while there is room is in ``ready_waits``: the Approval
Desk ranks those first. A closed queue (``only == ["none"]``) and the kill switch still win. ``cap_mode: fixed``
(the default) is the CC60-CC67 behaviour with ``cap``.
Launch = ``claude --bg -n cc-<module>-<ID> --model <plan model> --permission-mode plan --settings
<conductor-settings.json> "run <full path>"`` with ``CC_CONDUCTOR=1``: the session claims itself, plans, and stops at
its plan dialog. A build or question resume runs on ``build_model`` with ``--effort <build_effort>`` (medium; empty =
no flag), so it never falls back to the saved per-model level.

``decide`` is pure (state + inputs → actions + new state); ``apply`` runs the actions with an injected ``run``.
``enabled: false`` (the kill switch, ``conduct on|off``) makes a tick decide nothing.
"""

from __future__ import annotations

import copy
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

REPO = Path(__file__).resolve().parents[1]
APPROVED = "Approved. Go ahead."
# CC131: 5 of the 19 stalled cards of 12-08 were build turns that ended on a "next session: run <path>" note
BUILD_GO = (f"{APPROVED}\n\nCarry the build through its tests, /verify and the land in this session: do not end the "
            "turn on a \"next session\" note, and wait for your own builder or test run inside the turn. If something "
            "blocks you, `cc ask question` naming it.")
# CC93: the forms Claude Code's own checks refuse in don't-ask mode whatever ``allow`` says, each with the form that
# passes (probed 2026-12-02: reports/dont-ask-refusals-2026-12-02.md). Text only: it widens nothing.
DONT_ASK_NOTE = (
    "(From the conductor, CC93.) The build turn runs in don't-ask mode, which refuses these Bash forms even for an "
    "allowed command. Use the other form from the start; a refusal is not a reason to end the turn:\n"
    "- `cd <other dir> && git …`: use `git -C <dir> …`, or a `cd <dir>` call alone, then git in the next call.\n"
    "- `VAR=x cmd`, `X=…; cmd $X`, `$(…)`, `for` loops, `env`, `printenv`: one plain command per call, with literal "
    "values. One prefix is allowed: a pure-test command that starts with `NEUROGEN_SKIP_EVENTLET_MONKEYPATCH=1`.\n"
    "- `>` to a file: use the Write tool or `| tee <file>`. `2>&1` and `2>/dev/null` are fine.\n"
    "- `\\cp` and `cp -f`: use `cp <from> <to>` with no flag.\n"
    "- Bash on a path outside the repos, /var/lib/neurogen-worktrees and /var/tmp: use the Read tool. Scratch files go "
    "in /var/tmp, never under ~/.claude.\n"
    "- EnterWorktree with `path`: use `git -C <repo> worktree add -b <branch> /var/lib/neurogen-worktrees/<name> main`, "
    "then a `cd` there alone.\n"
    "If no allowed form does the job, do not work around the refusal: `cc ask question` with the exact command.")
# CC131: the one automatic resume of a stalled session (12-08: 4 of 19 stalled cards were build turns that ended on a
# "next session: run …" note, 2 ended while their own builder still ran), and the plan stage's.
RECOVER = (
    "(From the conductor, CC131.) Your last turn ended, or went quiet, with no ask while the prompt is not finished. "
    "This is the one automatic resume. Commit what is done, record it with `python3 "
    "/opt/claude-code-hooks-mastery/scripts/command_center.py set <your prompt> <its status> --progress \"<n/m> <what "
    "is done>\"`, then carry on to the end of the prompt (its tests, /verify, the land) or `ask question` naming what "
    "blocks you. Do not end the turn on a \"next session\" note: no next session starts unless you ask for one. A "
    "builder or a test run you started: wait for its result in this turn.")
RECOVER_PLAN = (
    "(From the conductor, CC131.) Your plan turn went quiet with no plan dialog and no ask. This is the one automatic "
    "resume: finish the plan and end at the plan dialog, or `ask question` naming what blocks you.")
# CC131: a session at the context ceiling (12-08: three ended at 262k) writes a note; a fresh session takes it over
HANDOFF_TEXT = (
    "(From the conductor, CC131.) Your context is near its limit, so a fresh session takes this prompt over. Now: "
    "commit what is done; write a handoff note to {path} (what is done, what is left, the branch, the worktree, the "
    "test verdict files); record `set <your prompt> <its status> --progress \"<n/m> <what is done>\"`; then end the turn "
    "with no ask.")
FRESH_NOTE = (
    "(From the conductor, CC131.) This is a fresh build session: the last one reached its context limit. Its plan was "
    "approved: build it, do not plan again. Read first: {where}. Carry on from there; redo nothing already committed.")
FINISHED = ("on-main", "deployed", "done", "skipped", "superseded", "blocked")
# CC123: the statuses whose leftover cards close themselves (on-main and blocked may still need the owner), and the
# question texts the conductor writes itself (``decide``'s stalled/waiting cards, ``apply``'s failed resume)
CLOSE_ON = ("done", "deployed", "superseded", "skipped")
CONDUCTOR_TEXT = ("stalled: ", "the session is waiting on ", "resume failed (", "fresh session failed (")
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "cap": 4,
    "pace_stop_pct": 90,  # CC68 (owner 11-28): was 80
    # CC68 Enhanced Auto Mode: "auto" starts one more session per tick while MemAvailable >= mem_floor_gb, up to
    # cap_max; "fixed" uses ``cap``. Auto also skips a paid prompt until the owner Starts it (``owner_starts``).
    "cap_mode": "fixed",
    "mem_floor_gb": 2.5,
    "cap_max": 4,
    "owner_starts": [],
    "stage_minutes": {"plan": 45, "build": 180},
    # CC131: a stall is a QUIET session: no transcript (or subagent transcript) write for quiet_minutes and nothing in
    # flight; in-flight work counts for in_flight_minutes at most (12-08 APP2: a teammate that never came back)
    "quiet_minutes": 20,
    "in_flight_minutes": 120,
    "recover_max": 2,  # automatic resumes started in one tick
    "recover_fresh_tokens": 250000,  # over this, a handoff note and a fresh session instead of a resume in place
    "handoff_minutes": 20,  # the handoff turn's time; then the fresh session starts anyway
    "launch_grace_s": 300,  # a launch (or a resume's copy) not yet in `claude agents` is still starting
    "plan_model": "claude-fable-5-2",
    "build_model": "claude-opus-5-5",
    # owner 12-08: without the flag a resume ran at the saved per-model level (high); probed:
    # `--bg --resume --model claude-opus-5-5 --effort medium` -> medium. Empty = no flag.
    "build_effort": "medium",
    "build_mode": "dontAsk",
    "cwd": str(REPO),  # --bg needs a trusted directory (CC58)
    "settings": str(REPO / ".claude" / "conductor-settings.json"),
    "plans_dir": "~/.claude/plans",
    "claude_bin": None,
    "only": [],  # CC61: when set, only these refs start (the cap-1 proof run)
    "auto_start": True,  # CC84: false = only what the owner queued (``only``, ``owner_starts``) starts; not Pause all
    "auto_approve_plans": False,  # CC77 (owner 11-29): the tick approves a waiting plan inside the rails
    # CC142: the three rails the owner may switch off (each ON = such a plan waits); see ``HOLDS``
    "auto_approve_holds": {"migration": True, "restart_deploy": True, "paid": True},
    "builder_host": "server",  # CC115: "laptop" = the server tick starts no prompt; the laptop picks (conduct-pick)
}


def config(spec: dict[str, Any] | None) -> dict[str, Any]:
    """The ``prompts.conduct`` block over the defaults."""
    got = (spec or {}).get("conduct")
    got = got if isinstance(got, dict) else {}
    out = {**DEFAULTS, **{k: v for k, v in got.items() if not k.startswith("_")}}
    out["stage_minutes"] = {**DEFAULTS["stage_minutes"], **(got.get("stage_minutes") or {})}
    holds = got.get("auto_approve_holds")
    holds = holds if isinstance(holds, dict) else {}
    out["auto_approve_holds"] = {k: bool(holds.get(k, on)) for k, on in DEFAULTS["auto_approve_holds"].items()}
    return out


def plain_guard(reason: str) -> str:
    """CC84: ``slots.guard_reason()`` as one plain sentence for the owner (the slots CLI keeps its own words)."""
    m = re.fullmatch(r"MemAvailable ([\d.]+) GB < ([\d.]+) GB", reason)
    if m:
        return f"Memory is {m[1]} GB, below the {m[2]} GB floor"
    m = re.fullmatch(r"memory pressure avg10 ([\d.]+) > ([\d.]+)", reason)
    return f"Memory is under pressure ({m[1]}, limit {m[2]})" if m else reason


def session_name(ref: str) -> str:
    return "cc-" + ref.replace("/", "-")


# CC68: what a prompt's ``cost`` line says the session itself spends. Free phrases go first ("0 credits", "no build",
# "only to build", "rides the next owner-approved … build", "a paid live proof goes to the owner first"), then any
# dollar amount, credit, cents or build left over is paid. ``prompt_plan.cost_rank`` is too coarse here: it reads
# "session tokens only to build; 0 credits" as paid.
_COST_FREE = re.compile(r"\b(?:no|0|zero)[\s-]+(?:AI\s+)?(?:credits?|cr)\b|\bno\b[^;,.()]*\bbuilds?\b"
                        r"|\bto build\b|\brides the next\b[^;()]*\bbuild\b|[^;()]*\bgoes to the owner first\b",
                        re.IGNORECASE)
_COST_PAID = re.compile(r"\$\s?\d|\bcredits?\b|\d\s*cr\b|\bcents?\b|\bbuilds?\b", re.IGNORECASE)


def paid_reason(cost: Any) -> str:
    """The words in a ``cost`` line that make the prompt paid ("" = free): such a prompt never auto-starts (owner
    11-28: prompts that need credits wait on the owner's Start)."""
    m = _COST_PAID.search(_COST_FREE.sub(" ", str(cost or "")))
    return m.group(0) if m else ""


# --- CC77: auto-approve plans -----------------------------------------------------------------------------------------

AUTO_APPROVED = "answered: auto-approved (owner toggle)"
PLANS_KEPT = 20
# What a plan must not mention to be approved without the owner, by group; a card names the group, never the word
# (the words include the internal codename). Matched case-insensitive from a word start, with -s/-ed/-ing/-ment
# endings ("migrations", "restarted", "deployment"), so "redeployment" does not match ``deploy``.
RISKY: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("a database migration", ("migration", "alembic")),
    ("a restart or deploy", ("restart", "deploy")),
    ("deleting data", ("drop table", "delete from", "truncate", "rm -rf", "delete user")),
    ("a site build", ("magnus build", "start a build")),
)
# CC142: the holds the owner may switch off (``prompts.conduct.auto_approve_holds``) and the RISKY groups they name;
# "deleting data" and "a site build" have no key: never switchable.
HOLDS = ("migration", "restart_deploy", "paid")
HOLD_GROUPS = {"a database migration": "migration", "a restart or deploy": "restart_deploy"}
AUTO_HOLDS_CAP = 500
_RISKY_RX = [(group, re.compile("|".join(r"\b" + r"\s+".join(map(re.escape, w.split())) + r"(?:s|d|ed|ing|ment)?\b"
                                         for w in words), re.IGNORECASE)) for group, words in RISKY]


def risky_group(text: str) -> str:
    """The first ``RISKY`` group ``text`` mentions, or ""."""
    return next((group for group, rx in _RISKY_RX if rx.search(text or "")), "")


# --- CC78: prompts a session filed ------------------------------------------------------------------------------------

FILED_WAITS = "filed by a session: waits for your Accept"
FILED_AUTO = "auto: bug fix with a repro test"
FILED_CAP = 2  # per session, Pending/ and Completed/ alike
_REPRO_NODE = re.compile(r"\btests/[\w./-]+\.py::test_\w+")
_FAILS = re.compile(r"\bfail(?:s|ed|ing)?\b", re.IGNORECASE)


def section(text: str, title: str) -> str:
    """The text under ``## <title>`` up to the next ``## `` heading, stripped ("" = no such section)."""
    m = re.search(rf"^##[ \t]+{re.escape(title)}\b[^\n]*\n(.*?)(?=^##[ \t]|\Z)", text or "", re.MULTILINE | re.DOTALL)
    return m.group(1).strip() if m else ""


def has_repro_test(text: str) -> bool:
    """``## Tests`` names a test node on a line that says it fails, or in the list under such a line."""
    fails = False
    for line in section(text, "Tests").splitlines():
        item = line.lstrip().startswith(("-", "*")) or line[:1].isspace()
        fails = bool(_FAILS.search(line)) or (fails and item)
        if fails and _REPRO_NODE.search(line):
            return True
    return False


def filed_gate(cand: dict[str, Any]) -> tuple[bool, str]:
    """CC78: may ``cand`` start, and why. A prompt with no ``filed_by`` is never gated; a filed one waits for the
    owner's Accept (``accepted: yes``), but for a free bug fix that needs nothing from the owner, names a failing
    repro test and mentions nothing in ``RISKY``, from a session within ``FILED_CAP``."""
    if not cand.get("filed_by") or cand.get("accepted") == "yes":
        return True, ""
    text = str(cand.get("text") or "")
    if (cand.get("needs_owner") or paid_reason(cand.get("cost")) or cand.get("filed_over_cap")
            or not has_repro_test(text) or risky_group(text)):
        return False, FILED_WAITS
    return True, FILED_AUTO


def auto_approvable(ask: dict[str, Any], cost: Any, needs_owner: str, plan_text: str | None, whole: bool,
                    entry: dict[str, Any] | None, holds: dict[str, bool] | None = None) -> tuple[bool, str]:
    """CC77: (True, "") when the tick may approve ``ask`` for the owner, else (False, why in plain words). Every rail
    must hold: a plan ask, unanswered, of a tracked session at its plan, a free prompt that needs nothing from the
    owner, a plan file read whole that mentions nothing in ``RISKY``, and no earlier auto-approval in this session.
    CC142: ``holds`` {name in ``HOLDS``: on}; a hold switched off skips its rail (None or a missing name = on)."""
    return _approvable(ask, cost, needs_owner, plan_text, whole, entry, holds)[:2]


def _approvable(ask: dict[str, Any], cost: Any, needs_owner: str, plan_text: str | None, whole: bool,
                entry: dict[str, Any] | None, holds: dict[str, bool] | None) -> tuple[bool, str, str]:
    """CC142: ``auto_approvable`` and the hold that stopped it: a name in ``HOLDS``, "other", or "" (approvable)."""
    on = {k: (holds or {}).get(k, True) is not False for k in HOLDS}
    if ask.get("kind") != "plan":
        return False, f"a {ask.get('kind')} ask always waits for you", "other"
    if ask.get("answer_kind"):
        return False, "already answered", "other"
    if not entry or entry.get("state") == "parked" or entry.get("stage") != "plan":
        return False, "the session is not at its plan", "other"
    paid = paid_reason(cost) if on["paid"] else ""
    if paid:
        return False, f"the prompt costs credits ({paid})", "paid"
    if needs_owner:
        return False, f"the prompt needs you: {needs_owner[:80]}", "other"
    if plan_text is None:
        return False, "the plan file cannot be read", "other"
    if not whole:
        return False, "the plan is too long to show whole", "other"
    text = str(ask.get("text") or "") + "\n" + plan_text
    group = next((g for g, rx in _RISKY_RX if on.get(HOLD_GROUPS.get(g, ""), True) and rx.search(text)), "")
    if group:
        return False, f"the plan mentions {group}", HOLD_GROUPS.get(group, "other")
    if entry.get("auto_approved"):
        return False, "this session already had one auto-approval (a changed plan waits for you)", "other"
    return True, "", ""


def holds_24h(state: dict[str, Any], now: float) -> dict[str, int]:
    """CC142: how many plans each named hold kept waiting in the last 24 hours, from ``state["auto_holds"]`` (the
    tick's own record); {name in ``HOLDS``: count}."""
    out = dict.fromkeys(HOLDS, 0)
    for row in (state.get("auto_holds") or {}).values():
        if isinstance(row, dict) and row.get("key") in out and now - _epoch(row.get("at")) <= 86400:
            out[row["key"]] += 1
    return out


def keep_approved(state: dict[str, Any], row: dict[str, Any]) -> list[dict[str, Any]]:
    """Append ``row`` to ``state["plans_approved"]``, keeping the last ``PLANS_KEPT``; the list."""
    kept = [*(state.get("plans_approved") or []), row][-PLANS_KEPT:]
    state["plans_approved"] = kept
    return kept


def _plan_text(file: Any) -> str | None:
    if not file:
        return None
    try:
        return Path(os.path.expanduser(str(file))).read_text(errors="replace")
    except OSError:
        return None


def auto_approve_pass(state: dict[str, Any], asks: list[dict[str, Any]], prompts: dict[str, dict[str, Any]],
                      text_cap: int, dry: bool, answer: Callable[[str, str, str], Any], at: str,
                      holds: dict[str, bool] | None = None) -> dict[str, Any]:
    """CC77: one tick's auto-approvals, before ``decide``. For each unanswered plan ask of a tracked session (the
    window ``decide`` uses), ``auto_approvable`` → ``answer(id, AUTO_APPROVED, "approve")``, the entry's
    ``auto_approved`` and a ``plans_approved`` row; else the reason, kept for the card. ``prompts``: {ref: {cost,
    needs_owner, title}}. ``dry``: nothing is written. Returns {lines, waits {ask id: why}, approved [ask id]}.
    CC142: ``holds`` goes to ``auto_approvable``; ``state["auto_holds"]`` {ask id: {key, at}} keeps the hold that kept
    each plan waiting at its latest tick (dropped once approved, pruned after 24 h, the newest ``AUTO_HOLDS_CAP``),
    for ``holds_24h``."""
    import prompt_sync as ps

    res: dict[str, Any] = {"lines": [], "waits": {}, "approved": []}
    held = {k: v for k, v in (state.get("auto_holds") or {}).items()
            if isinstance(v, dict) and _epoch(at) - _epoch(v.get("at")) <= 86400}
    for ref, e in (state.get("sessions") or {}).items():
        mine = [a for a in asks if a.get("prompt") == ref and _epoch(a.get("at")) >= e.get("launched_at", 0) - 1]
        before = e.get("auto_approved") or next((a["id"] for a in mine if a.get("answer") == AUTO_APPROVED), None)
        for a in mine:
            if a.get("kind") != "plan" or a.get("answer_kind"):
                continue  # other asks always wait; an answered one (the owner's, this tick too) is never touched
            p = prompts.get(ref)
            text = _plan_text(a.get("file"))
            if p is None:
                ok, why, key = False, "the prompt cannot be found", "other"
            else:
                ok, why, key = _approvable(a, p.get("cost"), str(p.get("needs_owner") or ""), text,
                                           text is not None and len(text) <= text_cap,
                                           {**e, "auto_approved": before}, holds)
            if not ok:
                held.pop(a["id"], None)  # re-inserted, so the newest stay under the cap
                held[a["id"]] = {"key": key, "at": at}
                res["waits"][a["id"]] = why
                res["lines"].append(f"auto-approve holds {ref} plan {a['id']}: {why}")
                continue
            if dry:
                res["lines"].append(f"would auto-approve {ref} plan {a['id']}")
                continue
            answer(a["id"], AUTO_APPROVED, "approve")
            held.pop(a["id"], None)
            a.update(answer=AUTO_APPROVED, answer_kind="approve")
            e["auto_approved"] = before = a["id"]
            keep_approved(state, {"ref": ref, "title": ps.redact(str(p.get("title") or ""))[:200], "at": at,
                                  "ask_id": a["id"], "text": ps.redact(text or "")[:text_cap]})
            res["approved"].append(a["id"])
            res["lines"].append(f"auto-approved {ref} plan {a['id']}")
    if not dry:
        state["auto_holds"] = dict(list(held.items())[-AUTO_HOLDS_CAP:])
    return res


# --- state ----------------------------------------------------------------------------------------------------------

def _tracker() -> Path:
    return Path(os.environ.get("SESSION_TRACKER_DIR") or Path.home() / ".claude" / "session-tracker")


def state_path() -> Path:
    return _tracker() / "conductor.json"


def load_state() -> dict[str, Any]:
    try:
        got = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {"sessions": {}}
    return got if isinstance(got, dict) and isinstance(got.get("sessions"), dict) else {"sessions": {}}


def save_state(state: dict[str, Any]) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".conductor.{os.getpid()}.{secrets.token_hex(2)}.tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


@contextmanager
def tick_lock(wait_s: float = 0.0) -> Iterator[bool]:
    """True while this process holds the tick lock; False when another tick runs (nothing is done then). CC140:
    ``wait_s`` > 0 retries every half second until it is held or the wait is over."""
    path = _tracker() / "conductor.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    until = time.monotonic() + wait_s
    with open(path, "a") as fh:
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(min(0.5, max(0.0, until - time.monotonic())))
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# --- decide ---------------------------------------------------------------------------------------------------------

def _epoch(iso: Any) -> float:
    try:
        return datetime.fromisoformat(str(iso)).timestamp()
    except ValueError:
        return 0.0


PROJECTS = Path.home() / ".claude" / "projects"


def final_report(ref: str, sid: str) -> str | None:
    """The session's last assistant text, saved as ``<tracker>/reviews/<module>-<ID>-<sid8>.md`` for its review card;
    None when its transcript cannot be found or read."""
    try:
        path = next(PROJECTS.glob(f"*/{sid}.jsonl"))
        last = ""
        for line in path.read_text(errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            content = (row.get("message") or {}).get("content") if row.get("type") == "assistant" else None
            text = " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text") \
                if isinstance(content, list) else ""
            last = text.strip() or last
        if not last:
            return None
        import prompt_asks as pa

        out = pa.store_path().parent / "reviews" / f"{ref.replace('/', '-')}-{short_id(sid)}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(last + "\n")
        return str(out)
    except (StopIteration, OSError):
        return None


NOT_KNOWN = "cause not known"
_MISSING = re.compile(r"([\w.+-]+): (?:command )?not found")
_DENIED = re.compile(r"Permission to use (\w+) has been denied because Claude Code is running in don't ask mode")
_NO_CLAIM = re.compile(r"has no live tracker file|is not a live session|this session holds no prompt")


def stall_cause(sid: str | None) -> str:
    """CC91: why a session stopped without an ask, in one sentence from its transcript's last turn, or ``NOT_KNOWN``.
    Only error results count (a file that quotes a refusal is no refusal) and never a command's own words. The last
    refusal wins; a refused claim with failing hooks is the hooks' fault (no hook = no tracker file = no claim)."""
    path = next(PROJECTS.glob(f"*/{sid}.jsonl"), None) if sid else None
    try:
        lines = path.read_text(errors="replace").splitlines() if path else []
    except OSError:
        lines = []
    hooks = denied = claim = ""
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        hook = row.get("attachment") or {}
        if hook.get("type") == "hook_non_blocking_error" and hook.get("exitCode") == 127:
            m = _MISSING.search(str(hook.get("stderr") or ""))
            hooks = f"its hooks could not run (`{m[1]}` was not found)" if m else "its hooks could not run (exit 127)"
        if row.get("type") != "user":
            continue
        content = (row.get("message") or {}).get("content")
        results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] \
            if isinstance(content, list) else []
        if not results:  # a new message starts a new turn
            hooks = denied = claim = ""
        for b in results:
            text = str(b.get("content") or "") if b.get("is_error") else ""
            m = _DENIED.match(text)
            if m:
                denied, claim = f"don't-ask mode refused its {m[1]} call", ""
            elif _NO_CLAIM.search(text):
                denied, claim = "", "its claim was refused (no tracker file)"
    if hooks and not denied:
        return hooks + (", so its claim was refused" if claim else "")
    return denied or claim or NOT_KNOWN


def name_causes(asks: list[dict[str, Any]]) -> None:
    """CC91: each open "stalled: …" ask with no ``cause`` yet gets it, first in its text (the Desk cuts the text short).
    The ask stays open: only the owner answers it."""
    import prompt_asks as pa
    import prompt_sync as ps

    for a in asks:
        if not a.get("answer_kind") and not a.get("cause") and str(a.get("text") or "").startswith("stalled: "):
            pa.set_cause(a["id"], ps.redact(stall_cause(a.get("session_id"))))


_LIMIT = re.compile(r"hit your (?:\w+ )?(?:usage )?limit", re.I)


def stall_facts(sid: str | None, now: float | None = None, jobs: Path | None = None,
                skim_below_min: float = 10.0, tail: int = 4 << 20) -> dict[str, Any]:
    """CC131: what tells a stall from a working session. ``cause`` (``stall_cause``), ``context`` (the last assistant
    turn's input + cache read + cache creation tokens, 0 unknown), ``quiet_min`` (minutes since the transcript or one of
    its subagents' transcripts was written; huge when there is none), ``in_flight`` (the job's state file shows tasks,
    queued work, monitors or an active tempo; unreadable = False: a gone session has nothing in flight) and
    ``usage_limit`` (its last assistant turn is the "hit your … limit" notice). A session written in the last
    ``skim_below_min`` minutes is working: its transcript is not read (a long build past its limit is asked about every
    tick); otherwise only its last ``tail`` bytes are."""
    now = time.time() if now is None else now
    out: dict[str, Any] = {"cause": NOT_KNOWN, "context": 0, "quiet_min": 1e9, "in_flight": False,
                           "usage_limit": False}
    path = next(PROJECTS.glob(f"*/{sid}.jsonl"), None) if sid else None
    if path is None:
        return out
    try:
        mtimes = [path.stat().st_mtime, *(p.stat().st_mtime for p in path.with_suffix("").glob("**/*.jsonl"))]
        out["quiet_min"] = max(0.0, (now - max(mtimes)) / 60)
        if out["quiet_min"] < skim_below_min:
            return out
        with path.open("rb") as fh:
            size = fh.seek(0, 2)
            fh.seek(max(0, size - tail))
            lines = fh.read().decode(errors="replace").splitlines()[1 if size > tail else 0:]
    except OSError:
        return out
    last = ""
    for line in lines:
        if '"assistant"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("type") != "assistant":
            continue
        msg = row.get("message") or {}
        u = msg.get("usage") or {}
        n = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        out["context"] = n or out["context"]
        content = msg.get("content")
        last = " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text") \
            if isinstance(content, list) else ""
    out["usage_limit"] = bool(_LIMIT.search(last))
    out["cause"] = stall_cause(sid)
    d = job_state(str(sid), jobs)
    f = d.get("inFlight") or {}
    out["in_flight"] = bool(f.get("tasks") or f.get("queued") or f.get("drainableMonitors")) \
        or d.get("tempo") == "active"
    return out


def _conductor_card(ask: dict[str, Any]) -> bool:
    """CC123: a plan card, or a question the conductor wrote; never a review, a cost or a session's own question.
    CC131: a ``stalled`` card is the conductor's too."""
    return ask.get("kind") in ("plan", "stalled") or (ask.get("kind") == "question"
                                                      and str(ask.get("text") or "").startswith(CONDUCTOR_TEXT))


RECHECKED = ("closed: re-checked by the conductor (CC131): a session still working gets no card, a stalled one is "
             "resumed once")


def _facts(inp: dict[str, Any], ref: str, sid: str | None) -> dict[str, Any]:
    """CC131: ``inp["stall_facts"]``, a {sid: facts} dict (tests) or a (ref, sid) -> facts callable (the tick reads a
    transcript only for a session that may be stalled); nothing known = quiet, nothing in flight."""
    got = inp.get("stall_facts")
    f = got(ref, sid) if callable(got) else (got or {}).get(sid or "")
    return f or {"cause": NOT_KNOWN, "context": 0, "quiet_min": 1e9, "in_flight": False, "usage_limit": False}


def _old_stalled_card(ask: dict[str, Any]) -> bool:
    """CC131: an open "stalled: …" question the conductor filed before CC131 (busy past the limit, ended with no ask);
    the tick closes it and checks the session again by the CC131 rules."""
    return (ask.get("kind") == "question" and not ask.get("answer_kind")
            and str(ask.get("text") or "").startswith("stalled: ")
            and str(ask.get("text") or "").rstrip().endswith("Retry or park?"))  # CC91 may have put a cause first


def closable(ask: dict[str, Any], status: str | None) -> str | None:
    """CC123: the answer that closes an open card on a finished prompt, None when the card stays open."""
    if ask.get("answer_kind") or status not in CLOSE_ON or not _conductor_card(ask):
        return None
    return f"closed: the prompt is already {status}"


def close_stale(asks: list[dict[str, Any]], status: dict[str, str], dry: bool, now: float) -> list[str]:
    """CC123: close every ``closable`` card (``hold`` with its reason, applied); one line per card. ``dry``: nothing is
    written. The tick runs it after ``apply`` (so the cards ``decide`` closed are answered already: a card with no
    entry, or from an earlier launch, is left) and ``cc asks --close-finished`` runs it: the owner's housekeeping,
    never a session answering its own ask."""
    import prompt_asks as pa

    lines = []
    for a in asks:
        ref = str(a.get("prompt") or "")
        why = closable(a, status.get(ref))
        if not why:
            continue
        if not dry:
            pa.answer(a["id"], why, "hold", now=now)
            pa.mark_applied(a["id"], now=now)
        lines.append(f"{'would close' if dry else 'closed'} {ref} {a['id']}: {why}")
    return lines


def job_state(sid: str, jobs: Path | None = None) -> dict[str, Any]:
    """CC124: the job's ``state.json`` (``intent``, ``inFlight``, ...), {} when it cannot be read."""
    try:
        d = json.loads(((jobs or JOBS_DIR) / short_id(sid) / "state.json").read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _name_refs(name: str, refs: list[str]) -> list[str]:
    """CC124: the refs whose ``cc-<module>-<ID>`` name is ``name`` or its prefix up to a "-"; the longest name wins
    (``cc-ops-CC91`` is never ops/CC9)."""
    low = name.lower()
    hits = [r for r in refs if low == session_name(r).lower() or low.startswith(session_name(r).lower() + "-")]
    top = max((len(session_name(r)) for r in hits), default=0)
    return [r for r in hits if len(session_name(r)) == top]


def finished_jobs(agents: list[dict[str, Any]], prompts: list[dict[str, Any]], asks: list[dict[str, Any]],
                  own_sid: str | None, job: Callable[[str], dict[str, Any]] = job_state
                  ) -> list[tuple[str, str, str, str]]:
    """CC124: (sid, ref, status, why) of each listed, not busy background session (not ``own_sid``) whose prompt is
    finished. A session maps by exact sid (``prompts`` ``sids``), else by name, else by an intent that is exactly
    ``run <path>`` of the prompt's file; every matched prompt must be in ``CLOSE_ON`` with no open review or cost
    card, and the job must show no tasks or queued work. ``job`` is read only for rows that pass the cheap checks."""
    status = {p["ref"]: p["status"] for p in prompts}
    open_cards = {str(a.get("prompt")) for a in asks
                  if a.get("kind") in ("review", "cost") and not a.get("answer_kind")}
    out = []
    for a in agents:
        sid = a.get("sessionId")
        if (a.get("kind") != "background" or not sid or not (a.get("pid") or a.get("state") in ("blocked", "working"))
                or a.get("status") == "busy" or sid == own_sid):
            continue
        refs, why = [p["ref"] for p in prompts if sid in p["sids"]], "session_id"
        if not refs:
            refs, why = _name_refs(str(a.get("name") or ""), list(status)), "name"
        d: dict[str, Any] | None = None
        if not refs:
            d = job(sid)
            m = re.fullmatch(r"run (\S+)", str(d.get("intent") or "").strip())
            refs, why = ([p["ref"] for p in prompts if m and os.path.basename(m[1]) == p["file"]], "intent")
        if not refs or any(status[r] not in CLOSE_ON or r in open_cards for r in refs):
            continue
        f = (job(sid) if d is None else d).get("inFlight") or {}
        if isinstance(f, dict) and (f.get("tasks") or f.get("queued")):
            continue
        out.append((sid, refs[0], status[refs[0]], why))
    return out


def stop_finished(jobs: list[tuple[str, str, str, str]], run: Callable[[list[str], dict[str, str]], tuple[int, str]],
                  bin_: str, dry: bool, refuse: Callable[[str, Any], str | None] | None = None,
                  pids: dict[str, Any] | None = None) -> list[str]:
    """CC124: ``claude stop`` each ``finished_jobs`` session once (the job record stays: ``/resume`` works); one line
    each. ``dry``: nothing runs. ``refuse`` (sid, pid) -> why not now."""
    lines, seen = [], set()
    for sid, ref, status, why in jobs:
        if sid in seen:
            continue
        seen.add(sid)
        head, tail = f"{ref} {short_id(sid)}", f"the prompt is already {status} (matched by {why})"
        if dry:
            lines.append(f"would stop {head}: {tail}")
            continue
        no = refuse(sid, (pids or {}).get(sid)) if refuse else None
        if no:
            lines.append(f"not stopped {head}: {no}")
            continue
        rc, text, got = stop_session(run, bin_, sid)
        if rc != 0:
            lines.append(f"stop failed {head} (exit {rc}): {' '.join(text.split())[:120]}")
            continue
        left = leftover_line(got)
        lines.append(f"stopped {head}: {tail}" + (f"; {left}" if left else ""))
    return lines


def owner_answer(ask_id: str, text: str, kind: str, status_of: Callable[[str], str | None],
                 now: float) -> dict[str, Any]:
    """CC123: the owner's answer from the page or the desk. A Retry or approve on a closable card of a finished prompt
    resumes nothing: the card is closed (``hold``, applied) with the reason; any other answer is written as given."""
    import prompt_asks as pa

    row = next((a for a in pa.load() if a.get("id") == ask_id), None)
    if row and kind != "hold" and _conductor_card(row) and status_of(str(row.get("prompt") or "")) in CLOSE_ON:
        why = f"{row.get('prompt')} is already {status_of(str(row.get('prompt')))}; nothing to retry"
        got = pa.answer(ask_id, why, "hold", now=now)
        pa.mark_applied(ask_id, now=now)
        return got
    return pa.answer(ask_id, text, kind, now=now)


def session_env(ref: str) -> dict[str, str]:
    """The env of every session the conductor starts or resumes. ``CC_CONDUCTOR_PROMPT`` lets ``cc ask`` work before
    the session holds a claim: a resumed copy has a new id, and the claim moves to it a tick later (CC61 live 11-28).
    CC95: the daemon runs the session and does not pass this env on, so ``cc ask`` falls back to ``ref_of_session``."""
    return {"CC_CONDUCTOR": "1", "CC_CONDUCTOR_PROMPT": ref}


def ref_of_session(sid: str | None) -> str | None:
    """CC95: the ref of the one conductor entry that is session ``sid``: by its id, else (an entry's ``sid`` is null
    until the next tick) by the ``-n`` name in the session's own job file. None when no entry or several match."""
    if not sid:
        return None
    sessions = load_state()["sessions"]
    hits = [r for r, e in sessions.items() if sid == e.get("sid") or sid in (e.get("retired") or [])]
    job_dir = os.environ.get("CLAUDE_JOB_DIR")
    if not hits and job_dir:
        try:
            job = json.loads((Path(job_dir) / "state.json").read_text())
        except (OSError, ValueError):
            return None
        if isinstance(job, dict) and job.get("name") and job.get("sessionId") == sid:
            hits = [r for r, e in sessions.items() if e.get("name") == job["name"]]
    return hits[0] if len(hits) == 1 else None


def short_id(sid: Any) -> str:
    """The id ``claude stop`` accepts: the short one (``claude agents --json`` ``id``, the sessionId's first block).
    A full sessionId is refused with "No session matching" (probed 2026-11-27); ``--resume`` takes the full one."""
    return str(sid).split("-")[0]


def _row_for(e: dict[str, Any], agents: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The session's row in ``claude agents --json --all``: its sid, else the newest row under its name that is not
    a retired id (a resume's copy)."""
    if e.get("sid"):
        hit = [a for a in agents if a.get("sessionId") == e["sid"]]
        if hit:
            return hit[0]
    named = [a for a in agents if a.get("name") == e["name"] and a.get("sessionId") not in e.get("retired", [])]
    return max(named, key=lambda a: a.get("startedAt") or 0) if named else None


# --- CC97: stop means stopped ---------------------------------------------------------------------------------------
# 2026-12-02: ``claude stop`` ended sessions but left their background shells (a ux_walk.py with Chrome, a queued
# run_tests.py), reparented to pid 1. They carry the session's id in their environment; the worker itself does not
# (it starts as a spare), so an exact match finds what a stop leaves behind. Never a name pattern, never SIGKILL.

PROC = "/proc"
_kill = os.kill
_sleep = time.sleep
# what is never signalled: a merge, commit, push, deploy or restart (= prompt_ready._LANDS) and a migration
_SENSITIVE = re.compile(r"\bgit\b[^;&|]*\s(?:merge|commit|push|rebase)\b|\bdeploy-run(?!\S)|\brestart_web\.sh\b"
                        r"|\bsystemctl\s+restart\b|\balembic\b|\bflask_migrate\b|\bvault_exec\.sh\b|\bmigrat")


def _ancestors_of_self(proc: str) -> set[int]:
    """This process and its ancestors (the tick never signals itself or what runs it)."""
    out, pid = set(), os.getpid()
    for _ in range(64):
        out.add(pid)
        try:
            ppid = next(int(line.split()[1]) for line in Path(proc, str(pid), "status").read_text().splitlines()
                        if line.startswith("PPid:"))
        except (OSError, StopIteration, ValueError, IndexError):
            ppid = None
        if not ppid:
            break
        pid = ppid
    return out


def session_procs(sid: str, proc: str | None = None) -> list[dict[str, Any]]:
    """[{pid, mb (RSS + swap), cmd}] of every process whose environment has exactly ``CLAUDE_CODE_SESSION_ID=<sid>``."""
    proc = proc or PROC
    want = f"CLAUDE_CODE_SESSION_ID={sid}".encode()
    out = []
    try:
        names = os.listdir(proc)
    except OSError:
        return []
    for name in names:
        if not name.isdigit():
            continue
        d = Path(proc, name)
        try:
            if want not in (d / "environ").read_bytes().split(b"\0"):
                continue
            kb = sum(int(line.split()[1]) for line in (d / "status").read_text().splitlines()
                     if line.startswith(("VmRSS:", "VmSwap:")))
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        except (OSError, ValueError, IndexError):
            continue
        out.append({"pid": int(name), "mb": kb // 1024, "cmd": cmd})
    return sorted(out, key=lambda p: p["pid"])


def end_leftovers(sid: str, proc: str | None = None, kill: Callable[[int, int], None] | None = None,
                  sleep: Callable[[float], None] | None = None, wait_s: float = 5.0) -> dict[str, list[dict[str, Any]]]:
    """TERM each process that carries exactly ``sid`` (not the tick's own line, not a merge/commit/deploy/migration:
    those are ``kept``), wait up to ``wait_s``, and say which ended and which are ``left``."""
    import signal

    proc, kill, sleep = proc or PROC, kill or _kill, sleep or _sleep
    mine = _ancestors_of_self(proc)
    got: dict[str, list[dict[str, Any]]] = {"ended": [], "left": [], "kept": []}
    sent = []
    for p in session_procs(sid, proc):
        if p["pid"] in mine or _SENSITIVE.search(p["cmd"]):
            got["kept"].append(p)
            continue
        try:
            kill(p["pid"], signal.SIGTERM)
        except ProcessLookupError:
            got["ended"].append(p)
            continue
        except PermissionError:
            got["left"].append(p)
            continue
        sent.append(p)

    def alive(pid: int) -> bool:
        try:
            kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    for _ in range(int(wait_s / 0.5)):
        if not any(alive(p["pid"]) for p in sent):
            break
        sleep(0.5)
    for p in sent:
        got["left" if alive(p["pid"]) else "ended"].append(p)
    return got


def leftover_line(got: dict[str, list[dict[str, Any]]]) -> str:
    """The leftovers in words, "" when there were none."""
    parts = []
    if got["ended"]:
        parts.append(f"ended {len(got['ended'])} leftover process{'es' if len(got['ended']) != 1 else ''} "
                     f"({sum(p['mb'] for p in got['ended'])} MB)")
    for key, word in (("kept", "kept"), ("left", "still running")):
        if got[key]:
            what = "; ".join(f"{p['pid']} {p['cmd'][:60]}" for p in got[key][:3])
            parts.append(f"{word} {len(got[key])}: {what}" if key == "kept" else f"{len(got[key])} {word}: {what}")
    return ", ".join(parts)


def stop_session(run: Callable[[list[str], dict[str, str]], tuple[int, str]], bin_: str, sid: str,
                 proc: str | None = None, kill: Callable[[int, int], None] | None = None,
                 sleep: Callable[[float], None] | None = None) -> tuple[int, str, dict[str, list[dict[str, Any]]]]:
    """``claude stop <short id>``, then the processes that still carry exactly ``sid``."""
    rc, text = run([bin_, "stop", short_id(sid)], {})
    return rc, text, end_leftovers(sid, proc, kill, sleep)


JOBS_DIR = Path(os.path.expanduser("~/.claude/jobs"))


def tree_mb(pid: int, tree: dict[int, tuple[int, str]], proc: str | None = None) -> int:
    """RSS + swap of ``pid`` and every descendant (``proc_tree()``), in MB."""
    proc = proc or PROC
    kids: dict[int, list[int]] = {}
    for p, (pp, _) in tree.items():
        kids.setdefault(pp, []).append(p)
    todo, kb, seen = [pid], 0, set()
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        todo += kids.get(p, [])
        try:
            kb += sum(int(line.split()[1]) for line in Path(proc, str(p), "status").read_text().splitlines()
                      if line.startswith(("VmRSS:", "VmSwap:")))
        except (OSError, ValueError, IndexError):
            pass
    return kb // 1024


def in_flight(sid: str, jobs: Path | None = None) -> bool:
    """True when the job's state file shows work in flight (tasks, queued work, an active tempo) or cannot be read."""
    try:
        d = json.loads(((jobs or JOBS_DIR) / short_id(sid) / "state.json").read_text())
    except (OSError, ValueError):
        return True
    f = d.get("inFlight") or {}
    return bool(f.get("tasks") or f.get("queued") or f.get("drainableMonitors")) or d.get("tempo") not in ("idle", None)


def idle_procs(state: dict[str, Any], agents: list[dict[str, Any]], tree: dict[int, tuple[int, str]],
               proc: str | None = None, jobs: Path | None = None) -> dict[str, dict[str, Any]]:
    """CC97: {sid: {mb, in_flight, children}} for each tracked session whose background worker has a process."""
    out = {}
    for e in (state or {}).get("sessions", {}).values():
        row = _row_for(e, agents)
        if not row or not row.get("pid") or row.get("kind") != "background" or not row.get("sessionId"):
            continue
        sid = row["sessionId"]
        out[sid] = {"mb": tree_mb(int(row["pid"]), tree, proc), "in_flight": in_flight(sid, jobs),
                    "children": len(session_procs(sid, proc))}
    return out


def _stop_refusal(sid: str, pid: Any) -> str | None:
    """Why a free must not stop ``sid`` now (CC89's desk check: deploy locks, a merge or commit under its process,
    a half-done merge). ``command_center`` passes the full check (with the restart window) to ``apply``."""
    import prompt_ready as pr

    return pr.stop_refusal(sid, pid, None, [pr.DEPLOY_RUN_LOCK], [str(REPO)])


def _argv_launch(c: dict[str, Any], name: str, path: str, note: str = "") -> list[str]:
    return [_bin(c), "--bg", "-n", name, "--model", c["plan_model"], "--permission-mode", "plan",
            "--settings", c["settings"], f"run {path}" + (f"\n\n{note}" if note else "") + f"\n\n{DONT_ASK_NOTE}"]


def _argv_resume(c: dict[str, Any], sid: str, name: str, stage: str, text: str) -> list[str]:
    model, mode = (c["plan_model"], "plan") if stage == "plan" else (c["build_model"], c["build_mode"])
    effort = ["--effort", c["build_effort"]] if stage != "plan" and c.get("build_effort") else []
    return [_bin(c), "--bg", "--resume", sid, "-n", name, "--model", model, *effort, "--permission-mode",
            mode, "--settings", c["settings"], f"{text}\n\n{DONT_ASK_NOTE}"]


def _argv_fresh(c: dict[str, Any], name: str, path: str, note: str) -> list[str]:
    """CC131: a fresh BUILD session for a prompt whose last session reached its context limit (no plan turn)."""
    effort = ["--effort", c["build_effort"]] if c.get("build_effort") else []
    return [_bin(c), "--bg", "-n", name, "--model", c["build_model"], *effort, "--permission-mode", c["build_mode"],
            "--settings", c["settings"], f"run {path}\n\n{note}\n\n{DONT_ASK_NOTE}"]


def handoff_path(ref: str) -> str:
    """CC131: where a session at its context limit writes its handoff note."""
    return f"/var/tmp/cc-handoff-{ref.replace('/', '-')}.md"


def _resume_for(e: dict[str, Any], ask: dict[str, Any]) -> tuple[str, str] | None:
    """(next stage, text) for an answered ask, None for hold (park)."""
    kind, how, words = ask.get("kind"), ask.get("answer_kind"), str(ask.get("answer") or "").strip()
    if how == "hold":
        return None
    if kind == "plan":
        return ("build", BUILD_GO) if how == "approve" else ("plan", words or "Change the plan.")
    return e["stage"], (words or APPROVED) if how == "approve" else (words or "Change it.")


def start_stop(c: dict[str, Any], guard: str | None, pace: float | None) -> str:
    """Why nothing new starts this tick (the memory guard, the week's pace), "" when starts may go on."""
    if guard:
        return plain_guard(guard)
    if pace is None:
        return "No usage data, so this week's pace is unknown: nothing new starts"
    if pace >= c["pace_stop_pct"]:
        return (f"This week's usage is {pace:.0f}%, at or over the {c['pace_stop_pct']}% limit: "
                "running sessions finish, none start")
    return ""


def candidate_skip(cand: dict[str, Any], c: dict[str, Any], sessions: dict[str, dict[str, Any]],
                   holders: dict[str, str], live: set[str], stop: str | None) -> tuple[str, str]:
    """(why the candidate does not start, "" when it may; the filed gate's line). Every reason but the cap: ``decide``
    adds the server's cap, CC115's ``conduct-pick`` takes the laptop's ``--slots`` instead."""
    ref = cand["ref"]
    holder = holders.get(ref)
    queued = set(c.get("only") or []) | set(c.get("owner_starts") or [])
    auto = c.get("cap_mode") == "auto"
    paid = paid_reason(cand.get("cost")) if auto and ref not in queued and ref not in sessions else ""
    ok, filed = filed_gate(cand)  # CC78: a Start or the queue does not open a filed prompt, only its Accept does
    why = (f"needs owner: {cand['needs_owner']}" if cand.get("needs_owner") else
           "not in `only`" if c.get("only") and ref not in c["only"] and ref not in sessions else
           "costs credits: waits on your Start" if paid else
           filed if not ok and ref not in sessions else
           "auto start is off: waits for your Start" if not c["auto_start"] and ref not in queued
           and ref not in sessions else
           f"tracked ({sessions[ref]['state']})" if ref in sessions else
           f"held by live session {holder[:8]}" if holder and holder in live else
           stop or "")
    if ref in sessions and sessions[ref]["state"] == "parked":
        why = "parked"
    return why, filed


def decide(state: dict[str, Any], inp: dict[str, Any]) -> dict[str, Any]:
    """One tick's actions and the state after them (assuming they succeed; ``apply`` patches failures).

    ``inp``: now, cfg (``config()``), agents (``claude agents --json --all``), asks (``prompt_asks.load()``),
    status/holder ({ref: prompt status / session_id}), live (live session ids), candidates ([{ref, path,
    needs_owner}] in ``cc next --parallel`` order), guard (``slots.guard_reason()``), pace (week %, None = no data),
    plan_files ({sid: plan path}), mem_gb (MemAvailable in GB, None = unread; CC68 auto mode only). Candidates may
    carry ``cost`` (the prompt's cost line). ``out`` also has mode, cap (effective) and ready_waits [{ref, why}].
    """
    c, now = inp["cfg"], inp["now"]
    st = copy.deepcopy(state) if state else {}
    sessions: dict[str, dict[str, Any]] = st.setdefault("sessions", {})
    out: dict[str, Any] = {"actions": [], "rows": [], "next": [], "stops": [], "state": st}
    acts = out["actions"]
    resumes: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, tuple[str, str]]] = []
    if not c.get("enabled"):
        out["stops"].append("Pause all is on: nothing starts and answered sessions wait until you resume")
        for ref, e in sessions.items():
            out["rows"].append({"ref": ref, "sid": e.get("sid"), "stage": e.get("stage"), "state": e.get("state"),
                                "agent": None, "since": e.get("stage_at")})
        out["next"] = [{**cand, "verdict": "skip", "why": "conduct is off"} for cand in inp["candidates"]]
        out["state"] = state if state else {"sessions": {}}
        return out

    asks = inp["asks"]
    waits: list[tuple[float, str, str, dict[str, Any], dict[str, Any], Any]] = []  # CC97: freeable waiting sessions
    for ref, e in list(sessions.items()):
        row = _row_for(e, inp["agents"])
        if row and row.get("sessionId") != e.get("sid"):
            e["sid"] = row["sessionId"]
        sid, status = e.get("sid"), inp["status"].get(ref)
        mine = [a for a in asks if a.get("prompt") == ref and _epoch(a.get("at")) >= e["launched_at"] - 1]
        shut = set()
        for a in mine:  # CC123: a finished prompt's leftover cards close before the waiting branch below
            why = closable(a, status)
            if why:
                acts.append({"do": "close", "ref": ref, "ask_id": a["id"], "why": why})
                shut.add(a["id"])
        mine = [a for a in mine if a["id"] not in shut]
        # CC131: a pre-CC131 "stalled: …" card on an open or on-main prompt closes and the rules below check the session
        # again (on-main: stopped, and a review asked if it never asked one); blocked keeps it (CC123), deployed/done
        # closed it above
        if not e.get("recovered") and status is not None and (status not in FINISHED or status == "on-main"):
            for a in mine:
                if _old_stalled_card(a):
                    acts.append({"do": "close", "ref": ref, "ask_id": a["id"], "why": RECHECKED})
                    shut.add(a["id"])
                    e["stalled"] = False
            mine = [a for a in mine if a["id"] not in shut]
        due = [a for a in mine if a.get("answer_kind") and not a.get("applied_at")]
        if due and status in CLOSE_ON:  # CC123: an answer (a Retry too) on a finished prompt resumes nothing
            for a in due:
                acts.append({"do": "close", "ref": ref, "ask_id": a["id"], "applied_only": True,
                             "why": f"{ref} is already {status}"
                                    + ("" if a.get("answer_kind") == "hold" else "; nothing to retry")})
            due = []
        report = {"ref": ref, "sid": sid, "stage": e["stage"], "agent": (row or {}).get("status"),
                  "since": e["stage_at"]}
        if e["state"] == "parked" and status in CLOSE_ON:  # CC124: dropped; its session stops in ``stop_finished``
            del sessions[ref]
            out["rows"].append({**report, "state": f"finished ({status})"})
            continue
        if e["state"] == "parked":
            out["rows"].append({**report, "state": "parked", **({"why": e["why"]} if e.get("why") else {})})
            continue
        holder = inp["holder"].get(ref)
        if (holder and holder in inp["live"] and holder != sid and holder not in (e.get("retired") or [])
                and status not in FINISHED):  # a finished prompt's copy is stopped and dropped below
            # CC104 (ux/UX18 12-03): another live session holds the prompt, so this copy only duplicates it: parked as
            # a Hold would, whatever the answer, and no "stalled" card is filed for it
            why = f"held by live session {short_id(holder)}"
            acts.append({"do": "park", "ref": ref, "ask_id": due[0]["id"] if due else None, "sid": sid,
                         "argv": [_bin(c), "stop", short_id(sid)] if sid else None, "why": why})
            e.update(state="parked", why=why)
            out["rows"].append({**report, "state": "parked", "why": why})
            continue
        if sid and e.get("retired") and holder != sid and sid in inp["live"]:
            acts.append({"do": "claim", "ref": ref, "sid": sid})
            rec = e.get("recovery")
            if rec and not rec.get("said"):  # CC131: one log line per recovered build, when its copy is claimed
                out.setdefault("recovered", []).append(
                    f"Recovered {ref}: {rec.get('cause')}; resumed once as {short_id(sid)} "
                    f"(was {short_id(rec.get('from'))})")
                rec["said"] = True
        live_sid = sid or (e.get("retired") or [None])[-1]
        if due and live_sid is None:  # answered before the launch shows in `claude agents`: resume next tick
            out["rows"].append({**report, "state": e["state"]})
            continue
        if due:
            ask = due[0]
            nxt = _resume_for(e, ask)
            if nxt is None:
                acts.append({"do": "park", "ref": ref, "ask_id": ask["id"], "sid": sid,
                             "argv": [_bin(c), "stop", short_id(sid)] if sid else None})
                e["state"] = "parked"
                e.pop("why", None)
            else:  # resumed below, once every session is counted: an answer waits for memory like a start does
                e["state"] = "queued"
                resumes.append((ask, e, report, live_sid, nxt))
            report["state"] = e["state"]
            out["rows"].append(report)
            continue
        if any(not a.get("answer_kind") for a in mine):
            e["state"] = "waiting_owner"
            out["rows"].append({**report, "state": "waiting_owner"})
            proc = (inp.get("idle_procs") or {}).get(sid or "")
            if (row and row.get("kind") == "background" and row.get("pid") and row.get("status") == "idle"
                    and proc and not proc.get("in_flight") and not proc.get("children")
                    and sid != inp.get("own_sid")):  # CC97: a process that only waits on its card
                waits.append((min(_epoch(a.get("at")) for a in mine if not a.get("answer_kind")), ref, sid, proc,
                              out["rows"][-1], row.get("pid")))
            continue
        if status in FINISHED:
            if sid:
                acts.append({"do": "stop", "ref": ref, "sid": sid, "argv": [_bin(c), "stop", short_id(sid)]})
            if status == "on-main" and not any(a.get("kind") == "review" for a in mine):
                # CC61 live 11-28: a session that lands without `ask review` would ship unsigned (the owner: sign-off
                # comes before shipping), so the conductor asks for it with the session's last report
                acts.append({"do": "ask", "ref": ref, "sid": sid, "kind": "review", "final_of": sid, "file": None,
                             "text": "landed on main without a review ask (filed by the conductor): sign off before "
                                     "it ships; the session's last report is below"})
            del sessions[ref]
            out["rows"].append({**report, "state": f"finished ({status})"})
            continue
        e["state"] = "working"
        agent_status = (row or {}).get("status")
        mins = (now - e["stage_at"]) / 60
        limit = c["stage_minutes"].get(e["stage"], 180)
        starting = row is None and now - e["stage_at"] < c["launch_grace_s"]
        ask = None
        if e.get("handoff") and not starting and agent_status != "waiting" and (
                agent_status != "busy" or now - float(e["handoff"].get("at") or 0) > c["handoff_minutes"] * 60):
            # CC131: the handoff turn ended (or ran out of time): a fresh build session takes the prompt over
            f = _facts(inp, ref, live_sid)
            plans = [a for a in asks if a.get("prompt") == ref and a.get("kind") == "plan"
                     and a.get("answer_kind") == "approve" and a.get("file")]
            where = ", ".join([f"the handoff note {handoff_path(ref)}",
                               *([f"the approved plan {plans[-1]['file']}"] if plans else []),
                               *([f"branch {f['branch']} in {f['worktree']}"] if f.get("branch") else []),
                               "the prompt's notes and progress"])
            if live_sid:
                acts.append({"do": "stop", "ref": ref, "sid": live_sid, "argv": [_bin(c), "stop", short_id(live_sid)]})
            acts.append({"do": "launch", "ref": ref, "path": e.get("path") or "", "name": e["name"], "fresh": True,
                         "argv": _argv_fresh(c, e["name"], e.get("path") or "", FRESH_NOTE.format(where=where)),
                         "env": session_env(ref)})
            e.update(sid=None, stage="build", state="working", stage_at=now, stalled=False,
                     retired=[*e.get("retired", []), *([live_sid] if live_sid else [])])
            e.pop("handoff", None)
            report["why"] = "context limit: a fresh build session starts"
        elif starting:
            pass
        elif agent_status == "waiting":
            plan = inp["plan_files"].get(sid or "")
            if e["stage"] == "plan" and plan:
                ask = {"kind": "plan", "file": plan, "text": None}
            else:
                ask = {"kind": "question",
                       "text": f"the session is waiting on {row.get('waitingFor') or 'a dialog'}: answer it here"}
        elif agent_status == "busy" and mins <= limit:
            pass
        else:  # CC131: busy past the limit, idle, done or gone: a stall only when it is quiet
            f = _facts(inp, ref, live_sid)
            quiet = float(f.get("quiet_min") if f.get("quiet_min") is not None else 1e9)
            busy = agent_status == "busy"
            how = (f"{e['stage']} turn busy {mins:.0f} min (limit {limit} min), quiet {quiet:.0f} min" if busy else
                   "the session ended its turn with no ask" if row else
                   "the session is not in `claude agents` any more")
            cause = how if busy or f.get("cause", NOT_KNOWN) == NOT_KNOWN else str(f["cause"])
            if quiet < c["quiet_minutes"] or (f.get("in_flight") and quiet < c["in_flight_minutes"]):
                report["why"] = (f"still working: last write {quiet:.0f} min ago"
                                 + (", work in flight" if f.get("in_flight") else "")
                                 + (f" (over the {limit} min limit)" if busy else ""))
            elif f.get("usage_limit") and (inp["pace"] is None or inp["pace"] >= c["pace_stop_pct"]):
                report["why"] = "stopped at the usage limit: resumed once the week's usage allows"
            elif e["stage"] == "build" and status == "pending" and not busy:
                why = "set back to pending by its session"
                acts.append({"do": "park", "ref": ref, "ask_id": None, "sid": sid,
                             "argv": [_bin(c), "stop", short_id(sid)] if sid else None, "why": why})
                e.update(state="parked", why=why)
            elif status is None:  # CC65: an adopted hand session with no prompt: the owner answers it, as before
                ask = {"kind": "question", "text": f"stalled: {how}; it has no prompt. Retry or park?"}
            elif not e.get("recovered") and live_sid:
                fresh = e["stage"] == "build" and int(f.get("context") or 0) > c["recover_fresh_tokens"]
                text = (HANDOFF_TEXT.format(path=handoff_path(ref)) if fresh else
                        RECOVER_PLAN if e["stage"] == "plan" else RECOVER)
                e["state"] = "queued"
                resumes.append(({"id": None, "answered_at": None, "recover": {"cause": cause, "handoff": fresh}},
                                 e, report, live_sid, (e["stage"], text)))
            else:
                rec = e.get("recovery") or {}
                at = (datetime.fromtimestamp(float(rec["at"])).strftime("%m-%d %H:%M") if rec.get("at")
                      else "earlier")
                commit = f.get("commit") or None
                ask = {"kind": "stalled", "cause": cause, "commit": commit,
                       "text": f"stalled: {cause}; last commit {commit or 'none found'}; resumed once at {at}. "
                               "Adopt or Stop?"}
        if ask:
            acts.append({"do": "ask", "ref": ref, "sid": sid, **ask})
            e["state"] = "waiting_owner"
        report["state"] = e["state"]
        out["rows"].append(report)

    working = sum(1 for e in sessions.values() if e["state"] == "working")
    auto = c.get("cap_mode") == "auto"
    mem = inp.get("mem_gb")
    # CC68: auto ramps by one per tick (MemAvailable lags a launch, so the next tick re-reads it) and never stops a
    # running session; ``cap`` = the effective cap, ``room`` = what is free whatever memory says (``ready_waits``)
    cap = min(c["cap_max"], working + 1) if auto else c["cap"]
    low = ""  # CC68: auto's next start needs room for a session and its builder
    if auto and mem is None:
        low = "Memory could not be read: nothing new starts"
    elif auto and mem < c["mem_floor_gb"]:
        low = f"Memory is {mem:.2f} GB, below the {float(c['mem_floor_gb']):.1f} GB floor"
        if waits:  # CC97: the session that has waited longest on its card gives its process back, one per tick
            _, ref, sid, proc, row, pid = min(waits, key=lambda w: w[0])
            acts.append({"do": "free", "ref": ref, "sid": sid, "mb": proc.get("mb"), "pid": pid,
                         "argv": [_bin(c), "stop", short_id(sid)]})
            row["why"] = f"process stopped to free ~{proc.get('mb')} MB; your answer resumes it"
    # 2026-12-02: 30 answers resumed 25 sessions at once. The oldest answer goes first and counts as this tick's start;
    # the others stay ``queued`` with their ask unapplied. The week's pace does not hold them (running work finishes).
    # CC131: the owner's answers go before the conductor's own resumes, which start ``recover_max`` per tick at most
    recovering = 0
    for ask, e, report, live_sid, (stage, text) in sorted(
            resumes, key=lambda r: (bool(r[0].get("recover")), _epoch(r[0].get("answered_at")))):
        rec = ask.get("recover")
        why = plain_guard(inp["guard"]) if inp["guard"] else low
        if not why and working >= max(cap, 1):  # cap 0 = nothing new starts; what runs still finishes, one at a time
            why = f"cap {cap}" + (f" of max {c['cap_max']}" if auto else "") + f" reached ({working} working)"
        if not why and rec and recovering >= c["recover_max"]:
            why = f"recover_max {c['recover_max']} reached: its automatic resume waits for the next tick"
        if why:
            report["why"] = why
            continue
        acts.append({"do": "resume", "ref": report["ref"], "ask_id": ask["id"], "stop": live_sid, "stage": stage,
                     "argv": _argv_resume(c, live_sid, e["name"], stage, text),
                     **({"recover": True, "handoff": rec["handoff"]} if rec else {})})
        e.update(stage=stage, state="working", stage_at=now, stalled=False,
                 retired=[*e.get("retired", []), live_sid], sid=None)
        if rec:  # CC131: the one automatic resume; the next stall files a card
            recovering += 1
            e.update(recovered=1, recovery={"cause": rec["cause"], "at": now, "from": live_sid})
            if rec["handoff"]:
                e["handoff"] = {"at": now}
        else:  # the owner answered: a later stall is resumed once again before it asks
            e["recovered"] = 0
            e.pop("handoff", None)
        report["state"] = "working"
        working += 1
    stop = start_stop(c, inp["guard"], inp["pace"]) or low or None
    if stop:
        out["stops"].append(stop)
    if not c["auto_start"]:  # CC84: never ``stop`` itself: what the owner queued (or adopted) still starts
        out["stops"].append("auto start is off: only prompts you Start will run")
    laptop = c.get("builder_host") == "laptop"
    if laptop:  # CC115: the laptop picks (conduct-pick); this tick starts no candidate
        out["stops"].append("builder host: laptop")
    out.update(mode="auto" if auto else "fixed", cap=cap if auto and not stop else (working if auto else cap),
               ready_waits=[])
    room = (c["cap_max"] if auto else c["cap"]) - working
    # CC70: the refs the owner adopted, before the candidates (an owner press goes first); the `only` queue does not
    # apply (the owner named this ref), the stops and the cap do: a waiting one stays in ``adopt`` for the next tick
    out["adopt"] = []
    keep: list[str] = []
    for ref in list(dict.fromkeys(st.get("adopt") or [])):
        full = (f"auto cap {cap} of max {c['cap_max']} reached ({working} working)" if auto and working >= cap else
                f"cap {c['cap']} reached ({working} working)" if not auto and working >= c["cap"] else "")
        if stop or full:
            keep.append(ref)
            out["adopt"].append({"ref": ref, "verdict": "wait", "why": stop or full})
            continue
        got = (inp.get("adopt") or {}).get(ref)
        plan = (adopt_prompt_plan(got["prompt"], got.get("sessions") or [], got.get("live") or {},
                                  got.get("worktrees") or [], st, c, now) if got else
                {"refuse": f"{ref}: unknown prompt"})
        if "refuse" in plan:
            out["adopt"].append({"ref": ref, "verdict": "refuse", "why": plan["refuse"]})
            continue
        acts.extend(plan["actions"])
        sessions[ref] = plan["entry"]
        working += 1
        out["adopt"].append({"ref": ref, "verdict": "start", "why": "resumes its last session" if plan["how"] ==
                             "resume" else "fresh land-only session"})
    if "adopt" in st or keep:
        st["adopt"] = keep
    for cand in inp["candidates"]:
        ref = cand["ref"]
        why, filed = candidate_skip(cand, c, sessions, inp["holder"], inp["live"], stop)
        cand = {k: v for k, v in cand.items() if k != "text"}  # the body is the gate's input, not a row's
        why = "the laptop is the builder" if laptop else why or (
            f"auto cap {cap} of max {c['cap_max']} reached ({working} working)" if auto and working >= cap else
            f"cap {c['cap']} reached ({working} working)" if not auto and working >= c["cap"] else "")
        if why:
            out["next"].append({**cand, "verdict": "skip", "why": why})
            owner = why in ("parked", "not in `only`") or why.startswith(("needs owner", "costs credits", FILED_WAITS))
            if owner and len(out["ready_waits"]) < room:  # it would start now but for the owner
                out["ready_waits"].append({"ref": ref, "why": why})
            continue
        name = session_name(ref)
        acts.append({"do": "launch", "ref": ref, "path": cand["path"], "name": name,
                     "argv": _argv_launch(c, name, cand["path"]), "env": session_env(ref)})
        sessions[ref] = {"ref": ref, "name": name, "sid": None, "stage": "plan", "state": "working",
                         "launched_at": now, "stage_at": now, "retired": [], "path": cand["path"]}
        working += 1
        out["next"].append({**cand, "verdict": "start", "why": f"next in `cc next` order ({working}/{cap}"
                                                                + (f" of max {c['cap_max']})" if auto else ")")
                                                                + (f" · {filed}" if filed else "")})
    return out


# --- apply ----------------------------------------------------------------------------------------------------------

Run = Callable[[list[str], dict[str, str]], tuple[int, str]]


def apply(out: dict[str, Any], run: Run, now: float, claim: Callable[[str, str], int],
          refuse: Callable[[str, Any], str | None] | None = None) -> list[str]:
    """Run ``out``'s actions; the failures in words (the state is patched so a failed launch is not tracked and a
    failed resume becomes a question ask). CC97: every stop also ends the processes left with that session id, and
    ``out["freed"]`` says what each stop and free gave back; ``refuse`` (sid, pid) -> why not, for a free."""
    import prompt_asks as pa

    st, errors = out["state"], []
    freed: list[str] = out.setdefault("freed", [])
    closed: list[str] = out.setdefault("closed", [])  # CC123: one line per card, in the tick's log

    def stop(ref: str, sid: str, argv0: str, mb: Any = None) -> int:
        rc, text, got = stop_session(run, argv0, sid)
        tail = leftover_line(got)
        if rc != 0:
            freed.append(f"stop {ref} {short_id(sid)} failed (exit {rc}): {' '.join(text.split())[:120]}"
                         + (f"; {tail}" if tail else ""))
        elif mb is not None or tail:
            freed.append(f"{'freed' if mb is not None else 'stopped'} {ref} {short_id(sid)}"
                         + (f" (~{mb} MB, its card stays open)" if mb is not None else "") + (f": {tail}" if tail else ""))
        return rc

    for a in out["actions"]:
        do, ref = a["do"], a["ref"]
        if do == "launch":
            rc, text = run(a["argv"], a["env"])
            if rc != 0 and a.get("fresh"):  # CC131: the old session is stopped already: keep the entry, ask the owner
                errors.append(f"fresh session for {ref} failed (exit {rc}): {text.strip()[:200]}")
                pa.add(ref, None, "question", text=f"fresh session failed (exit {rc}): {text.strip()[:300]}", now=now)
                st["sessions"].get(ref, {})["state"] = "waiting_owner"
            elif rc != 0:
                st["sessions"].pop(ref, None)
                errors.append(f"launch {ref} failed (exit {rc}): {text.strip()[:200]}")
        elif do == "stop":
            stop(ref, a["sid"], a["argv"][0])
        elif do == "close":  # CC123: hold with the reason (an owner's answer stays as written), applied once
            if not a.get("applied_only"):
                pa.answer(a["ask_id"], a["why"], "hold", now=now)
            if pa.mark_applied(a["ask_id"], now=now):
                closed.append(f"closed {ref} {a['ask_id']}: {a['why']}")
        elif do == "ask":
            file = a.get("file") or (final_report(ref, a["final_of"]) if a.get("final_of") else None)
            pa.add(ref, a.get("sid"), a["kind"], text=a.get("text"), file=file, now=now, cause=a.get("cause"),
                   commit=a.get("commit"))
        elif do == "park":
            if a.get("ask_id"):  # CC104: a held copy is parked with no answer too
                pa.mark_applied(a["ask_id"], now=now)
            if a.get("argv"):
                stop(ref, a["sid"], a["argv"][0])
        elif do == "resume":
            if a.get("ask_id") and not pa.mark_applied(a["ask_id"], now=now):  # applied by another tick: exactly once
                continue  # CC70: an adopted resume answers no ask (the adopt list is the once)
            if a.get("stop"):
                stop(ref, a["stop"], a["argv"][0])
            rc, text = run(a["argv"], session_env(ref))
            if rc != 0:
                errors.append(f"resume {ref} failed (exit {rc}): {text.strip()[:200]}")
                if a.get("handoff"):  # CC131: no note was written, so the next tick starts the fresh session anyway
                    continue
                pa.add(ref, a.get("stop"), "question", text=f"resume failed (exit {rc}): {text.strip()[:300]}",
                       now=now)
                st["sessions"].get(ref, {})["state"] = "waiting_owner"
        elif do == "free":
            why = (refuse or _stop_refusal)(a["sid"], a.get("pid"))
            if why:
                freed.append(f"not freed {ref} {short_id(a['sid'])}: {why}")
            else:
                stop(ref, a["sid"], a["argv"][0], a.get("mb"))
        elif do == "claim":
            if claim(ref, a["sid"]) != 0:
                errors.append(f"re-claim {ref} for {a['sid'][:8]} refused (retried next tick)")
    return errors


def _bin(c: dict[str, Any]) -> str:
    return c.get("claude_bin") or "claude"


# --- adopt (CC65) ---------------------------------------------------------------------------------------------------

ADOPTED = ("Your terminal is gone; the conductor adopted you (CC65). Carry on; anything you need from the owner goes "
           "through `cc ask` now.")


def proc_tree() -> dict[int, tuple[int, str]]:
    """CC65: {pid: (ppid, comm)} for every process, from one ``ps`` ({} when ``ps`` fails)."""
    try:
        r = subprocess.run(["ps", "-eo", "pid=,ppid=,comm="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out: dict[int, tuple[int, str]] = {}
    for line in r.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            out[int(parts[0])] = (int(parts[1]), parts[2].strip())
    return out


def ss_text() -> str | None:
    """CC65: ``ss -tnpoi`` over the established sockets (``/usr/sbin`` is not on every PATH); None when unreadable."""
    exe = os.environ.get("CC_SS_BIN") or ("/usr/sbin/ss" if os.path.exists("/usr/sbin/ss") else shutil.which("ss"))
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-H", "-tnpoi", "state", "established"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def ssh_tmux(tree: dict[int, tuple[int, str]], pid: int) -> tuple[list[int], bool]:
    """``(sshd-session pids, under tmux)`` among ``pid``'s ancestors. ``tree``: {pid: (ppid, comm)} from one ``ps``.
    A hand session runs ``sshd → sshd-session (priv) → sshd-session (user) → bash → claude``; inside tmux its
    ancestors are ``tmux: server`` and pid 1 instead (the tmux server is daemonised)."""
    sshd, tmux, seen, p = [], False, set(), tree.get(pid, (0, ""))[0]
    while p and p not in seen and p in tree:
        seen.add(p)
        ppid, comm = tree[p]
        if comm == "sshd-session":
            sshd.append(p)
        elif comm.startswith("tmux"):
            tmux = True
        p = ppid
    return sshd, tmux


def _ss_entries(text: str) -> list[str]:
    """``ss -tnpoi`` output joined into one string per socket (its detail lines start with whitespace)."""
    out: list[str] = []
    for line in text.splitlines():
        if line[:1].isspace() and out:
            out[-1] += " " + line.strip()
        elif line.strip():
            out.append(line.strip())
    return out


def peer_state(ss_text: str | None, sshd_pids: list[int]) -> dict[str, Any]:
    """Whether a hand session's SSH peer still answers: ``none`` (not under SSH), ``gone`` (its sshd-session holds no
    established socket), ``dead`` (the socket is retransmitting, 3+ times, and nothing was ACKed for 60 s+) or
    ``answers``. An idle link ACKs nothing because nothing is sent, so a dead laptop behind an idle session reads as
    ``answers`` until the 2 h TCP keepalive notices: only ``--force`` adopts it. Unreadable ``ss`` = ``answers``."""
    if not sshd_pids:
        return {"state": "none", "lastack_s": None}
    if ss_text is None:
        return {"state": "answers", "lastack_s": None, "why": "ss could not be read"}
    pids = {f"pid={p}," for p in sshd_pids}
    for e in _ss_entries(ss_text):
        if not any(p in e for p in pids):
            continue
        m = re.search(r"\blastack:(\d+)", e)
        ack = int(m.group(1)) / 1000 if m else None
        t = re.search(r"timer:\(on,[^,]*,(\d+)\)", e)
        b = re.search(r"\bbackoff:(\d+)", e)
        tries = max(int(t.group(1)) if t else 0, int(b.group(1)) if b else 0)
        dead = tries >= 3 and ack is not None and ack >= 60
        return {"state": "dead" if dead else "answers", "lastack_s": ack}
    return {"state": "gone", "lastack_s": None}


def adopt_plan(session: dict[str, Any], proc: dict[str, Any] | None, peer: dict[str, Any],
               conduct_state: dict[str, Any], force: bool, cfg: dict[str, Any] | None = None,
               now: float = 0.0) -> dict[str, Any]:
    """CC65: what ``cc adopt`` does for one hand session, or ``{"refuse": why}``. Pure.

    ``session``: sid, ref/path/status of the open prompt it holds (None: no prompt), has_plan (a plan file names the
    sid), cwd (where it started), kind (``interactive`` | ``bg``). ``proc``: None when no process runs it, else
    {pid, count} (count: live processes holding the sid). ``peer``: ``peer_state()``. ``force``: the owner's words
    were checked. Returns {ref, actions: [{do: stop, pid}?, {do: resume, argv, env}], entry}: the entry is the
    ``sessions[ref]`` row ``decide`` writes for a launch, with ``retired: [old sid]`` so the next tick finds the
    resumed copy by name, ``sid: None`` and ``adopted: True``; it counts toward the cap like any working session."""
    c = cfg or config(None)
    st = conduct_state or {}
    sid = str(session.get("sid") or "")
    sessions = st.get("sessions") or {}
    own = {str(x) for e in sessions.values() for x in [e.get("sid"), *(e.get("retired") or [])] if x}
    ref = session.get("ref") if session.get("status") not in (None, *FINISHED) else None
    if not sid:
        return {"refuse": "no session id"}
    if sid in own:
        return {"refuse": f"{short_id(sid)} is the conductor's session already: nothing to adopt"}
    if session.get("kind") == "bg":
        return {"refuse": f"{short_id(sid)} is a background session (`claude agents` runs it): nothing to adopt"}
    if ref and ref in sessions:
        return {"refuse": f"the conductor tracks {ref} already ({sessions[ref].get('state')}): "
                          f"`conduct remove {ref}` or let it finish first"}
    cwd = str(session.get("cwd") or "")
    if cwd and os.path.realpath(cwd) != os.path.realpath(str(c["cwd"])):
        return {"refuse": f"it started in {cwd}, the conductor resumes from {c['cwd']} (transcripts are per folder): "
                          f"resume it by hand from a Claude Code session opened in {cwd} (`/resume {sid}`)"}
    if proc and int(proc.get("count") or 1) > 1:
        return {"refuse": f"{proc['count']} processes hold {short_id(sid)}: stop the extra ones by hand first"}
    alive = proc is not None
    state = peer.get("state")
    if alive and not force and state in ("answers", "none"):
        where = ("its SSH link still answers" if state == "answers" else
                 "it does not run under SSH (tmux, or a local terminal: attach to it instead)")
        ack = peer.get("lastack_s")
        return {"refuse": f"{short_id(sid)} is running and {where}"
                          + (f" (last ACK {ack:.0f} s ago)" if ack is not None and state == "answers" else "")
                          + ". An idle link to a dead laptop looks alive for up to 2 h: if the owner says its "
                            "terminal is gone, `--force \"<the owner's words>\"`"}
    if ref:
        stage = "plan" if session.get("status") == "pending" or not session.get("has_plan") else "build"
        text = ADOPTED
    else:
        ref, stage, text = f"adopt/{short_id(sid)}", "question", ADOPTED  # `cc ask` files under this ref
    name = session_name(ref)
    acts: list[dict[str, Any]] = []
    if alive:
        acts.append({"do": "stop", "pid": int(proc["pid"]), "sid": sid})
    acts.append({"do": "resume", "argv": _argv_resume(c, sid, name, stage, text), "env": session_env(ref)})
    entry = {"ref": ref, "name": name, "sid": None, "stage": stage, "state": "working", "launched_at": now,
             "stage_at": now, "retired": [sid], "path": session.get("path"), "adopted": True}
    return {"ref": ref, "actions": acts, "entry": entry}


# --- adopt a stuck prompt (CC70) -------------------------------------------------------------------------------------

ADOPTABLE = ("on-branch", "running")  # on-branch = the board's "landing"; running with no live holder = stalled
WORKTREES = "/var/lib/neurogen-worktrees/"


def _worktree_for(prompt: dict[str, Any], worktrees: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The prompt's worktree: one whose path or branch its notes name (newest mention wins, longest name first), else
    one whose folder name starts with ``<module>-<id>`` (``ops-cc70-…``)."""
    text = str(prompt.get("text") or "")
    named = [(max(text.rfind(str(w.get("path") or "")), text.rfind(str(w.get("branch") or "") or "\0")), w)
             for w in worktrees if str(w.get("path") or "").startswith(WORKTREES)]
    hits = [(at, len(str(w.get("path"))), w) for at, w in named if at >= 0]
    if hits:
        return max(hits, key=lambda h: (h[0], h[1]))[2]
    mod, _, ident = str(prompt.get("ref") or "").partition("/")
    stem = f"{mod}-{ident}".lower()
    base = lambda w: os.path.basename(str(w.get("path") or "").rstrip("/")).lower()  # noqa: E731
    by_name = [w for w in worktrees if base(w) == stem or base(w).startswith(stem + "-")]
    return by_name[0] if len(by_name) == 1 else None


def land_note(branch: str | None, worktree: str | None) -> str:
    """CC70: the one line a fresh adopted session gets after ``run <path>``."""
    where = (f"It is on-branch at `{branch}` in `{worktree}`." if branch else
             "It is on-branch: find its branch and worktree in its notes and commits.")
    return (f"The conductor adopted this prompt (CC70): its last session is gone. {where} Read its notes; land and "
            "prove it, rebuild nothing (no new build commits for work already on the branch).")


def adopt_prompt_plan(prompt: dict[str, Any] | None, sessions: list[dict[str, Any]], live: Any,
                      worktrees: list[dict[str, Any]], conduct_state: dict[str, Any],
                      cfg: dict[str, Any] | None = None, now: float = 0.0) -> dict[str, Any]:
    """CC70: what adopting one stuck prompt does, or ``{"refuse": why}``. Pure.

    ``prompt``: ref, path, status, session_id, text (its notes/progress: where its worktree is named); None =
    unknown. ``sessions``: its sessions oldest first, each {sid, transcript (the file exists), cwd, has_plan, kind}.
    ``live``: {sid: {tty}} (or a set) of live sessions. ``worktrees``: [{path, branch}]. Resumes the newest session
    with a transcript through CC65's ``adopt_plan``; when none can be resumed here, a fresh plan-mode launch told to
    land the branch. Returns {ref, how: resume|fresh, actions, entry, branch, worktree}; each action has ``ref`` and
    ``adopt: True``, and the entry ``adopted: True``."""
    c = cfg or config(None)
    if not prompt:
        return {"refuse": "unknown prompt"}
    ref, status = str(prompt.get("ref") or ""), prompt.get("status")
    if status not in ADOPTABLE:
        return {"refuse": f"{ref} is {status}: only an on-branch (landing) or stalled running prompt is adopted"
                          + (" (a pending one starts with Start)" if status == "pending" else "")}
    holder = str(prompt.get("session_id") or "")
    if holder and holder in live:
        tty = ((live.get(holder) or {}).get("tty") if isinstance(live, dict) else None) or "terminal unknown"
        return {"refuse": f"{ref} is held by live session {short_id(holder)} ({tty}): answer it there"}
    tracked = (conduct_state or {}).get("sessions") or {}
    if ref in tracked:
        return {"refuse": f"the conductor tracks {ref} already ({tracked[ref].get('state')})"}
    wt = _worktree_for(prompt, worktrees)
    branch, worktree = (wt.get("branch") or None, wt.get("path")) if wt else (None, None)
    for s in reversed(sessions):
        if not s.get("transcript") or not s.get("sid") or str(s["sid"]) in live:
            continue
        plan = adopt_plan({"sid": s["sid"], "ref": ref, "path": prompt.get("path"), "status": status,
                           "has_plan": bool(s.get("has_plan")), "cwd": s.get("cwd"), "kind": s.get("kind")},
                          None, {"state": "gone"}, conduct_state, False, c, now)
        if "refuse" not in plan:
            acts = [{**a, "ref": ref, "adopt": True, "stop": None} for a in plan["actions"]]
            return {"ref": ref, "how": "resume", "actions": acts, "entry": plan["entry"], "branch": branch,
                    "worktree": worktree}
        break  # the newest one decides: an older transcript is older work
    name = session_name(ref)
    path = str(prompt.get("path") or "")
    act = {"do": "launch", "ref": ref, "path": path, "name": name, "adopt": True,
           "argv": _argv_launch(c, name, path, land_note(branch, worktree)), "env": session_env(ref)}
    entry = {"ref": ref, "name": name, "sid": None, "stage": "plan", "state": "working", "launched_at": now,
             "stage_at": now, "retired": [], "path": path, "adopted": True}
    return {"ref": ref, "how": "fresh", "actions": [act], "entry": entry, "branch": branch, "worktree": worktree}


def command_line(a: dict[str, Any]) -> str:
    """One action in words, for the report and ``--dry-run``."""
    import shlex

    if a["do"] == "launch":
        env = " ".join(f"{k}={v}" for k, v in a["env"].items())
        return f"launch {a['ref']}: {env} {shlex.join(a['argv'])}"
    if a["do"] == "resume" and a.get("adopt"):
        return f"adopt {a['ref']} ({a['do']}): {shlex.join(a['argv'])}"
    if a["do"] == "resume":
        how = ("recover: handoff" if a.get("handoff") else "recover") if a.get("recover") else f"ask {a['ask_id']}"
        return (f"resume {a['ref']} ({how}): {a['argv'][0]} stop {short_id(a['stop'])}; "
                f"{shlex.join(a['argv'])}")
    if a["do"] == "stop":
        return f"stop {a['ref']}: {shlex.join(a['argv'])}"
    if a["do"] == "park":
        return f"park {a['ref']} ({a['why']})" if a.get("why") else f"park {a['ref']} (ask {a['ask_id']} held)"
    if a["do"] == "claim":
        return f"re-claim {a['ref']} for {a['sid']}"
    if a["do"] == "close":  # CC123
        return f"close {a['ref']} ask {a['ask_id']}: {a['why']}"
    if a["do"] == "free":
        return f"free {a['ref']} (~{a.get('mb')} MB, waits on its card): {shlex.join(a['argv'])}"
    return f"ask {a['kind']} {a['ref']}: {a.get('file') or a.get('text')}"
