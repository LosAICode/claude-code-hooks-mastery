"""deploy-plan, proofs and next: what to do next, read from the prompts, the tracker, git and the unit map.

Read-only: it reads files, git, (through ``prompt_deploy``) ``systemctl show`` and the config's read-only
``prod_revision`` query (``alembic_version``); it never restarts a unit,
applies a migration, writes a file or starts a session. The project's own deploy steps (guards, restart commands,
proofs, the migrations folder) come from the ``deploy`` block of the unit map, never from this code.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

import prompt_center as pc
import prompt_deploy as pd
import prompt_issues as pi

BUSY = ("running", "on-branch")
_FREE = re.compile(r"\b(?:no|0|zero)[\s-]+(?:AI\s+)?(?:credits?|cr)\b|\bno\b[^;,.()]*\bbuilds?\b", re.IGNORECASE)
_PAID = re.compile(r"\$\s?\d|\bcredits?\b|\d\s*cr\b|\bbuilds?\b|\bpaid\b", re.IGNORECASE)
_DOLLARS = re.compile(r"\$\s?(\d+(?:\.\d+)?)")
# CC46: "(a paid live proof goes to the owner first)", "any paid step named here needs the owner's OK first", "a paid
# line goes to the owner": a paid step that is the owner's call, not what this proof costs (the owner item, if any,
# is in needs_owner)
_OWNERS_PAID = re.compile(r"\([^()]*\bpaid\b[^()]*\bowner\b[^()]*\)|[^;.()]*\bpaid\b[^;.()]*\bowner\b[^;.()]*",
                          re.IGNORECASE)
# CC46: what only the owner can do for the proof: an owed call, a key into the vault, an owner(-approved) build, an OK
_OWNER_ITEM = re.compile(r"\bOWED,?\s+waits on (?:the )?owner\b|\bowner OKs?\b|\bowner[- ]approved build\b"
                         r"|\bkeys? (?:in|into|to) the vault\b|\bby the owner\b|\bowner'?s action\b", re.IGNORECASE)
# CC46: a recorded proof: "LIVE 11-13 …: 10/10 PASS", a proof sweep's "PS20261112 …", "proven live"; a FAIL in it or
# a part still owed is not one
_PROVED = re.compile(r"\bLIVE\b[^\n]*?\bPASS\b|\bPS20\d{6}\b|\bproven live\b")
_NOT_PROVED = re.compile(r"\bFAIL(?:ED|S)?\b|\bproof owed\b|^\s*OWED\b", re.IGNORECASE)
_ANSWERED = re.compile(r"answered\b", re.IGNORECASE)  # command_center.ANSWERED: "answered 10-29: …" asks nothing
_NO_ASK = re.compile(r"(?:no|none|false|-|—)\s*(?:$|[(:;,.])", re.IGNORECASE)
RANKS = ("proved", "free", "unknown", "paid", "owner")
# CC128: what kind of proof it is: a probe a script runs, a free check by hand, a paid one, the owner's, or one that
# waits for something to happen. ``proof_class:`` in the frontmatter names it; else ``proof_class`` guesses.
PROOF_CLASSES = ("free-cmd", "free-hand", "paid", "owner", "event")
_CLASS_RANK = {"free-cmd": "free", "free-hand": "free", "paid": "paid", "owner": "owner"}  # event: rank as guessed
_FREE_LINE = re.compile(r"\s*free\s*[:,;]", re.IGNORECASE)  # CC128: "free: the next conductor build resume's …"
_EVENT = re.compile(r"\bthe next\b|\bnext nightly\b|\bnext real charge\b", re.IGNORECASE)
COST_RANKS = ("free", "unknown", "paid")
_ID = r"[A-Z]{0,3}\d+[a-z]?(?:-\d+)?"
# "Run last." / "Run after A01/A02" in a prompt's body; a quoted mention ("run last") is not a hint
_RUN_LAST = re.compile(r"(?<![\"“'\w])Run last\b")
_REF = rf"(?:[a-z][a-z-]*/)?{_ID}"  # CC48: `crm/CRM6` names another module's prompt
_RUN_AFTER = re.compile(rf"(?<![\"“'\w])Run after\s+({_REF}(?:\s*(?:/|,|and|&)\s*{_REF})*)")
_TICKED = re.compile(r"`([^`\s]+)`")


def _git(repo: str | Path, *args: str) -> str | None:
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def body_of(p: pc.Prompt) -> str:
    try:
        return pc.parse_frontmatter(p.path.read_text(errors="replace"))[1]
    except OSError:
        return ""


def _as_list(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value] if value not in (None, "") else []
    return [str(v).strip() for v in values if str(v).strip()]


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("true", "yes", "1", "y")


# --- proofs ---------------------------------------------------------------------------------------------


def cost_rank(text: Any) -> tuple[int, float]:
    """(0 free | 1 unknown | 2 paid, the largest $ amount named). "no AI credits", "0 credits", "0 cr", "NO build"
    are free; a paid step that goes to the owner first ("a paid live proof goes to the owner first") is not this
    proof's cost (CC46)."""
    t = str(text or "").strip()
    if not t:
        return 1, 0.0
    rest = _FREE.sub("", _OWNERS_PAID.sub("", t))
    if not _PAID.search(rest):
        return 0, 0.0
    return 2, max((float(x) for x in _DOLLARS.findall(rest)), default=0.0)


def needs_owner_item(meta: dict[str, Any]) -> str:
    """The prompt's ``needs_owner`` text when it asks the owner something. "no", "no (the live proof is …)",
    "none", empty: "". "No social keys in the vault …" is an ask (a sentence, not the answer "no")."""
    v = str(meta.get("needs_owner") or "").strip()
    return "" if not v or _NO_ASK.match(v) or _ANSWERED.match(v) else v


