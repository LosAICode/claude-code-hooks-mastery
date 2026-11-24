"""CC51: the salvage pass over stale work (idea from ECC's worktree lifecycle and stale-PR salvage ledger, copied,
nothing installed).

Each stalled prompt and parked tree goes in one bucket, judged from git alone:

- ``merged``: its head is on main (an ancestor, patch-equivalent, or a merge would add nothing: ``landed``);
- ``uncommitted``: the tree has edits that are not noise (checked first: a merged tree with edits still holds work);
- ``conflicting``: clean and ahead, and ``git merge-tree`` predicts a conflict;
- ``ready``: clean, ahead, no conflict, a commit within 7 days;
- ``stale``: the same, with no commit for 7 days;
- ``unknown``: git could not answer (never read as ready or merged);
- ``none``: a stalled prompt with nothing on it.

and gets one suggested outcome: salvage (land it), rebase (CC55: merge main in, resolve, land), already present,
superseded, skip, needs owner. Report only: the merge preview writes into a scratch object store
(``prompt_cleanup.merge_preview``); nothing is checked out, merged, written or removed. ``command_center.py salvage`` builds the rows; this module judges and words them.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import prompt_cleanup as pcl

STALE_S = 7 * 86400
# the prompt's work landed (or it was closed) another way: a stale tree of it is superseded
LANDED_STATUSES = ("on-main", "deployed", "done", "skipped", "superseded")
# worst first: a prompt takes its worst. CC55: rebase = a session merges main in, resolves and lands (not the owner)
OUTCOMES = ("needs owner", "rebase", "salvage", "superseded", "already present", "skip")
OPEN_STATUSES = ("running", "on-branch", "blocked", "pending")  # an open prompt a session can take over


def commit_time(repo: str | Path, head: str) -> float | None:
    res = pcl.git(repo, "log", "-1", "--format=%ct", head)
    s = res.stdout.strip()
    return float(s) if res.returncode == 0 and s.isdigit() else None


def tree_bucket(repo: str | Path, wt: dict, main: str, now: float) -> dict[str, Any]:
    """{bucket, ahead, edits, age_days} of a worktree (``path`` + ``head``) or, with ``path`` None, a bare branch or
    sha (``head``). ``age_days`` is the age of its last commit."""
    head = str(wt.get("head") or "")
    if wt.get("path"):
        work = pcl.tree_work(repo, wt, main)
    else:
        n = pcl.git(repo, "rev-list", "--count", f"{main}..{head}").stdout.strip() if head else ""
        work = {"ahead": int(n) if n.isdigit() else None, "edits": 0}
    when = commit_time(repo, head) if head else None
    return {"bucket": _bucket(repo, head, work, main, now, when), "ahead": work["ahead"], "edits": work["edits"],
            "age_days": None if when is None else int((now - when) // 86400)}


def _bucket(repo: str | Path, head: str, work: dict, main: str, now: float, when: float | None) -> str:
    if not head or work["edits"] is None:
        return "unknown"
    if work["edits"]:
        return "uncommitted"
    if pcl.landed(repo, head, main):
        return "merged"
    if work["ahead"] is None or when is None:
        return "unknown"
    clean, _tree = pcl.merge_preview(repo, main, head)
    if clean is None:
        return "unknown"
    if not clean:
        return "conflicting"
    return "stale" if now - when >= STALE_S else "ready"


def suggest(bucket: str, status: str, ask: str = "") -> str:
    """The suggested outcome for one bucket of a prompt in ``status`` (``ask``: its ``needs_owner`` text). An open
    owner ask wins over every bucket (live 11-23: security/F's commits are on main, its key revokes wait on the owner)."""
    if ask:
        return "needs owner"
    if bucket == "none":
        return "skip"
    if bucket == "merged":
        return "already present"
    if bucket == "ready":
        return "salvage"
    if bucket == "stale" and status in LANDED_STATUSES:
        return "superseded"
    if status in OPEN_STATUSES:  # CC55 (owner 11-23): resuming or rebasing an open prompt's branch is a session's job
        if bucket == "stale":
            return "salvage"
        if bucket == "conflicting":
            return "rebase"
    return "needs owner"  # uncommitted or unknown work, or a tree no open prompt owns: never dropped unasked


def owner_batch(tree: dict[str, Any]) -> str:
    if tree.get("path"):
        return f'owner batch: park {tree["path"]} --archive --owner "<the owner\'s words>"'
    name = tree.get("branch") or str(tree.get("head") or "")[:9]
    return f"owner batch: branch {name} in {tree.get('repo')} (no worktree: keep it, or archive it on the owner's word)"


def _where(tree: dict[str, Any]) -> str:
    """CC55: where a session finds the work: `` (<branch> in <worktree>)``, `` (branch <name>, no worktree)``."""
    branch = tree.get("branch") or ""
    if tree.get("path"):
        return f" ({branch} in {tree['path']})" if branch else f" (in {tree['path']})"
    return f" (branch {branch}, no worktree)" if branch else ""


def next_step(row: dict[str, Any]) -> str:
    """What a session does with the row (the suggestion only: nothing here runs it)."""
    out, ref, prompt = row["outcome"], row.get("ref"), row.get("prompt")
    trees = [t for t in row.get("trees") or [] if t.get("path") or t.get("branch")] or ([row] if row["kind"] == "tree" else [])
    where = _where(trees[0]) if trees else ""
    if out == "salvage":
        if row.get("bucket") == "stale" and prompt:
            return (f"run {prompt}: merge main into its branch{where}, rerun its affected tests, then land it "
                    "(merge --no-ff)")
        return f"run {prompt}, then land it (merge --no-ff) once its tests have a verdict" if prompt else "land it"
    if out == "rebase":
        return (f"run {prompt}: merge main into its branch{where}, resolve the conflicts, rerun its affected tests, "
                "then land it (merge --no-ff)" if prompt else "a session merges main in, resolves and lands it")
    if out == "already present":
        return (f"its work is on main: set {ref} superseded (or on-main) with the reason; tidy removes the clean tree"
                if row["kind"] != "tree" else "tidy removes it once it is clean and nobody uses it")
    if out == "skip":
        return f"nothing on it: set {ref} pending (release the claim)"
    if out == "superseded":
        return owner_batch(trees[0]) if trees else f"set {ref} superseded with the reason"
    resume = (f"claim {ref} --session <yours> to resume" if ref and row["kind"] == "running"
              else f"run {prompt} to rebase and land it" if prompt and row.get("status") not in LANDED_STATUSES else "")
    return "; or ".join(filter(None, [owner_batch(trees[0]) if trees else "", resume])) or "ask the owner"


def totals(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    out = {o: {"count": 0, "bytes": 0} for o in OUTCOMES}
    for r in rows:
        out[r["outcome"]]["count"] += 1
        out[r["outcome"]]["bytes"] += r.get("size") or 0
    return out


def _tree_text(t: dict[str, Any]) -> str:
    name = t.get("branch") or ("detached" if t.get("path") else "the prompt's recorded tip")
    held = [f"+{t['ahead']}"] * bool(t.get("ahead")) + [f"{t['edits']} edits"] * bool(t.get("edits"))
    size = f" · {t['size'] / 1e9:.2f} GB" if t.get("size") else ""
    age = f" · last commit {t['age_days']}d" if t.get("age_days") is not None else ""
    return f"{t.get('path') or '(no worktree)'} ({', '.join([name, *held])}) {t['bucket']}{age}{size}"


def render(rows: list[dict[str, Any]]) -> str:
    """One block per outcome (worst first), one row per item: ref, kind, bucket, age, size, owning prompt, next step."""
    tot = totals(rows)
    lines = [f"Salvage (report only, nothing changed) · {len(rows)} item(s) · "
             + " · ".join(f"{o} {tot[o]['count']}" for o in OUTCOMES if tot[o]["count"])]
    for o in OUTCOMES:
        mine = [r for r in rows if r["outcome"] == o]
        if not mine:
            continue
        lines += ["", f"{o[0].upper() + o[1:]} ({len(mine)} · {tot[o]['bytes'] / 1e9:.2f} GB)"]
        for r in mine:
            size = f" · {r['size'] / 1e9:.2f} GB" if r.get("size") else ""
            age = f" · {r['age_days']}d" if r.get("age_days") is not None else ""
            lines.append(f"  {r.get('ref') or '(no prompt)'} · {r['kind']} · {r['bucket']}{age}{size}"
                         + (f" · {r['prompt']}" if r.get("prompt") else ""))
            for t in r.get("trees") or ([r] if r["kind"] == "tree" else []):
                lines.append(f"      {_tree_text(t)}")
            lines.append(f"      → {r['next']}")
    return "\n".join(lines)
