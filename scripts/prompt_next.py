"""CC56: a live "what's next" without running /cc-status: ``<tracker>/next.json`` and one push per owner change.

``refresh(cfg, now)`` builds the cache from a fresh view: the next prompt to claim (the morning's Top 3 pick), the
prompts that can start now, proofs owed, the next deploy window and how the last one ended, the deploy requests that
wait for an OK and the last finished night. It diffs the previous cache against the new one: each change that needs
the owner (a prompt becomes runnable, a window WAITs or fails on the owner, a request waits for an OK, a night has
new failures) is one message, sent through ``prompts.notify_cmd`` (argv list, text on stdin) or, when that is unset
or fails, the owner inbox (``prompt_inbox`` id ``owner-inbox``). A message's key goes into ``sent``, so the same
change is never sent twice. The first cache ever written sends nothing (it only records what is already true).

Writers: ``command_center.py`` after every command that refreshes the page (set, run/claim, request, deploy-run,
...), ``command_center.py next-cache`` (cron every 10 min, deploy windows, the night chain). Reader: the status line
(``.claude/status_lines/status_line_v6.py``), which reads this file only. Messages carry refs, paths, counts and
commands only: never a secret or a customer name.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

OWNER_INBOX = "owner-inbox"  # prompt_inbox ids need 8+ characters
SENT_KEEP = 200
NOTIFY_TIMEOUT_S = 10


def cache_path() -> Path:
    return Path(os.environ.get("SESSION_TRACKER_DIR") or Path.home() / ".claude" / "session-tracker") / "next.json"


def _iso(now: float) -> str:
    return datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")


def _ref(r: dict[str, Any]) -> str:
    return f"{r['module']}/{r.get('id') or r.get('name')}"


# --- build ---------------------------------------------------------------------------------------------------


def next_pick(view: Any) -> dict[str, Any] | None:
    """The first prompt the morning offers as a ``run`` (``prompt_morning.session_summary``'s pick)."""
    import command_center as cc
    import prompt_morning as pm

    for r in cc._top_rows(view)["top"]:
        if r["status"] not in pm.NO_CLAIM and r["status"] != "running":
            return r
    return None


def runnable(view: Any) -> dict[str, str]:
    """{module/ID: full path} of every prompt that can start now (``next --parallel``'s Can start now)."""
    import prompt_plan as pp

    try:
        umap = view.unit_map()
    except (OSError, ValueError):
        umap = None
    repo = Path(str(view.spec["repo"]))
    return {_ref(r): str(repo / r["rel"]) for r in sorted(pp.next_prompts(view, umap, True)["start"], key=_ref)}


def window_state(tracker_cfg: dict[str, Any], now: float) -> dict[str, Any]:
    """The next window (``HH:MM`` today or tomorrow, None when windows are off) and the last window's record."""
    import deploy_windows as dw
    import prompt_morning as pm

    cfg = {**dw.DEFAULTS, **((tracker_cfg.get("prompts") or {}).get("deploy_windows") or {})}
    times = sorted(str(t) for t in cfg.get("times") or [])
    hm = datetime.fromtimestamp(now).strftime("%H:%M")
    nxt = (next((t for t in times if t > hm), times[0] if times else None)) if cfg.get("enabled") else None
    last = None
    _, win_dir = pm._deploy_dirs()
    for f in sorted(win_dir.glob("2*.json"), reverse=True) if win_dir.is_dir() else []:
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and not rec.get("dry_run"):
            last = {k: rec.get(k) for k in ("window", "start", "result", "needs")}
            last["why"] = str(rec.get("why") or "")[:80]
            break
    return {"next": nxt, "last": last}


def night_state(now: float) -> dict[str, Any] | None:
    import prompt_morning as pm

    date, night = pm.night_for(pm.day_of(now))
    if not night or night.get("status") != "finished":
        return None
    new = [f for f in night.get("failures") or [] if f.get("new_tonight")]
    return {"date": date, "new_failures": len(new), "known": len(night.get("failures") or []) - len(new),
            "files": [str(f.get("file")) for f in new][:10]}


def build(view: Any) -> dict[str, Any]:
    import command_center as cc
    import prompt_morning as pm

    pick = next_pick(view)
    repo = Path(str(view.spec["repo"]))
    can = runnable(view)
    reqs = [r for r in cc.request_rows(view) if r["state"] == "open"]
    return {
        "updated": _iso(view.now),
        "next": str(repo / pick["rel"]) if pick else None,
        "next_ref": _ref(pick) if pick else None,
        "runnable": list(can),
        "runnable_paths": can,
        "proofs_owed": len(pm.sweep_rows(view)),
        "deploy": window_state(view.cfg, view.now),
        "requests_waiting": [{"id": r["id"], "prompt": r["prompt"]} for r in reqs],
        "night": night_state(view.now),
    }


# --- what changed --------------------------------------------------------------------------------------------


def changes(new: dict[str, Any]) -> list[tuple[str, str]]:
    """Every owner-relevant fact in ``new`` as (key, message); a key names the fact, so a fact already sent is
    recognised by its key (``push`` sends only the keys not in ``sent``)."""
    out: list[tuple[str, str]] = []
    paths = new.get("runnable_paths") or {}
    for ref in new.get("runnable") or []:
        out.append((f"runnable:{ref}", f"CC: {ref} can start now (deps cleared, no holder): run {paths.get(ref) or ref}"))
    last = (new.get("deploy") or {}).get("last") or {}
    if last.get("start") and (last.get("result") in ("wait", "failed") or "owner" in str(last.get("needs") or "")):
        out.append((f"window:{last['start']}:{last.get('result')}",
                    f"CC: deploy window {last.get('window')} {str(last.get('result')).upper()} on the owner: "
                    f"{last.get('why')} (command_center.py deploy-ready; /deploy when it is OK)"))
    for r in new.get("requests_waiting") or []:
        out.append((f"request:{r['id']}", f"CC: restart request {r['id']} for {r['prompt']} waits for an OK "
                                          f"(command_center.py requests; /deploy)"))
    night = new.get("night") or {}
    if night.get("new_failures"):
        out.append((f"night:{night['date']}:new-failures",
                    f"CC: night {night['date']} has {night['new_failures']} new failures "
                    f"({', '.join(night.get('files') or [])[:200]}): command_center.py night-fixes"))
    return out


def notify(cfg: dict[str, Any], key: str, text: str) -> str:
    """Send one message: ``notify_cmd`` when set and it exits 0, else the owner inbox. Where it went."""
    cmd = (cfg.get("prompts") or {}).get("notify_cmd")
    if cmd:
        argv = [str(a) for a in cmd] if isinstance(cmd, list) else str(cmd).split()
        try:
            if subprocess.run(argv, input=text, text=True, capture_output=True,
                              timeout=NOTIFY_TIMEOUT_S).returncode == 0:
                return "notify_cmd"
        except (OSError, subprocess.TimeoutExpired):
            pass
    import prompt_inbox as pin

    pin.send(OWNER_INBOX, "next", text, ref=key, frm="command center (CC56)")
    return "inbox"


def load(path: Path) -> dict[str, Any] | None:
    try:
        got = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    os.replace(tmp, path)


def push(cfg: dict[str, Any], old: dict[str, Any] | None, new: dict[str, Any]) -> list[tuple[str, str]]:
    """Send each change not sent before; ``new['sent']`` keeps every key sent (the last ``SENT_KEEP``). With no
    previous cache nothing is sent: the facts are only recorded. (key, where) for each message sent."""
    found = changes(new)
    if old is None:
        new["sent"] = [k for k, _ in found][-SENT_KEEP:]
        return []
    sent = list(old.get("sent") or [])
    done = []
    for key, text in found:
        if key in sent:
            continue
        done.append((key, notify(cfg, key, text)))
        sent.append(key)
    new["sent"] = sent[-SENT_KEEP:]
    return done


def refresh(cfg: dict[str, Any], now: float, path: Path | None = None) -> tuple[Path, list[tuple[str, str]]]:
    """Fresh view → build → push the changes → write the cache atomically. (path, messages sent)."""
    import command_center as cc

    path = path or cache_path()
    new = build(cc.View(cfg, now))
    sent = push(cfg, load(path), new)
    write(path, new)
    return path, sent
