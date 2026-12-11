#!/usr/bin/env python3
"""CC23: the plan-room cache behind the /cc header.

``usage_cache.py refresh`` (cron, every 15 min) runs ``ccusage daily --since <plan week's Sunday> --breakdown --json``
and measures MEMORY.md and ``~/.claude/projects``, then atomically replaces the cache (``prompts.usage.cache``).
/cc, ``--html``, ``--json`` and the Stop hook only READ that cache (``load`` + ``plan_line`` + ``hygiene_parts``):
none of them runs ccusage or walks a directory. ``usage_cache.py show`` prints the line from the cache.

CC25: with ``prompts.usage.digest`` set (a JSON path), ``refresh`` also writes the week's digest
(``token_usage_report.week_digest``) there and its text beside it (``.txt``), once an hour, not every 15 minutes.

CC24: ``refresh`` also writes ``sessions``: per live tracker session, its latest call's context and model, its cost
today (its subagents included) and the code paths it edited this turn (``session_usage``). /cc shows them on the
Sessions rows; a claim prints ``pace_warning`` when the pace check warns.

CC92: the week starts at ``week_starts_hour`` (the plan resets Saturday 03:00), so the first day's spend before that
hour is taken out; a fresh ``<tracker>/plan-meter.json`` (Anthropic's own figure, saved by the status line) wins over
the dollar estimate.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "utils"))

import token_usage_report as tur  # noqa: E402  (scripts/; stdlib only, imports this module lazily)

DEFAULT_CACHE = "/var/lib/neurogen-ops/usage-cache.json"
DEFAULT_CCUSAGE = "/root/.bun/bin/ccusage"
DEFAULT_MEMORY_MD = "~/.claude/projects/-opt-claude-code-hooks-mastery/memory/MEMORY.md"
DEFAULT_PROJECTS = "~/.claude/projects"
STALE_S = 30 * 60
METER_FRESH_S = 30 * 60
METER_AHEAD_S = 5 * 60  # a conduct tick fixes its "now" at the start: a reading saved while it runs is newer
PACE_WARN_POINTS = 10
DIGEST_EVERY_S = 55 * 60  # cron runs */15: the digest is rebuilt on the first run an hour after the last one
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def week_start(now: float, starts: str = "sunday", hour: int = 0) -> datetime:
    """The plan week's first moment: the latest ``starts`` day at ``hour``:00 (naive local time, like ``ccusage``)."""
    at = datetime.fromtimestamp(now)
    day = at.replace(hour=hour, minute=0, second=0, microsecond=0)
    first = WEEKDAYS.index(starts.lower()) if str(starts).lower() in WEEKDAYS else WEEKDAYS.index("sunday")
    start = day - timedelta(days=(day.weekday() - first) % 7)
    return start if start <= at else start - timedelta(days=7)


def week_cfg(ucfg: dict[str, Any]) -> tuple[str, int]:
    """``week_start``'s (day, hour) from the config; an hour that is not 0-23 is midnight."""
    hour = ucfg.get("week_starts_hour")
    return str(ucfg.get("week_starts") or "sunday"), hour if isinstance(hour, int) and 0 <= hour <= 23 else 0


def _parse(text: str) -> float | None:
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return None


def fetch(ccusage: str, since: datetime) -> dict[str, Any]:
    """``ccusage daily`` as JSON. The launcher is ``#!/usr/bin/env node`` and cron's PATH is bare: put node on it."""
    path = os.pathsep.join(["/usr/bin", "/bin", os.path.dirname(ccusage), os.environ.get("PATH", "")])
    out = subprocess.run([ccusage, "daily", "--since", since.strftime("%Y%m%d"), "--breakdown", "--json"],
                         capture_output=True, text=True, timeout=180, env={**os.environ, "PATH": path},
                         check=True).stdout
    data = json.loads(out)
    if not isinstance(data, dict) or not isinstance(data.get("daily"), list):
        raise ValueError("ccusage output has no daily list")
    return data