def proof_rank(cost: Any, proof: Any, meta: dict[str, Any] | None = None) -> tuple[str, float, str]:
    """CC46: (rank, dollars, owner item) of a deployed prompt's proof.

    ``proved``: the proof line records a pass (``LIVE … PASS``, ``PS2026…``, ``proven live``) with no FAIL and no part
    still owed: ready to close, or to close with ``--carry`` when an owner item is left. ``owner``: only the owner can
    move it (``OWED, waits on owner``, ``needs_owner`` set, a vault key, an owner build or OK). Else the cost ranks:
    ``free`` (0 credits, the paid steps that go to the owner first left out), ``unknown`` (nothing said), ``paid``.
    """
    cost_t, proof_t = str(cost or "").strip(), str(proof or "").strip()
    owner = needs_owner_item(meta or {})
    if not owner:
        m = _OWNER_ITEM.search(_OWNERS_PAID.sub("", f"{cost_t} ; {proof_t}"))
        owner = m.group(0) if m else ""
    if _PROVED.search(proof_t) and not _NOT_PROVED.search(proof_t):
        return "proved", 0.0, owner
    rank, dollars = cost_rank(" ; ".join(x for x in (cost_t, proof_t) if x))
    explicit = _CLASS_RANK.get(str((meta or {}).get("proof_class") or "").strip())  # CC128: the key sets the rank
    if explicit:
        return explicit, dollars if explicit == "paid" else 0.0, owner if explicit == "owner" else ""
    if owner:
        return "owner", 0.0, owner
    if _FREE_LINE.match(proof_t):  # CC128: "free: …" is free, whatever word follows (`build`)
        return "free", 0.0, ""
    return COST_RANKS[rank], dollars, ""


def proof_class(meta: dict[str, Any], rank: str, proof_text: Any) -> tuple[str, bool]:
    """CC128: (class, explicit). The ``proof_class:`` key when it is one of ``PROOF_CLASSES``; else a guess: rank
    owner or paid, a ``proof_cmd`` (free-cmd), a proof that waits for something to happen (event), else free-hand."""
    key = str(meta.get("proof_class") or "").strip()
    if key in PROOF_CLASSES:
        return key, True
    if rank in ("owner", "paid"):
        return rank, False
    if str(meta.get("proof_cmd") or "").strip():
        return "free-cmd", False
    return ("event" if _EVENT.search(str(proof_text or "")) else "free-hand"), False


def done_when_live(body: str) -> str:
    """The first top-level bullet of the ``Done when`` section that says "live", joined onto one line."""
    m = re.search(r"^#+\s*Done when\b.*$", body, re.MULTILINE | re.IGNORECASE)
    if not m:
        return ""
    section = body[m.end():]
    nxt = re.search(r"^#+\s", section, re.MULTILINE)
    bullets: list[list[str]] = []
    cur: list[str] | None = None
    for line in (section[:nxt.start()] if nxt else section).splitlines():
        if re.match(r"[-*]\s+", line):
            cur = [line[1:].strip()]
            bullets.append(cur)
        elif cur is not None and line[:1] in (" ", "\t") and line.strip():
            cur.append(line.strip())
        elif not line.strip():
            cur = None
    return next((" ".join(b) for b in bullets if re.search(r"\blive\b", " ".join(b), re.IGNORECASE)), "")


def proof_row(p: pc.Prompt) -> dict[str, Any]:
    """What proves the prompt: its ``proof:`` line, else the Done-when live bullet; ranked by ``proof_rank`` (CC46)."""
    proof = str(p.meta.get("proof") or "").strip()
    cost = str(p.meta.get("cost") or "").strip()
    rank, dollars, owner = proof_rank(cost, proof, p.meta)
    shown = proof or done_when_live(body_of(p))
    cls, explicit = proof_class(p.meta, rank, shown)
    return {"module": p.module, "id": p.id, "name": p.name, "rel": p.rel, "status": p.status,
            "proof": shown, "source": "proof" if proof else "done-when",
            "cost": cost, "rank": rank, "dollars": dollars, "deployed": p.meta.get("deployed"),
            "class": cls, "class_explicit": explicit,
            "owner_item": owner, "carry": rank == "proved" and bool(owner),
            "auto": bool(str(p.meta.get("proof_cmd") or "").strip())}  # CC47: deploy-run runs it


def proofs(prompts: list[pc.Prompt]) -> list[dict[str, Any]]:
    """Deployed prompts (live, not proven yet): proved (ready to close) first, then free, unknown, paid (cheapest
    first), owner last; then the longest deployed."""
    rows = [proof_row(p) for p in prompts if p.status == "deployed"]
    return sorted(rows, key=lambda r: (RANKS.index(r["rank"]), r["dollars"], pc._parse_iso(r["deployed"]) or 0, r["rel"]))


# --- flow (CC46) ----------------------------------------------------------------------------------------

FLOW = ("building", "landing", "waits deploy", "proving", "owner to-do", "ready to close")
FLOW_NEXT = {"building": "a session (next, run)", "landing": "its session lands it (or Stalled)",
             "waits deploy": "a deploy window or the owner's OK", "proving": "the proof sweep (CC47: deploy-run)",
             "owner to-do": "the owner", "ready to close": "a session: set done (--carry for an owner item)"}
OWNER_TODO_KIND = "owner-todo"
WAITS_DEPLOY = ("on-main", "deployed")  # CC46: Top words these by what they wait on, never with a `run` line
# CC55 (owner 11-23: "some for over 7 days, it's unacceptable"): a stage held longer than this is late (⚠)
LATE_S = {"landing": 3 * 86400, "waits deploy": 86400}


