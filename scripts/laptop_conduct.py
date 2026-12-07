"""CC116 (2026-12-06): the laptop's conductor tick. On a box whose marker says laptop (CC110), ``cc conduct`` runs this
instead of the server's tick, every 2 minutes, in five steps:

1. sync: ``laptop_sync.py`` (CC112) then ``memory_sync.py`` (CC118). Exit 3 = the server is unreachable: nothing goes
   over SSH this tick. Any other failure: no new starts, the rest still runs and reports.
2. outbox: ``outbox-take`` (CC115), each press applied here through ``prompt_desk.apply`` with the server tick's own
   callbacks (answer → the local ask, which ``decide`` resumes; stop; message → local inbox; start of a parked prompt;
   adopt); an inbox line goes to the local inbox. Each press's result waits in ``<tracker>/laptop-conduct.json`` until
   a snapshot carrying it is accepted.
3. decide/apply as on the server, with no local candidates: new starts come only from ``conduct-pick --slots <free
   local slots>``. A claim (the conductor's re-claim of a resumed copy) goes through the gateway (CC111).
4. CC97's free, on the laptop's own floor: ``host.conduct.mem_floor_gb`` and ``host.conduct.cap`` (auto mode).
5. one snapshot (``desk_bridge``'s schema) with ``snapshot``.

``--dry-run`` prints each step's plan: no sync, no outbox-take, no snapshot; the pick is ``conduct-pick --dry-run``,
which holds nothing. The queue and the builder host are the server's: those switches refuse here."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
SYNC_SCRIPTS = (HERE / "laptop_sync.py", HERE / "memory_sync.py")
STATUS_NAME = "laptop-conduct.json"
SYNC_TIMEOUT = 900
UNREACHABLE_RC = 3
DEFAULT_CAP, DEFAULT_FLOOR = 2, 2.5
SNAP_BUDGET = 240 * 1024  # under cc_remote.SNAPSHOT_MAX (256 KiB)
RESULTS_MAX = 100
SERVER_SWITCHES = ("add", "remove", "close", "adopt", "builder-host")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def status_path() -> Path:
    from session_tracker import tracker_dir

    return tracker_dir() / STATUS_NAME


def load_status() -> dict[str, Any]:
    """``{last_tick, last_good_snapshot, results}``; {} when none yet."""
    try:
        got = json.loads(status_path().read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def save_status(doc: dict[str, Any]) -> None:
    path = status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(doc, indent=1) + "\n")
    os.replace(tmp, path)


def host_conduct(cfg: dict[str, Any]) -> tuple[int, float]:
    """(cap, memory floor in GB) from the tracker config's ``host.conduct`` (CC114 sets them on the laptop)."""
    host = cfg.get("host") if isinstance(cfg.get("host"), dict) else {}
    got = host.get("conduct") if isinstance(host.get("conduct"), dict) else {}
    cap, floor = got.get("cap"), got.get("mem_floor_gb")
    cap = cap if isinstance(cap, int) and not isinstance(cap, bool) and 0 <= cap <= 8 else DEFAULT_CAP
    floor = float(floor) if isinstance(floor, (int, float)) and not isinstance(floor, bool) and floor > 0 \
        else DEFAULT_FLOOR
    return cap, floor


def forward_claim(cfg: dict[str, Any], ref: str, sid: str) -> int:
    """The conductor's ``claim <ref> --session <sid>``, made on the server (CC111): a heartbeat first, since the gateway
    takes only ids of the newest one. 3 when the server cannot be reached (``apply`` retries it next tick)."""
    import cc_proxy

    try:
        r = cc_proxy.send_heartbeat(cfg)
        if r.returncode != 0:
            return r.returncode
        return cc_proxy.ssh(cfg, ["cc", "--session", sid, "claim", ref], capture=True).returncode
    except cc_proxy.Unreachable:
        return cc_proxy.UNREACHABLE_RC