def tree_bytes(root: str) -> int:
    """Bytes of the regular files under ``root``; symlinks are never followed."""
    total, stack = 0, [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def hygiene(memory_md: str, projects_dir: str) -> dict[str, int | None]:
    try:
        mem: int | None = os.path.getsize(os.path.expanduser(memory_md))
    except OSError:
        mem = None
    return {"memory_md_bytes": mem, "projects_bytes": tree_bytes(os.path.expanduser(projects_dir))}


def write_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".usage-cache.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def refresh(ucfg: dict[str, Any], now: float) -> int:
    """Rebuild the cache. A failing ccusage leaves the old cache alone (the line then goes stale) and returns 1."""
    start = week_start(now, *week_cfg(ucfg))
    path = Path(os.path.expanduser(str(ucfg.get("cache") or DEFAULT_CACHE)))
    try:
        raw = fetch(os.path.expanduser(str(ucfg.get("ccusage") or DEFAULT_CCUSAGE)), start)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"usage_cache: ccusage failed: {type(e).__name__}: {str(e)[:300]}", file=sys.stderr)
        return 1
    first = start.strftime("%Y-%m-%d")
    days = [{"date": str(d.get("period") or d.get("date")), "cost": float(d.get("totalCost") or 0),
             "models": {str(m.get("modelName")): float(m.get("cost") or 0) for m in d.get("modelBreakdowns") or []}}
            for d in raw["daily"] if str(d.get("period") or d.get("date") or "") >= first]
    today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    today_models = next((dict(d["models"]) for d in days if d["date"] == today), {})  # whole day: session_usage splits it
    today_cost = round(sum(d["cost"] for d in days if d["date"] == today), 4)
    early = drop_early(days, start, ucfg, load(str(path)), now) if start.hour else None
    cache = {"fetched": datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds"),
             "week_start": first, "today": today,
             "week_cost": round(sum(d["cost"] for d in days), 4),
             "today_cost": today_cost,
             "days": days,
             "hygiene": hygiene(str(ucfg.get("memory_md") or DEFAULT_MEMORY_MD),
                                str(ucfg.get("projects_dir") or DEFAULT_PROJECTS))}
    if early:
        cache["early"] = early
    try:  # CC24: a failing session scan never fails the plan-room cache
        cache["sessions"] = session_usage(Path(os.path.expanduser(str(ucfg.get("projects_dir") or DEFAULT_PROJECTS))),
                                          live_sessions(now), today_models, now)
    except Exception as e:
        print(f"usage_cache: session scan failed: {type(e).__name__}: {str(e)[:300]}", file=sys.stderr)
    write_atomic(path, cache)
    print(f"{cache['fetched']} usage_cache: week ${cache['week_cost']:,.0f} today ${cache['today_cost']:,.0f} -> {path}")
    if ucfg.get("digest"):
        try:
            refresh_digest(ucfg, start, cache, now)
        except Exception as e:  # the digest never fails the plan-room cache
            print(f"usage_cache: digest failed: {type(e).__name__}: {str(e)[:300]}", file=sys.stderr)
    return 0


def digest_text_path(json_path: str) -> Path:
    return Path(os.path.expanduser(json_path)).with_suffix(".txt")


def write_text_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".usage-digest.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def refresh_digest(ucfg: dict[str, Any], start: datetime, cache: dict[str, Any], now: float) -> bool:
    """CC25: rebuild the digest when it is missing, from another week, or ``DIGEST_EVERY_S`` old; True when written."""
    path = Path(os.path.expanduser(str(ucfg["digest"])))
    old = load(str(path))
    made = _parse(str((old or {}).get("generated") or ""))
    if old and made is not None and 0 <= now - made < DIGEST_EVERY_S \
            and old.get("week_start") == start.strftime("%Y-%m-%d"):
        return False
    import token_usage_report as tur

    d = tur.week_digest(ucfg, start, cache)
    d["generated"] = datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")
    write_atomic(path, d)
    write_text_atomic(digest_text_path(str(path)), tur.render_digest(d) + "\n")
    print(f"{d['generated']} usage_cache: digest {d['calls']:,} calls, avg {d['avg_context'] / 1e3:.0f}k -> {path}")
    return True


# --- CC24: each live session's context, model and cost today (refresher only; /cc reads the cache) ---------------

PAST_CONTEXT = tur.LONG_CONTEXT  # 300k, the existing rule (CLAUDE.md §7): hand off past it; no second threshold
DOC_SUFFIXES = (".md", ".markdown", ".rst", ".txt")
EDIT_TOOLS = ("Edit", "MultiEdit", "Write", "NotebookEdit")
# Anthropic prices every model in the same ratios to its input rate: cache read 0.1x, 5-min cache write 1.25x,
# 1-hour cache write 2x, output 5x. So a model's ccusage cost for the day splits across sessions by these units.
UNIT_WEIGHTS = {"input_tokens": 1.0, "cache_read_input_tokens": 0.1, "output_tokens": 5.0}


def call_context(usage: dict[str, Any]) -> int:
    return sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                 "cache_creation_input_tokens"))