def is_late(stage: str, age_s: float | None) -> bool:
    """CC55 Do 6: a landing past 3 days, a waits-deploy past 1 day."""
    limit = LATE_S.get(stage)
    return limit is not None and age_s is not None and age_s > limit


def flow_stage(p: pc.Prompt, rank: str | None = None) -> str | None:
    """CC46: the one stage of an open prompt (None when it is closed). ``rank``: its ``proof_rank`` when deployed."""
    st = p.status
    if st in pc.CLOSED:
        return None
    if st == "blocked":
        owner = str(p.meta.get("kind") or "") == OWNER_TODO_KIND or needs_owner_item(p.meta)
        return "owner to-do" if owner else "building"
    if st == "on-branch":
        return "landing"
    if st == "on-main":
        return "waits deploy"
    if st == "deployed":
        rank = rank or proof_row(p)["rank"]
        return {"proved": "ready to close", "owner": "owner to-do"}.get(rank, "proving")
    return "building"  # pending, running


def _since(p: pc.Prompt) -> float | None:
    stages = p.meta.get("stages") if isinstance(p.meta.get("stages"), dict) else {}
    return pc._parse_iso(stages.get(p.status)) or pc._parse_iso(p.meta.get("updated"))


def flow(view: Any, module: str | None = None) -> dict[str, Any]:
    """CC46: every open prompt in exactly one stage, each stage with its count, its oldest age and who acts next."""
    by: dict[str, list[dict[str, Any]]] = {s: [] for s in FLOW}
    for p in view.prompts:
        if p.legacy or not p.has_frontmatter or (module and p.module != module):
            continue
        row = proof_row(p) if p.status == "deployed" else None
        stage = flow_stage(p, row["rank"] if row else None)
        if stage is None:
            continue
        since = _since(p)
        by[stage].append({"module": p.module, "id": p.id, "name": p.name, "rel": p.rel, "status": p.status,
                          "title": p.title, "since": since, "age_s": (view.now - since) if since else None,
                          "rank": row["rank"] if row else "", "owner_item": (row or {}).get("owner_item")
                          or needs_owner_item(p.meta), "parent": str(p.meta.get("parent") or "")})
    stages = []
    for s in FLOW:
        items = sorted(by[s], key=lambda r: (r["since"] is None, r["since"] or 0, r["rel"]))
        ages = [r["age_s"] for r in items if r["age_s"] is not None]
        stages.append({"stage": s, "count": len(items), "oldest_s": max(ages) if ages else None,
                       "next": FLOW_NEXT[s], "items": items})
    return {"total": sum(x["count"] for x in stages), "stages": stages}


# --- deploy-plan -----------------------------------------------------------------------------------------