def run_script(path: Path) -> tuple[int, str]:
    """(exit code, its last output line)."""
    try:
        r = subprocess.run([sys.executable, str(path)], capture_output=True, text=True, timeout=SYNC_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, type(e).__name__
    lines = (r.stdout + r.stderr).strip().splitlines()
    return r.returncode, (lines[-1] if lines else "")[:200]


def press(cc: Any, view: Any, c: dict[str, Any], inp: dict[str, Any], got: dict[str, Any],
          run: Callable[[list[str], dict[str, str]], tuple[int, str]]) -> tuple[bool, str]:
    """One routed desk press, applied here with the server tick's own callbacks; ``(ok, text)``."""
    import desk_bridge
    import prompt_asks as pa
    import prompt_desk as pdesk

    kind = got.get("kind")
    if kind not in desk_bridge.ROUTED:
        return False, f"{str(kind)[:20]}: not taken on the laptop"

    def queue_op(op: str, ref: str) -> str:
        if op != "start":
            raise ValueError(f"{op} is the server's queue")
        line = cc.unpark(view, ref)
        if line is None:
            raise ValueError("not parked on the laptop")
        return line

    def adopt(ref: str) -> tuple[bool, str]:
        try:
            line = cc.unpark(view, ref) or cc.adopt_queue(view, ref, c)
        except (ValueError, LookupError) as e:
            return False, f"adopt: {e}"
        return True, line.splitlines()[0]

    try:
        return pdesk.apply(got, {str(a["id"]) for a in pa.load() if not a.get("answer_kind")},
                           lambda i, t, k: pa.answer(i, t, k, now=view.now), lambda: None, queue_op,
                           stop=lambda sid: cc.desk_stop(view, c, inp["agents"], sid, run),
                           message=lambda sid, t: cc.desk_message(view, inp["agents"], sid, t), adopt=adopt)
    except (KeyError, TypeError, ValueError, LookupError) as e:
        return False, f"{kind}: not applied ({type(e).__name__})"


def take_items(cc: Any, view: Any, c: dict[str, Any], inp: dict[str, Any], items: list[Any],
               run: Callable[[list[str], dict[str, str]], tuple[int, str]]) -> tuple[list[dict[str, Any]], int]:
    """Apply the outbox's items in order: (results for the presses that carry an id, inbox lines delivered)."""
    import desk_bridge
    import prompt_inbox as pin

    results, inbox = [], 0
    for got in items:
        if not isinstance(got, dict):
            continue
        if got.get("kind") == "inbox":
            sid = str(got.get("sid") or "")
            if desk_bridge.SID.fullmatch(sid):
                pin.send(sid, str(got.get("inbox_kind") or "note")[:40], str(got.get("text") or ""),
                         ref=str(got["ref"]) if got.get("ref") else None, frm="server", now=view.now)
                inbox += 1
            continue
        ok, text = press(cc, view, c, inp, got, run)
        if got.get("id"):
            results.append({"id": str(got["id"])[:80], "ok": bool(ok), "text": str(text)[:300],
                            "applied_at": _iso(view.now)})
    return results, inbox


def add_launch(cc: Any, view: Any, c: dict[str, Any], out: dict[str, Any], pick: dict[str, Any]) -> str:
    """A server pick as ``decide`` would start it: the launch action and its conductor entry. The laptop's own copy of
    the prompt when it has one, else the pick's path. The ref."""
    import prompt_conduct as pcd

    ref = str(pick["ref"])
    try:
        p = cc.find_prompt(view, ref)
        path = str(Path(os.path.expanduser(str(view.spec["repo"]))) / p.rel)
    except LookupError:
        path = str(pick.get("path") or "")
    name = pcd.session_name(ref)
    out["actions"].append({"do": "launch", "ref": ref, "path": path, "name": name,
                           "argv": pcd._argv_launch(c, name, path), "env": pcd.session_env(ref)})
    out["state"]["sessions"][ref] = {"ref": ref, "name": name, "sid": None, "stage": "plan", "state": "working",
                                     "launched_at": view.now, "stage_at": view.now, "retired": [], "path": path}
    out["next"].append({"ref": ref, "path": path, "title": str(pick.get("title") or ""), "verdict": "start",
                        "why": "picked by the server (conduct-pick)"})
    return ref


def plan_text(ask: dict[str, Any], plan_files: dict[str, str]) -> str:
    """The ask's file (a plan's, else the session's newest plan) as text, at most ``desk_bridge.PLAN_MAX``."""
    import desk_bridge

    path = ask.get("file") or (plan_files.get(str(ask.get("session_id"))) if ask.get("kind") == "plan" else None)
    if not path or not str(path).endswith(".md"):
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(desk_bridge.PLAN_MAX)
    except OSError:
        return ""


def adoptable(cc: Any, view: Any, c: dict[str, Any], state: dict[str, Any]) -> list[str]:
    """Refs held by a local session that is gone and not the conductor's, whose adopt plan is not refused."""
    tracked = {str(x) for e in (state.get("sessions") or {}).values() for x in [e.get("sid"), *(e.get("retired") or [])]
               if x}
    local = {str(s.get("session_id")) for s in view.sessions}
    out = []
    for p in view.prompts:
        sid = str(p.meta.get("session_id") or "")
        if not sid or sid in tracked or sid in view.live or sid not in local or p.status != "running":
            continue
        try:
            if "refuse" not in cc._adopt_plan_for(view, cc.ref_of(p), c, state):
                out.append(cc.ref_of(p))
        except Exception:  # noqa: BLE001 - one prompt never stops the snapshot
            continue
    return out[:20]


def build_snapshot(cc: Any, view: Any, inp: dict[str, Any], out: dict[str, Any], c: dict[str, Any],
                   results: list[dict[str, Any]], errors: list[str]) -> dict[str, Any]:
    """This tick's snapshot (``desk_bridge``'s schema)."""
    import desk_bridge
    import prompt_asks as pa
    import usage_cache as uc

    live, bg = cc.hand_live(view), cc.background_work(view)
    sessions: list[dict[str, Any]] = []
    try:
        sessions = cc.sessions_block(view, inp["agents"], out["state"], live, bg)["rows"]
    except Exception as e:  # noqa: BLE001 - one part never stops the snapshot
        errors.append(f"sessions unreadable ({type(e).__name__})")
    refs, holders = cc.prompt_holders(view)
    stages = {cc.ref_of(p): (str(p.status or ""), str(p.meta.get("updated") or "")) for p in view.prompts}
    working = cc.working_rows(out["state"].get("sessions", {}), view.sessions, live, holders, view.now, refs, stages, bg)
    asks = [a for a in pa.load() if not a.get("applied_at")][-desk_bridge.ASKS_MAX:]
    st = out["state"].get("sessions") or {}
    ucfg = (view.spec or {}).get("usage")
    usage: dict[str, Any] = {}
    if isinstance(ucfg, dict):
        try:
            usage = uc.summary(uc.load(str(ucfg.get("cache") or uc.DEFAULT_CACHE)), ucfg, view.now)
        except Exception as e:  # noqa: BLE001
            errors.append(f"usage unreadable ({type(e).__name__})")
    return {"sent_at": _iso(view.now), "sessions": sessions, "working": working,
            "asks": [{**{k: a.get(k) for k in desk_bridge.ASK_FIELDS}, "plan_text": plan_text(a, inp["plan_files"])}
                     for a in asks],
            "conductor": {"enabled": bool(c.get("enabled")), "mode": out.get("mode"), "cap": out.get("cap"),
                          "stops": out.get("stops") or [],
                          "sessions": [{k: e.get(k) for k in ("ref", "name", "sid", "stage", "state")}
                                       for e in st.values()],
                          "parked": sorted(r for r, e in st.items() if e.get("state") == "parked"),
                          "adoptable": adoptable(cc, view, c, out["state"])},
            "usage": usage, "results": results}


def encode(snap: dict[str, Any]) -> bytes:
    """The snapshot as JSON within ``SNAP_BUDGET``: plan texts go first (oldest first), then the oldest rows."""
    data = json.dumps(snap, default=str).encode()
    for a in snap["asks"]:
        if len(data) <= SNAP_BUDGET:
            return data
        a["plan_text"] = ""
        data = json.dumps(snap, default=str).encode()
    while len(data) > SNAP_BUDGET and (snap["sessions"] or snap["working"]):
        for k in ("sessions", "working"):
            snap[k] = snap[k][len(snap[k]) // 2:] if len(snap[k]) > 1 else []
        data = json.dumps(snap, default=str).encode()
    return data


def main(cc: Any, view: Any, args: Any) -> int:
    """``cc conduct`` on a laptop."""
    import host_role

    if args.switch in SERVER_SWITCHES or args.queue:
        what = f"conduct {args.switch}" if args.switch else "conduct --queue"
        print(f"{host_role.refusal(what)} (the queue and the builder host live on the server: run it there, or use "
              "the desk)", file=sys.stderr)
        return host_role.REFUSED_RC
    if args.mem_floor is not None and not args.dry_run:
        print("conduct: --mem-floor needs --dry-run (the laptop's floor is host.conduct.mem_floor_gb)", file=sys.stderr)
        return 1
    return tick(cc, view, args)


def tick(cc: Any, view: Any, args: Any) -> int:
    import cc_proxy
    import host_role
    import prompt_asks as pa
    import prompt_conduct as pcd

    cfg = cc.load_config()
    dry = bool(args.dry_run)
    cap, floor = host_conduct(cfg)
    c = {**pcd.config(view.spec), "cap_mode": "auto", "cap": cap, "cap_max": cap, "mem_floor_gb": floor}
    if args.mem_floor is not None:
        c["mem_floor_gb"] = args.mem_floor
    c["claude_bin"] = c.get("claude_bin") or os.environ.get("CC_CLAUDE_BIN") or shutil.which("claude") or "claude"
    on = bool(c.get("enabled"))
    lines: dict[str, str] = {}
    errors: list[str] = []
    reachable, starts_ok = True, True

    def ssh(words: list[str], data: bytes | None = None) -> subprocess.CompletedProcess | None:
        nonlocal reachable
        if not reachable:
            return None
        try:
            return cc_proxy.ssh(cfg, words, data, capture=True)
        except cc_proxy.Unreachable:
            reachable = False
            return None

    def run(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=c["cwd"],
                               env={**os.environ, **env})
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, type(e).__name__
        return r.returncode, (r.stdout + r.stderr)

    def said(r: subprocess.CompletedProcess) -> str:
        return " ".join((r.stderr or r.stdout or b"").decode("utf-8", "replace").split())[:200]

    with pcd.tick_lock() as mine:
        if not mine:
            print("conduct: another tick is running: nothing done")
            return 0
        status = load_status()
        # 1. sync
        if dry:
            lines["sync"] = "would run " + ", ".join(p.name for p in SYNC_SCRIPTS)
        else:
            parts = []
            for p in SYNC_SCRIPTS:
                rc, last = run_script(p)
                if rc == UNREACHABLE_RC:
                    reachable = False
                    parts.append(f"{p.stem}: server unreachable")
                elif rc != 0:
                    starts_ok = False
                    parts.append(f"{p.stem} failed (exit {rc}): {last}")
                else:
                    parts.append(f"{p.stem} ok")
            lines["sync"] = "; ".join(parts) + ("" if starts_ok else " · sync failed: no new starts")
        inp, why = cc.conduct_inputs(view, c)
        if inp is None:
            print(f"conduct: {why}: nothing done", file=sys.stderr)
            return 1
        inp["candidates"] = []  # never picked here: conduct-pick only
        inp["pace"] = 0.0  # the week's pace is the account's: conduct-pick checks it on the server
        # 2. the desk's presses
        results = [r for r in status.get("results") or [] if isinstance(r, dict)][-RESULTS_MAX:]
        if dry:
            lines["outbox"] = "would take the desk's presses (outbox-take) and apply each here"
        else:
            r = ssh(["outbox-take"])
            if r is None:
                lines["outbox"] = "server unreachable: the presses wait on the server"
            elif r.returncode != 0:
                lines["outbox"] = f"not taken (exit {r.returncode}): {said(r)}"
                errors.append(f"outbox-take exit {r.returncode}")
            else:
                try:
                    items = json.loads(r.stdout or b"{}").get("items") or []
                except (ValueError, AttributeError):
                    items = []
                    errors.append("outbox-take: not JSON")
                got, inbox = take_items(cc, view, c, inp, items, run)
                results = (results + got)[-RESULTS_MAX:]
                lines["outbox"] = (f"{len(got)} press(es) applied here ({sum(x['ok'] for x in got)} ok)"
                                   + (f", {inbox} inbox line(s)" if inbox else "")) if items else "nothing waiting"
                inp["asks"] = pa.load()
        # 3. decide/apply, new starts from conduct-pick only
        inp["cfg"] = {**c, "enabled": True} if dry else c
        state = pcd.load_state()
        inp["adopt"] = cc.adopt_inputs(view, list(state.get("adopt") or []), c)
        out = pcd.decide(state, inp)
        sessions = out["state"]["sessions"]
        working = sum(1 for e in sessions.values() if e.get("state") == "working")
        free = max(0, min(int(out.get("cap") or 0), cap) - working)
        picked: list[str] = []
        if not on and not dry:
            starts = "conduct is off on the laptop: no picks"
        elif not reachable:
            starts = "server unreachable: no new starts"
        elif not starts_ok:
            starts = "sync failed: no new starts"
        elif free <= 0:
            starts = f"no free slot ({working} working, cap {out.get('cap')} of {cap})"
        else:
            r = ssh(["conduct-pick", "--slots", str(min(free, 8)), *(["--dry-run"] if dry else [])])
            if r is None:
                starts = "server unreachable: no new starts"
            elif r.returncode == host_role.REFUSED_RC:
                starts = "builder_host is server: no picks"
            elif r.returncode != 0:
                starts = f"conduct-pick failed (exit {r.returncode}): {said(r)}"
                errors.append(f"conduct-pick exit {r.returncode}")
            else:
                try:
                    got = [p for p in json.loads(r.stdout or b"{}").get("picks") or [] if isinstance(p, dict)
                           and p.get("ref")]
                except (ValueError, AttributeError):
                    got = []
                    errors.append("conduct-pick: not JSON")
                picked = [add_launch(cc, view, c, out, p) for p in got]
                starts = (("would start " if dry else "start ") + ", ".join(picked)) if picked else \
                    f"the server picked nothing ({free} slot(s) free)"
        resumes = [a["ref"] for a in out["actions"] if a["do"] == "resume"]
        if resumes:
            starts += " · resume " + ", ".join(resumes)
        lines["starts"] = starts
        if not dry and on:
            errors += pcd.apply(out, run, view.now, lambda ref, sid: forward_claim(cfg, ref, sid),
                                lambda sid, pid: cc.stop_refusal_for(view, sid, pid))
            for ref in picked:
                if ref not in out["state"]["sessions"]:  # its launch failed: the hold goes back to the server
                    r = ssh(["cc", "claim", ref, "--release"])
                    if r is None or r.returncode != 0:
                        errors.append(f"{ref}: laptop hold not released (`cc claim {ref} --release` on the server)")
            pcd.save_state(out["state"])
        # 4. CC97: the laptop's floor
        mem = inp.get("mem_gb")
        lines["freed"] = "; ".join(out.get("freed") or []) or (
            f"nothing to free ({'memory unread' if mem is None else f'{mem:.1f} GB free'}, floor {c['mem_floor_gb']} GB)")
        # 5. the snapshot
        snap = build_snapshot(cc, view, inp, out, c, results, errors)
        data = encode(snap)
        what = f"{len(snap['sessions'])} session(s), {len(snap['asks'])} ask(s), {len(results)} result(s)"
        if dry:
            lines["snapshot"] = f"would send {what} ({len(data)} bytes)"
        else:
            r = ssh(["snapshot"], data)
            if r is None:
                lines["snapshot"] = ("server unreachable: not sent (last good "
                                     f"{status.get('last_good_snapshot') or 'never'})")
            elif r.returncode != 0:
                lines["snapshot"] = f"refused (exit {r.returncode}): {said(r)}"
                errors.append(f"snapshot exit {r.returncode}")
            else:
                lines["snapshot"] = f"sent {what}"
                status["last_good_snapshot"], results = _iso(view.now), []
            status.update(last_tick=_iso(view.now), results=results)
            save_status(status)
    print(f"conduct (laptop) {_iso(view.now)}" + (" · dry run: nothing run, nothing sent" if dry else "")
          + ("" if on else " · conduct is OFF here"))
    for k in ("sync", "outbox", "starts", "freed", "snapshot"):
        print(f"  {k + ':':<10}{lines[k]}")
    for e in errors:
        print(f"conduct: {e}", file=sys.stderr)
    return 1 if errors else 0