def call_units(usage: dict[str, Any]) -> float:
    """One call in input-token units (see UNIT_WEIGHTS); a cache write without its 5m/1h split counts as 5-min."""
    split = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    one_h = int(split.get("ephemeral_1h_input_tokens") or 0)
    write = int(usage.get("cache_creation_input_tokens") or 0)
    return sum(w * int(usage.get(k) or 0) for k, w in UNIT_WEIGHTS.items()) + 2.0 * one_h + 1.25 * max(0, write - one_h)


def _human_turn(entry: dict[str, Any]) -> bool:
    """A message the person sent (a prompt, a slash command), not a tool result handed back to the model."""
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return False
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return True
    return isinstance(content, list) and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


def read_transcript(path: Path, window: tuple[float, float], seen: set[tuple[Any, Any]]) -> dict[str, Any]:
    """One pass over a transcript: ``units`` by model for the calls inside ``window`` (a call repeated in ``seen``
    counts once), ``last`` = the latest call's context, model and effort (CC133; "" when the line has none),
    ``code_edits`` = the non-doc paths an Edit/Write/NotebookEdit touched since the last human turn."""
    units: dict[str, float] = {}
    last: dict[str, Any] | None = None
    edits: list[str] = []
    with path.open(errors="ignore") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            if _human_turn(entry):
                edits = []
                continue
            msg = entry.get("message")
            if entry.get("type") != "assistant" or not isinstance(msg, dict):
                continue
            model = str(msg.get("model") or "?")
            usage = msg.get("usage")
            if isinstance(usage, dict) and model != "<synthetic>":
                last = {"ctx": call_context(usage), "model": model, "effort": str(entry.get("effort") or "")}  # CC133
                key = (msg.get("id"), entry.get("requestId"))
                when = tur.call_time(entry)
                if key not in seen and when is not None and window[0] <= when < window[1]:
                    seen.add(key)
                    units[model] = units.get(model, 0.0) + call_units(usage)
            for b in msg.get("content") if isinstance(msg.get("content"), list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in EDIT_TOOLS:
                    p = str((b.get("input") or {}).get("file_path") or (b.get("input") or {}).get("notebook_path") or "")
                    if p and not p.lower().endswith(DOC_SUFFIXES) and p not in edits:
                        edits.append(p)
    return {"units": units, "last": last, "code_edits": edits}


def _owner(path: Path) -> str:
    """``<dir>/<sid>.jsonl`` → sid; ``<dir>/<sid>/subagents/<agent>.jsonl`` → its parent's sid."""
    return path.parent.parent.name if path.parent.name == "subagents" else path.stem


def session_usage(projects: Path, live: set[str], models_today: dict[str, float], now: float) -> dict[str, Any]:
    """Per live session: ``last`` (context + model of its latest call), ``cost_today`` (its share, subagents included,
    of each model's ccusage cost today, split by call units across every session that called that model today) and
    ``code_edits``. A file untouched since local midnight holds no call today and is read only for a live session."""
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    window = (midnight, midnight + 86400)
    seen: set[tuple[Any, Any]] = set()
    units: dict[str, dict[str, float]] = {}
    facts: dict[str, dict[str, Any]] = {}
    files = sorted(projects.glob("*/*.jsonl")) + sorted(projects.glob("*/*/subagents/*.jsonl"))
    for p in files:
        owner, main = _owner(p), p.parent.name != "subagents"
        try:
            fresh = p.stat().st_mtime >= midnight
        except OSError:
            continue
        if not fresh and not (main and owner in live):
            continue
        try:
            f = read_transcript(p, window, seen)
        except OSError:
            continue
        for m, u in f["units"].items():
            units.setdefault(owner, {})[m] = units.get(owner, {}).get(m, 0.0) + u
        if main and owner in live:
            facts[owner] = f
    totals: dict[str, float] = {}
    for per in units.values():
        for m, u in per.items():
            totals[m] = totals.get(m, 0.0) + u
    out = {}
    for sid in sorted(live):
        cost = sum(float(models_today.get(m) or 0) * u / totals[m] for m, u in units.get(sid, {}).items() if totals[m])
        f = facts.get(sid) or {}
        out[sid] = {"last": f.get("last"), "cost_today": round(cost, 2), "code_edits": list(f.get("code_edits") or [])[:5]}
    return out


def live_sessions(now: float) -> set[str]:
    """The tracker's live sessions (``pc.live_session_ids``), as /cc counts them."""
    import prompt_center as pc
    from session_tracker import tracker_dir

    d = tracker_dir()
    return set(pc.live_session_ids(pc.load_sessions(d) if d.is_dir() else [], now))


def early_share(projects: Path, start: datetime) -> dict[str, float]:
    """CC92: per model, the share (0-1) of the first day's call units spent before the week's first hour."""
    midnight = start.replace(hour=0)
    windows = ((midnight.timestamp(), start.timestamp()),
               (start.timestamp(), (midnight + timedelta(days=1)).timestamp()))
    units: tuple[dict[str, float], dict[str, float]] = ({}, {})
    seen: tuple[set[tuple[Any, Any]], set[tuple[Any, Any]]] = (set(), set())
    for p in sorted(projects.glob("*/*.jsonl")) + sorted(projects.glob("*/*/subagents/*.jsonl")):
        try:
            if p.stat().st_mtime < windows[0][0]:
                continue
            for w, u, s in zip(windows, units, seen):
                for m, n in read_transcript(p, w, s)["units"].items():
                    u[m] = u.get(m, 0.0) + n
        except OSError:
            continue
    return {m: n / (n + units[1].get(m, 0.0)) for m, n in units[0].items() if n}


def drop_early(days: list[dict[str, Any]], start: datetime, ucfg: dict[str, Any], old: dict[str, Any] | None,
               now: float) -> dict[str, Any] | None:
    """CC92: ccusage counts whole days, so take the spend before the week's first hour out of its first day (in place).
    The share is measured until that day is over, then reused from the old cache (the scan reads GBs)."""
    first = start.strftime("%Y-%m-%d")
    early = (old or {}).get("early")
    if not (isinstance(early, dict) and early.get("week_start") == first and early.get("final")):
        try:
            share = early_share(Path(os.path.expanduser(str(ucfg.get("projects_dir") or DEFAULT_PROJECTS))), start)
        except Exception as e:  # the whole day counts until the next refresh
            print(f"usage_cache: first-day scan failed: {type(e).__name__}: {str(e)[:300]}", file=sys.stderr)
            return None
        early = {"week_start": first, "share": share,
                 "final": now >= (start.replace(hour=0) + timedelta(days=1)).timestamp()}
    for d in days:
        if d["date"] == first:
            for m, c in d["models"].items():
                cut = c * float(early["share"].get(m) or 0)
                d["models"][m] = c - cut
                d["cost"] -= cut
    return early


def _now() -> float:
    return datetime.now().timestamp()


def pace_warning(cache: dict[str, Any] | None, ucfg: dict[str, Any], now: float, running: int) -> str | None:
    """CC24: ``plan room: 72% used on Thursday, 4 sessions running: consider waiting`` when the CC23 pace check
    warns (the plan line's ⚠ ahead of pace), else None. A claim prints it and goes on; it never refuses."""
    s = summary(cache, ucfg, now)
    if not s["ahead"]:
        return None
    day = datetime.fromtimestamp(now).strftime("%A")
    return (f"plan room: {s['pct']:.0f}% used on {day}, {running} session{'s' if running != 1 else ''} running: "
            "consider waiting")


def claim_warning(spec: dict[str, Any] | None, running: int, now: float | None = None) -> str | None:
    """The pace warning for a claim, from the prompts config's ``usage`` block; None without one, and never raises."""
    ucfg = (spec or {}).get("usage")
    if not isinstance(ucfg, dict):
        return None
    try:
        return pace_warning(load(str(ucfg.get("cache") or DEFAULT_CACHE)), ucfg, _now() if now is None else now, running)
    except (TypeError, ValueError, AttributeError):
        return None


def load(path: str | None) -> dict[str, Any] | None:
    if not path:
        return None
    try:
        with open(os.path.expanduser(path)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def plan_meter(now: float) -> float | None:
    """CC92: Anthropic's own weekly percentage from ``<tracker>/plan-meter.json``, or None when it is over 30 min old,
    from a week that has reset, or unreadable."""
    from session_tracker import tracker_dir

    d = load(str(tracker_dir() / "plan-meter.json")) or {}
    try:
        pct, at, resets = float(d["pct"]), float(d["at"]), float(d["resets_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return pct if -METER_AHEAD_S <= now - at <= METER_FRESH_S and now < resets else None


def summary(cache: dict[str, Any] | None, ucfg: dict[str, Any], now: float) -> dict[str, Any]:
    """The numbers behind the line (``--json`` carries them as ``usage``)."""
    dpp = float(ucfg.get("dollars_per_percent") or 21.4)
    start = week_start(now, *week_cfg(ucfg))
    gone = min(1.0, max(0.0, (now - start.timestamp()) / (7 * 86400)))
    out: dict[str, Any] = {"dollars_per_percent": dpp, "week_start": start.strftime("%Y-%m-%d"),
                           "week_gone_pct": round(gone * 100, 1), "stale": True, "fetched": None,
                           "week_cost": None, "today_cost": None, "pct": None, "left": None, "ahead": False,
                           "hygiene": None, "source": "estimate"}
    if not cache:
        return out
    fetched = _parse(str(cache.get("fetched") or ""))
    week_cost = float(cache.get("week_cost") or 0)
    real = plan_meter(now)
    pct = week_cost / dpp if real is None else real
    today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    out.update(fetched=cache.get("fetched"), week_cost=week_cost, pct=round(pct, 2),
               today_cost=float(cache.get("today_cost") or 0) if cache.get("today") == today else 0.0,
               left=round(100 * dpp - week_cost if real is None else (100 - real) * dpp, 2),
               source="estimate" if real is None else "anthropic", hygiene=cache.get("hygiene"),
               stale=fetched is None or now - fetched > STALE_S or cache.get("week_start") != out["week_start"],
               ahead=pct - gone * 100 > PACE_WARN_POINTS)
    return out


def _money(x: float) -> str:
    return f"${x:,.0f}"


def plan_line(cache: dict[str, Any] | None, ucfg: dict[str, Any], now: float) -> str:
    """``Plan week: $1,816 ≈ 85% used, ~$320 left · today $363`` (``· 85%`` when it is Anthropic's own
    figure) with ⚠ when used runs more than 10 points ahead of the share of the week gone, and ``(stale: …)`` for a
    cache over 30 min old or from another plan week."""
    s = summary(cache, ucfg, now)
    stale = " (stale: usage refresher did not run)" if s["stale"] else ""
    if s["week_cost"] is None:
        return "Plan week: no usage cache yet" + stale
    left = s["left"]
    room = f"~{_money(round(left, -1))} left" if left > 0 else f"~$0 left, over by {_money(-left)}"
    sign = "·" if s["source"] == "anthropic" else "≈"
    line = f"Plan week: {_money(s['week_cost'])} {sign} {s['pct']:.0f}% used, {room} · today {_money(s['today_cost'])}"
    if s["ahead"]:
        line += f" ⚠ ahead of pace (week {s['week_gone_pct']:.0f}% gone)"
    return line + stale


def memory_over(cache: dict[str, Any] | None, ucfg: dict[str, Any]) -> tuple[float, float] | None:
    """CC37 Do 5: (KB, cap KB) when the measured MEMORY.md is over its cap, else None; the numbers ``hygiene_parts``
    shows."""
    mem = ((cache or {}).get("hygiene") or {}).get("memory_md_bytes")
    cap = float(ucfg.get("memory_md_cap_kb") or 10)
    return (mem / 1000, cap) if isinstance(mem, int) and mem > cap * 1000 else None


def hygiene_parts(cache: dict[str, Any] | None, ucfg: dict[str, Any]) -> list[str]:
    """``MEMORY.md 18 KB ⚠ (cap 10 KB)``, ``projects 3.9 GB``: the sizes the refresher measured."""
    h = (cache or {}).get("hygiene") or {}
    parts = []
    mem = h.get("memory_md_bytes")
    if isinstance(mem, int):
        cap = float(ucfg.get("memory_md_cap_kb") or 10)
        parts.append(f"MEMORY.md {mem / 1000:.0f} KB" + (f" ⚠ (cap {cap:.0f} KB)" if mem > cap * 1000 else ""))
    proj = h.get("projects_bytes")
    if isinstance(proj, int):
        parts.append(f"projects {proj / 1e9:.1f} GB")
    return parts


def usage_cfg() -> dict[str, Any] | None:
    import prompt_center as pc
    from session_tracker import load_config

    u = (pc.prompts_cfg(load_config()) or {}).get("usage")
    return u if isinstance(u, dict) else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CC23 plan-room cache: refresh (cron) or show")
    ap.add_argument("cmd", choices=("refresh", "show"))
    ap.add_argument("--cache", help="cache path (default: prompts.usage.cache)")
    ap.add_argument("--now", help="ISO time instead of now (tests)")
    args = ap.parse_args(argv)
    now = datetime.fromisoformat(args.now).timestamp() if args.now else datetime.now().timestamp()
    ucfg = dict(usage_cfg() or {})
    if args.cache:
        ucfg["cache"] = args.cache
    if args.cmd == "refresh":
        return refresh(ucfg, now)
    cache = load(str(ucfg.get("cache") or DEFAULT_CACHE))
    print(plan_line(cache, ucfg, now))
    parts = hygiene_parts(cache, ucfg)
    if parts:
        print("Hygiene · " + " · ".join(parts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