_REVISION = re.compile(r"^revision\s*(?::[^=\n]*)?=\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
_DOWN = re.compile(r"^down_revision\s*(?::[^=\n]*)?=\s*(\([^)]*\)|\[[^\]]*\]|.+)$", re.MULTILINE)
_QUOTED = re.compile(r"['\"]([^'\"]+)['\"]")


def revision_of(text: str) -> tuple[str | None, list[str]]:
    """(revision, down_revisions) of an Alembic file, parsed (never imported); a merge has several downs, its tuple
    over several lines (live 11-01: NeuroGenServer's reconcile_20260520, read as no downs, made 4 heads of one)."""
    rev, down = _REVISION.search(text or ""), _DOWN.search(text or "")
    return (rev.group(1) if rev else None), (_QUOTED.findall(down.group(1)) if down else [])


def applied_revisions(files: dict[str, str], heads: str | list[str]) -> set[str]:
    """Every revision at or below the heads (``alembic_version``), walking ``down_revision`` through ``files``
    ({name: text}). A head no file defines: nothing (the walk can't vouch for anything)."""
    graph = {}
    for text in files.values():
        rev, downs = revision_of(text)
        if rev:
            graph[rev] = downs
    todo = [h for h in ([heads] if isinstance(heads, str) else heads) if h in graph]
    seen: set[str] = set()
    while todo:
        rev = todo.pop()
        if rev not in seen:
            seen.add(rev)
            todo += [d for d in graph.get(rev, []) if d in graph]
    return seen


def prod_revision(command: str | None, run: Any = subprocess.run) -> list[str] | None:
    """The heads ``alembic_version`` holds now, from the config's read-only query; None when unset or it fails."""
    if not command:
        return None
    try:
        p = run(command, shell=True, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    heads = [line.strip() for line in (p.stdout or "").splitlines() if line.strip()]
    return heads if p.returncode == 0 and heads else None


def migration_files(repo: str | Path, mig_dir: str) -> dict[str, str]:
    folder = Path(repo) / mig_dir
    out = {}
    for f in sorted(folder.glob("*.py")) if folder.is_dir() else []:
        try:
            out[str(f.relative_to(repo))] = f.read_text(errors="replace")
        except OSError:
            pass
    return out


def deploy_plan(prompts: list[pc.Prompt], umap: dict[str, Any], history: pd.History,
                prod: list[str] | None = None, repo: str | Path | None = None,
                only: set[str] | None = None) -> dict[str, Any]:
    """Prompts to ship (on-main, or deployed with a commit not live yet), their units, migrations, guards, steps.

    ``prod``: the heads ``alembic_version`` holds; a migration at or below them is marked ``in_prod`` (live 10-31:
    the R4b/R5 migrations were listed to apply by hand while prod was already at r5).

    ``only`` (CC32): the prompt rels to plan (the view's restart plan); None = all of them."""
    results = pd.check(prompts, umap, history, only=only)
    picked = sorted((e for e in results if e["status"] == "on-main" or e["state"] in ("half", "waiting")),
                    key=lambda e: e["rel"])
    dep = umap.get("deploy") or {}
    groups = umap.get("groups") or {}
    units = {u for e in picked for u in e["waits"]}
    mig_dir = str(dep.get("migrations") or "").rstrip("/")
    # a migration ran at boot once every unit ITS commit needs started after that commit landed (live 10-31: R4's
    # migration ran at the 10:53 boot while a later fix of R4 still waited on web): listed apart, not to apply again
    def booted(e: dict[str, Any], c: dict[str, Any]) -> bool:
        return e["state"] == "live" or bool(c["needs"]) and all((e["starts"].get(u) or 0) >= c["landed"] for u in c["needs"])

    files = migration_files(repo, mig_dir) if prod and repo and mig_dir else {}
    applied = applied_revisions(files, prod) if files else set()
    # one row per file, from the newest commit that touched it (CC12, live 11-01: R3's migration read as "to apply"
    # from one commit and "ran at boot" from another); with prod read, alembic_version decides and the boot guess
    # only stands in when it can't be read
    by_file: dict[str, dict[str, Any]] = {}
    for e in picked:
        for c in e["commits"]:
            if c.get("repo"):
                continue
            for f in c.get("files") or []:
                if not (mig_dir and f.startswith(mig_dir + "/")):
                    continue
                old = by_file.get(f)
                if old is None or c["landed"] >= old["landed"]:
                    in_prod = revision_of(files.get(f, ""))[0] in applied if applied else False
                    by_file[f] = {"module": e["module"], "id": e["id"], "sha": c["sha"], "file": f,
                                  "applied_at_boot": False if prod else booted(e, c), "in_prod": in_prod,
                                  "landed": c["landed"]}
    migrations = [{k: v for k, v in m.items() if k != "landed"} for m in by_file.values()]
    restart, ready = dep.get("restart") or {}, dep.get("ready") or {}
    order = list(dep.get("order") or pd.compact(list(umap.get("order") or []), umap))
    order += [u for u in sorted(units) if u not in {m for n in order for m in groups.get(n, [n])}]
    steps = []
    for name in order:
        members = groups.get(name, [name])
        if not any(u in units for u in members):
            continue
        own = restart.get(name)
        default = str(restart.get("*") or "systemctl restart {unit}")
        commands = [str(own).replace("{unit}", name)] if own else [default.replace("{unit}", u) for u in members]
        proof = ([str(c).replace("{unit}", u) for u in members for c in dep.get("proof") or []]
                 + [str(ready[u]) for u in members if u in ready] + [str(c) for c in dep.get("after_each") or []])
        steps.append({"unit": name, "units": members, "commands": commands, "proof": proof,
                      "guards": [g for g in dep.get("guards") or [] if name in (g.get("before") or [])
                                 or any(u in (g.get("before") or []) for u in members)]})
    by_rel = {p.rel: p for p in prompts}
    untested = [{"module": e["module"], "id": e["id"], "rel": e["rel"], "why": why}
                for e in picked if e["rel"] in by_rel for why in [untested_why(by_rel[e["rel"]], e, history)] if why]
    return {"prompts": picked, "units": sorted(units), "migrations": migrations, "migrate": dep.get("migrate"),
            "untested": untested,
            "guards": list(dep.get("guards") or []), "steps": steps,
            "proofs": [proof_row(by_rel[e["rel"]]) for e in picked if e["rel"] in by_rel],
            "note": None if dep else "no `deploy` block in the unit map: the map's own unit order, plain "
                                     "`systemctl restart`, no guards or proofs (docs/command-center.md)"}


def _ref(e: dict[str, Any]) -> str:
    return f"{e['module']}/{e['id'] or e['name']}".lower()


def merged_plan(requests: list[dict[str, Any]], plan: dict[str, Any]) -> dict[str, Any]:
    """CC22 Do 1: the queued requests as ONE restart plan, from ``deploy_plan``'s steps (already in the map's restart
    order, web first): ``units`` = the steps a requested prompt waits on, each once; ``prompts`` = the requested refs
    (once each, in request order); ``proofs`` = one per prompt; ``proof_cost`` = the sum of each prompt's newest
    request ``proof_cost`` (``proof_cost_missing``: prompts with none); ``guards`` = the guards of those steps (the
    voice step's live-calls line); ``also_ships`` = steps deploy-run restarts for prompts nobody requested (it ships
    all of main); ``no_restart`` = requested prompts with nothing waiting."""
    by_ref = {_ref(e): e for e in plan["prompts"]}
    proofs_by = {_ref(r): r for r in plan["proofs"]}
    newest: dict[str, dict[str, Any]] = {}
    for r in requests:
        ref = str(r.get("prompt") or "")
        newest.pop(ref, None)
        newest[ref] = r  # re-insert: the order is the first request's, the cost the newest one's
    refs = list(dict.fromkeys(str(r.get("prompt") or "") for r in requests))
    want = {u for ref in refs for u in (by_ref.get(ref.lower()) or {}).get("waits") or []}
    steps = [st for st in plan["steps"] if any(u in want for u in st["units"])]
    costs = [newest[ref].get("proof_cost") for ref in refs]
    known = [float(c) for c in costs if isinstance(c, (int, float)) and not isinstance(c, bool)]
    return {
        "units": [st["unit"] for st in steps],
        "prompts": refs,
        "requests": [str(r["id"]) for r in requests],
        "proofs": [{"prompt": ref, "proof": (proofs_by.get(ref.lower()) or {}).get("proof") or "",
                    "proof_cost": newest[ref].get("proof_cost")} for ref in refs],
        "proof_cost": sum(known),
        "proof_cost_missing": len(costs) - len(known),
        "guards": [g for st in steps for g in st["guards"]],
        "also_ships": [st["unit"] for st in plan["steps"] if st not in steps],
        "no_restart": [ref for ref in refs if not (by_ref.get(ref.lower()) or {}).get("waits")],
    }


def untested_why(p: pc.Prompt, e: dict[str, Any], history: pd.History) -> str | None:
    """Why the prompt's ``tests:`` does not prove what ships, or None. ``none: <why>`` is a docs/config landing."""
    tests = str(p.meta.get("tests") or "").strip()
    if not tests:
        return "no tests: line (`set … --tests <results file>`)"
    if tests.startswith("none:"):
        return None
    shas = pc._SHA.findall(tests.rsplit(" · ", 1)[-1])
    if not shas:
        return f"tests: names no sha ({tests[:60]})"
    got, why = history.landing(shas[-1])
    if got is None:
        return f"the tested {shas[-1]} is not what ships ({why})"
    # only code a unit runs: a docs/tests-only commit (needs []) after the tested sha is not what a restart ships
    # (11-19: CH2's CLAUDE.md and NF20261117c's Status-Board commits would have stopped the first 11:00 window)
    later = [c["sha"] for c in e["commits"] if c["landed"] > got["landed"] and c["needs"]]
    return f"{', '.join(later)} landed after the tested {shas[-1]}" if later else None


def read_verdict(path: Path) -> tuple[str | None, str | None]:
    """(the ``SUMMARY`` line of a ``scripts/run_tests.py`` results file, None) or (None, why it is no pass).

    A ``.txt`` is the printed run (its last SUMMARY line); a ``.json`` is ``--out`` (its tally)."""
    import json

    try:
        text = path.read_text(errors="replace")
    except OSError as e:
        return None, f"{path}: unreadable ({type(e).__name__})"
    if path.suffix == ".json":
        try:
            data = json.loads(text)
            tally = {str(k): int(v) for k, v in data["tally"].items()}
            files = len(data.get("results") or [])
        except (ValueError, KeyError, TypeError, AttributeError):
            return None, f"{path}: not a run_tests.py --out file"
        bad = tally.get("NEW-FAILURES", 0) + tally.get("BROKEN", 0)
        not_run = tally.get("NOT-RUN", 0) + tally.get("LOCK-TIMEOUT", 0)  # CC44 (LOCK-TIMEOUT: a CC36 file)
        word = "FAIL" if bad else "NOT RUN (not a test result)" if not_run else "OK"
        summary = ("SUMMARY " + ", ".join(f"{k}={v}" for k, v in sorted(tally.items()))
                   + f" | files={files} | {word}")
    else:
        lines = [ln.strip() for ln in text.splitlines() if ln.startswith("SUMMARY ")]
        if not lines:
            return None, f"{path}: no SUMMARY line (not a run_tests.py results file?)"
        summary = lines[-1]
    if summary.endswith("| NOT RUN (not a test result)"):
        return None, (f"{path}: {summary}: its full-app files NOT RUN (sandbox lock not taken): rerun them with "
                      "affected_tests.py --out-dir <that dir> --full-only --sbx <path>")
    if not summary.endswith("| OK"):
        return None, f"{path}: {summary} (a failing run proves nothing)"
    return summary, None


# --- audit: commits nobody recorded --------------------------------------------------------------------


def unrecorded_commits(prompts: list[pc.Prompt], repo: str, branch: str = "main",
                       umap: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Commits on ``branch`` whose subject names a prompt (``#<issue>`` or ``<module> <ID>``), made since that
    prompt's first commit, that no prompt's ``commits:`` lists, nor a recorded merge brought in (live 10-31:
    R4's fix ``766d43595`` "(R4, #576)" was never recorded). Status commits (``docs(prompts):``) are skipped, and
    with a unit map so is a commit that needs no unit (docs, tests): deploy-check would not miss it."""
    out = _git(repo, "log", branch, "--format=%H%x00%P%x00%ct%x00%s")
    if not out:
        return []
    rows = [line.split("\x00", 3) for line in out.splitlines() if line.count("\x00") == 3]
    info = {sha: (parents.split(), int(ct), subject) for sha, parents, ct, subject in rows}
    by7: dict[str, list[str]] = {}
    for sha in info:
        by7.setdefault(sha[:7], []).append(sha)

    def full(short: str) -> str | None:
        hits = [s for s in by7.get(short[:7], []) if s.startswith(short)]
        return hits[0] if len(hits) == 1 else None

    brought: dict[str, set[str]] = {}

    def merged_in(sha: str) -> set[str]:
        if sha not in brought:
            listed = _git(repo, "rev-list", f"{sha}^1..{sha}") if len(info[sha][0]) > 1 else ""
            brought[sha] = set((listed or "").split()) - {sha}
        return brought[sha]

    recorded = {f for p in prompts for s in pc.commits_of(p.meta) for f in [full(s)] if f}
    covered = set(recorded)
    for sha in recorded:
        covered |= merged_in(sha)
    found = []
    for p in prompts:
        firsts = [f for s in pc.commits_of(p.meta) for f in [full(s)] if f]
        if not p.id or not firsts:
            continue
        since = min(info[f][1] for f in firsts)
        names = [rf"#{n}\b" for n in pi.issues_of(p.meta)] + [rf"\b{re.escape(p.module)}\s+{re.escape(p.id)}\b"]
        pattern = re.compile("|".join(names), re.IGNORECASE)
        for sha, (_, ct, subject) in info.items():
            if ct < since or sha in covered or subject.startswith("docs(prompts):") or not pattern.search(subject):
                continue
            if merged_in(sha) & recorded:
                continue  # a merge that brought a recorded commit in
            if umap is not None:
                units, at_merge = pd.needs((_git(repo, "diff", "--name-only", f"{sha}^1", sha) or "").split(), umap)
                if not units and not at_merge:
                    continue
            found.append({"prompt": p, "sha": sha, "subject": subject, "ts": ct})
    return sorted(found, key=lambda r: (r["prompt"].rel, r["ts"]))


# --- next --------------------------------------------------------------------------------------------------


def order_hints(meta: dict[str, Any], body: str) -> tuple[bool, list[str]]:
    """(run last?, the ids it runs after). Explicit ``run_last`` / ``after`` keys win; the body is the fallback."""
    run_last = _truthy(meta["run_last"]) if "run_last" in meta else bool(_RUN_LAST.search(body))
    if "after" in meta:
        after = _as_list(meta["after"])
    else:
        after = [i for m in _RUN_AFTER.finditer(body) for i in re.findall(_REF, m.group(1))]
    return run_last, list(dict.fromkeys(after))


def _same_repo(wt: str, repo: str) -> bool:
    """A worktree of the prompts repo, and not the repo's own (shared, live) tree."""
    try:
        if Path(wt).resolve() == Path(repo).resolve():
            return False
    except OSError:
        return False
    common = [(_git(x, "rev-parse", "--path-format=absolute", "--git-common-dir") or "").strip() for x in (wt, repo)]
    return bool(common[0]) and common[0] == common[1]


def touched(p: pc.Prompt, runs: list[dict[str, Any]], repo: str, branch: str) -> set[str]:
    """Paths a running/on-branch prompt changes: its commits' files, and its live session's worktree changes."""
    files: set[str] = set()
    cache, key = pd.open_cache(), os.path.normpath(str(repo))
    for sha in pc.commits_of(p.meta):
        got = cache.files(key, sha) if cache is not None else None  # CC32: a commit's own files never change
        if got is None:
            raw = _git(repo, "show", "-z", "--name-only", "--format=", sha)
            got = [f for f in (raw or "").split("\0") if f.strip()]
            if raw is not None and cache is not None:
                cache.put_files(key, sha, got)
        files.update(got)
    for r in runs:
        wt = str(r.get("worktree") or "")
        if not r.get("live") or not wt or not _same_repo(wt, repo):
            continue
        base = (_git(wt, "merge-base", "HEAD", branch) or "").strip()
        if base:
            files.update(f for f in (_git(wt, "diff", "-z", "--name-only", base) or "").split("\0") if f.strip())
        files.update(f for f in (_git(wt, "ls-files", "-z", "--others", "--exclude-standard") or "").split("\0") if f.strip())
    return files


def resolve_mentions(body: str, repo: str, root: str, tracked: list[str],
                     skip: Callable[[str], bool] | None = None) -> tuple[set[str], set[str]]:
    """Backticked repo paths in a prompt's body that exist, and the names that match more than one file.

    A bare file name counts when one tracked file has it; a path with a slash when it is a file from the root, or else
    when exactly one tracked file ends in ``/<path>`` (CC38: prompts write ``core/routes.py`` for
    ``modules/blueprints/core/routes.py``). Two or more matches are never guessed: they come back as unresolved.
    No match (a file still to be written) and folders say nothing. ``skip(path)``: matches that don't count (the
    ``parallel.ignore`` globs), dropped before counting, so a doc's copy never makes a name ambiguous."""
    by_name: dict[str, list[str]] = {}
    for f in tracked:
        by_name.setdefault(f.rsplit("/", 1)[-1], []).append(f)
    out: set[str] = set()
    unresolved: set[str] = set()
    for tok in _TICKED.findall(body):
        tok = re.sub(r"[:#][\d,-]+$", "", tok.strip().rstrip(".,;:)"))  # `x.py:12,40-44`
        if not tok or tok.startswith(("/", "~", "-")) or any(c in tok for c in "*?<>{}$=") or tok.startswith(root + "/"):
            continue
        if "/" not in tok:
            hits = by_name.get(tok, [])
        elif (Path(repo) / tok).is_file():  # a folder (`tests`) says where to look, not what changes
            hits = [tok]
        else:
            hits = [f for f in by_name.get(tok.rsplit("/", 1)[-1], []) if f.endswith("/" + tok)]
        hits = [h for h in hits if not (skip and skip(h))]
        if len(hits) == 1:
            out.add(hits[0])
        elif hits:
            unresolved.add(tok)
    return out, unresolved


def _overlap(a: set[str], b: set[str]) -> list[str]:
    return sorted({x for x in a for y in b if x == y or y.startswith(x + "/") or x.startswith(y + "/")})


def holds_of(view: Any, status: dict[str, str] | None = None) -> dict[str, Any]:
    """CC48: ``pc.project_holds`` for the view: the tracker's ``prompts.project_order`` rules, ``after`` read as
    ``next`` reads it (the key, else the body's "Run after"), once per view when it memoizes (``_once``)."""
    def load() -> dict[str, Any]:
        st = status if status is not None else {p.rel: view.work_status_of(p) for p in view.prompts}
        return pc.project_holds(view.prompts, st, (view.spec or {}).get("project_order"),
                                lambda p: order_hints(p.meta, body_of(p))[1])
    return view._once("cc48-holds", load) if hasattr(view, "_once") and status is None else load()


def priority_rank(pats: list[str], module: str, ident: str | None) -> int:
    """Owner 11-29: the index of the first ``prompts.conduct.priority`` pattern a prompt matches (case-insensitive
    ``fnmatch`` against ``module/ID``, or a bare module name), else ``len(pats)``: unlisted prompts go last."""
    ref = f"{module}/{ident or ''}".lower()
    for i, pat in enumerate(pats):
        pat = str(pat).strip().lower()
        if pat and (pat == module.lower() or fnmatch.fnmatchcase(ref, pat)):
            return i
    return len(pats)


def priority_of(spec: dict[str, Any] | None) -> list[str]:
    """The owner's start priority (``prompts.conduct.priority``), [] when unset."""
    pats = ((spec or {}).get("conduct") or {}).get("priority")
    return [str(x) for x in pats if str(x).strip()] if isinstance(pats, list) else []


def next_prompts(view: Any, umap: dict[str, Any] | None, parallel: bool,
                 first: frozenset[str] = frozenset()) -> dict[str, list[dict[str, Any]]]:
    """Pending prompts that can start now, and why each other pending one waits.

    Held: a ``depends_on``/``after`` prompt not finished; run last while another prompt of its module is running or
    on a branch; a path (or, with a unit map, a unit) shared with a running/on-branch prompt, or a path shared with a
    prompt this list already starts. The map's ``parallel`` block names what sharing is no conflict: ``shared_units``
    (units nearly every change restarts), ``ignore`` (glob paths everyone edits or only reads, like docs: dropped from
    every side) and ``ignore_mentions`` (CC38: tools prompts tell sessions to run, like the test runner: dropped from a
    candidate's mentions when set against another mention, never from a busy prompt's real changes, so an edit of the
    tool still holds). A prompt's paths are the backticked files its body names (``resolve_mentions``); a name that
    matches two or more files is listed in the row's ``unresolved``. Without ``parallel``: the first startable per
    module. Order: the owner's ``prompts.conduct.priority`` patterns first (``priority_rank``), then module, order.
    ``first`` (CC86): ``module/ID`` refs ranked ahead of all that, so they win a "listed to start" overlap.
    """
    spec = view.spec
    repo, root = str(spec["repo"]), str(spec["root"]).strip("/")
    par = (umap or {}).get("parallel") or {}
    groups = (umap or {}).get("groups") or {}
    shared_units = {u for name in par.get("shared_units") or [] for u in groups.get(name, [name])}
    ignore = [pd.glob_regex(g) for g in par.get("ignore") or []]
    run_only = [pd.glob_regex(g) for g in par.get("ignore_mentions") or []]

    def keep(files: set[str], drop: list[Any] = ignore) -> set[str]:
        return {f for f in files if not any(r.fullmatch(f) for r in drop)}

    def units_of(files: set[str]) -> set[str]:
        return (pd.needs(sorted(files), umap)[0] - shared_units) if umap else set()

    branch = str(spec.get("main_branch") or "main")
    status = {p.rel: view.work_status_of(p) for p in view.prompts}  # CC41: a live session's prompt is busy
    finished = {pc.prompt_key(p) for p in view.prompts if status[p.rel] in pc.FINISHED}
    known = {pc.prompt_key(p) for p in view.prompts if p.id}
    held_by = holds_of(view, status)["held"]  # CC48: the project_order rules
    busy = [(p, keep(touched(p, view.runs_of(p), repo, branch))) for p in view.prompts if status[p.rel] in BUSY]
    busy = [(p, files, units_of(files)) for p, files in busy]
    tracked = (_git(repo, "ls-files", "-z") or "").split("\0")
    # A file without frontmatter (evidence or notes filed in a module folder) is no prompt: never offer it.
    pats = priority_of(spec)  # owner 11-29: listed patterns first, so they also win a "listed to start" overlap
    cands = sorted((p for p in view.prompts if status[p.rel] == "pending" and not p.legacy and p.has_frontmatter),
                   key=lambda p: (f"{p.module}/{p.id or p.name}" not in first, priority_rank(pats, p.module, p.id),
                                  p.module, pc._order_key(p.order), p.name))
    start: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    starting: list[tuple[pc.Prompt, set[str]]] = []
    started_modules: set[str] = set()
    for p in cands:
        body = body_of(p)
        why = []
        run_last, after = order_hints(p.meta, body)
        unmet = pc.waits_text(*pc.unmet_deps(p.module, pc.dep_refs(p, after), finished, known))
        if unmet:
            why.append(unmet)
        if p.rel in held_by:
            why.append(held_by[p.rel])
        laptop = pc.laptop_hold(p.meta)  # CC108: reserved for laptop hand work
        if laptop:
            why.append(f"held for laptop work on {laptop}")
        mates = [q.id or q.name for q, _, _ in busy if q.module == p.module]
        if run_last and mates:
            why.append(f"run last, and {', '.join(mates)} of {p.module} is running or on a branch")
        # against a busy prompt's real changes: an edit of a tool it names still holds
        named, unresolved = resolve_mentions(body, repo, root, tracked, lambda f: any(r.fullmatch(f) for r in ignore))
        paths = keep(named, run_only)  # against another mention: naming a tool both run is no conflict
        units = units_of(paths)
        for q, files, q_units in busy:
            shared = _overlap(named, files)
            if shared:
                why.append(f"overlaps {q.module} {q.id or q.name} ({status[q.rel]}): {', '.join(shared[:4])}")
            elif units & q_units:
                why.append(f"shares units with {q.module} {q.id or q.name} ({status[q.rel]}): "
                           + ", ".join(pd.compact(sorted(units & q_units), umap or {})))
        for q, q_paths in starting:
            shared = _overlap(paths, q_paths)
            if shared:
                why.append(f"overlaps {q.module} {q.id or q.name} (listed to start): {', '.join(shared[:4])}")
        if not why and not parallel and p.module in started_modules:
            continue
        row = {"module": p.module, "id": p.id, "name": p.name, "rel": p.rel}
        if unresolved:
            row["unresolved"] = sorted(unresolved)
        if why:
            held.append({**row, "why": "; ".join(why)})
            continue
        start.append({**row, "paste": f"run {p.rel}", "paths": sorted(paths)})
        starting.append((p, paths))
        started_modules.add(p.module)
    return {"start": start, "held": held}


# --- top: the most important open prompts across modules (CC16) ---------------------------------------------

_CLOSED = pc.CLOSED  # CC41 Do 2: one definition
_PRIORITY = {"high": 0, "low": 2}


def top_prompts(view: Any, requests: list[dict[str, Any]], owner_ask: Any, module: str | None = None,
                waits: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Every open prompt, most important first, with the reason it ranked there. Running prompts have a session
    already and are only counted.

    Order: a fix task (``fix_for:``) first, then today's proof sweep (CC29 lanes); then ``priority: high`` first and
    ``low`` last; then what is nearly done (a deploy request not yet done or on-main; on-branch or stalled; waiting on the owner; pending that can start; pending that waits; deployed); then
    how many unfinished prompts of the module wait on it; then the oldest ``updated``, module and order.
    ``requests`` are the deploy requests not yet done; ``owner_ask(p)`` is what a prompt waits on the owner for.
    CC46: ``waits`` (``module/id`` lower → the short names of the units an on-main prompt's commits need) words an
    on-main row ``waits deploy: <units>`` (``on main, no unit to restart`` when none); a deployed one reads ``live,
    proof owed (<rank>)``. Neither is a CC29 fix-lane row: a `run` there finds nothing to do.
    """
    status = {p.rel: view.work_status_of(p) for p in view.prompts}  # CC41: a live session's prompt is busy
    live = [p for p in view.prompts if not p.legacy and p.has_frontmatter]  # no frontmatter: notes, not a prompt
    finished = {pc.prompt_key(p) for p in live if status[p.rel] in pc.FINISHED}
    known = {pc.prompt_key(p) for p in view.prompts if p.id}
    held_by = holds_of(view, status)["held"]  # CC48: a project-order hold is a wait
    waits_on: dict[str, str] = {}
    blocks: dict[tuple[str, str], int] = {}
    for p in live:
        if status[p.rel] in _CLOSED:
            continue
        needs = pc.dep_refs(p, order_hints(p.meta, body_of(p))[1])
        waits_on[p.rel] = "; ".join(x for x in (pc.waits_text(*pc.unmet_deps(p.module, needs, finished, known)),
                                               held_by.get(p.rel, "")) if x)
        for d in {pc.dep_key(p.module, d) for d in needs} if status[p.rel] != "deployed" else ():
            blocks[d] = blocks.get(d, 0) + 1
    asked = {str(r.get("prompt")).lower(): r for r in requests}  # oldest first, so the newest request wins

    def tier_why(p: pc.Prompt, st: str) -> tuple[int, str]:
        req = asked.get(f"{p.module}/{p.id}".lower())
        verdict = str((req or {}).get("verdict") or "").split(":")[0].split(" ")[0]
        units = (waits or {}).get(f"{p.module}/{p.id or p.name}".lower())
        if req and not (st == "deployed" and verdict == "OK"):  # answered OK and since deployed: nothing left to ask
            return 0, f"deploy request {verdict or req.get('state')}" + (
                f" · waits deploy: {', '.join(units)}" if units and st == "on-main" else "")
        if st == "on-main" and units:
            return 0, "waits deploy: " + ", ".join(units)
        if st == "on-main":  # CC46: with no unit to restart nothing is owed before its proof (a test-only fix)
            return (0, "on main, waits for a deploy") if waits is None else (5, "on main, no unit to restart")
        if st == "on-branch":
            return 1, "on a branch, land it"
        if st == "stalled":
            return 1, "stalled, its session is gone"
        if st == "deployed":  # first: a needs_owner often outlives its answer
            return 5, f"live, proof owed ({proof_row(p)['rank']})"
        ask = owner_ask(p)
        if ask:
            return 2, f"needs you: {ask}"
        if st == "blocked":
            notes = str(p.meta.get("notes") or "no reason given")
            return 2, notes if notes.lower().startswith("blocked") else f"blocked: {notes}"
        if waits_on.get(p.rel):
            return 4, waits_on[p.rel]
        return 3, "can start now"

    import prompt_morning as pm

    today = pm.day_of(view.now)
    rows = []
    for p in live:
        st = status[p.rel]
        if st in _CLOSED or st == "running" or (module and p.module != module):
            continue
        tier, why = tier_why(p, st)
        lane, lane_why = pm.lane(p, st, today)  # CC29 Do 5: fix tasks, then today's proof sweep, then the rest
        if st in WAITS_DEPLOY:  # CC46: a fix on main is no task to claim; it waits on a deploy or its proof
            lane, lane_why = max(lane, 2), ""
        why = lane_why or why
        count = blocks.get((p.module, (p.id or "").lower()), 0)
        raw = str(p.meta.get("priority") or "").strip()
        priority = raw.lower() if raw.lower() in _PRIORITY else ""
        notes = [f"priority {priority}"] if priority else []
        notes += [f"blocks {count}"] if count else []
        notes += [f"priority {raw!r} ignored"] if raw and not priority else []
        rows.append(({"module": p.module, "id": p.id, "name": p.name, "rel": p.rel, "status": st, "title": p.title,
                      "tier": tier, "lane": lane, "blocks": count, "priority": priority, "why": " · ".join([*notes, why])},
                     (lane, _PRIORITY.get(priority, 1), tier, -count, str(p.meta.get("updated") or ""), p.module,
                      pc._order_key(p.order), p.name)))
    rows.sort(key=lambda r: r[1])
    running = sum(1 for p in live if status[p.rel] == "running" and not (module and p.module != module))
    return {"total": len(rows), "running": running, "top": [{"rank": i, **r[0]} for i, r in enumerate(rows, 1)]}
