#!/usr/bin/env python3
"""CC23: the plan-room cache behind the /cc header.

``usage_cache.py refresh`` (cron, every 15 min) runs ``ccusage daily --since <plan week's Sunday> --breakdown --json``
and measures MEMORY.md and ``~/.claude/projects``, then atomically replaces the cache (``prompts.usage.cache``).
/cc, ``--html``, ``--json`` and the Stop hook only READ that cache (``load`` + ``plan_line`` + ``hygiene_parts``):
none of them runs ccusage or walks a directory. ``usage_cache.py show`` prints the line from the cache.

CC25: with ``prompts.usage.digest`` set (a JSON path), ``refresh`` also writes the week's digest
(``token_usage_report.week_digest``) there and its text beside it (``.txt``), once an hour, not every 15 minutes.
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

DEFAULT_CACHE = "/var/lib/neurogen-ops/usage-cache.json"
DEFAULT_CCUSAGE = "/root/.bun/bin/ccusage"
DEFAULT_MEMORY_MD = "~/.claude/projects/-opt-claude-code-hooks-mastery/memory/MEMORY.md"
DEFAULT_PROJECTS = "~/.claude/projects"
STALE_S = 30 * 60
PACE_WARN_POINTS = 10
DIGEST_EVERY_S = 55 * 60  # cron runs */15: the digest is rebuilt on the first run an hour after the last one
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def week_start(now: float, starts: str = "sunday") -> datetime:
    """Local midnight of the plan week's first day (naive local time, like ``ccusage`` periods)."""
    day = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    first = WEEKDAYS.index(starts.lower()) if str(starts).lower() in WEEKDAYS else WEEKDAYS.index("sunday")
    back = (day.weekday() - first) % 7
    return day - timedelta(days=back)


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
    start = week_start(now, str(ucfg.get("week_starts") or "sunday"))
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
    cache = {"fetched": datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds"),
             "week_start": first, "today": today,
             "week_cost": round(sum(d["cost"] for d in days), 4),
             "today_cost": round(sum(d["cost"] for d in days if d["date"] == today), 4),
             "days": days,
             "hygiene": hygiene(str(ucfg.get("memory_md") or DEFAULT_MEMORY_MD),
                                str(ucfg.get("projects_dir") or DEFAULT_PROJECTS))}
    path = Path(os.path.expanduser(str(ucfg.get("cache") or DEFAULT_CACHE)))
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


def load(path: str | None) -> dict[str, Any] | None:
    if not path:
        return None
    try:
        with open(os.path.expanduser(path)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def summary(cache: dict[str, Any] | None, ucfg: dict[str, Any], now: float) -> dict[str, Any]:
    """The numbers behind the line (``--json`` carries them as ``usage``)."""
    dpp = float(ucfg.get("dollars_per_percent") or 21.4)
    start = week_start(now, str(ucfg.get("week_starts") or "sunday"))
    gone = min(1.0, max(0.0, (now - start.timestamp()) / (7 * 86400)))
    out: dict[str, Any] = {"dollars_per_percent": dpp, "week_start": start.strftime("%Y-%m-%d"),
                           "week_gone_pct": round(gone * 100, 1), "stale": True, "fetched": None,
                           "week_cost": None, "today_cost": None, "pct": None, "left": None, "ahead": False,
                           "hygiene": None}
    if not cache:
        return out
    fetched = _parse(str(cache.get("fetched") or ""))
    week_cost = float(cache.get("week_cost") or 0)
    pct = week_cost / dpp
    today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    out.update(fetched=cache.get("fetched"), week_cost=week_cost, pct=round(pct, 2),
               today_cost=float(cache.get("today_cost") or 0) if cache.get("today") == today else 0.0,
               left=round(100 * dpp - week_cost, 2), hygiene=cache.get("hygiene"),
               stale=fetched is None or now - fetched > STALE_S or cache.get("week_start") != out["week_start"],
               ahead=pct - gone * 100 > PACE_WARN_POINTS)
    return out


def _money(x: float) -> str:
    return f"${x:,.0f}"


def plan_line(cache: dict[str, Any] | None, ucfg: dict[str, Any], now: float) -> str:
    """``Plan week: $1,816 ≈ 85% used, ~$320 left · today $363`` with ⚠ when used runs more than 10 points ahead
    of the share of the week gone, and ``(stale: …)`` for a cache over 30 min old or from another plan week."""
    s = summary(cache, ucfg, now)
    stale = " (stale: usage refresher did not run)" if s["stale"] else ""
    if s["week_cost"] is None:
        return "Plan week: no usage cache yet" + stale
    left = s["left"]
    room = f"~{_money(round(left, -1))} left" if left > 0 else f"~$0 left, over by {_money(-left)}"
    line = f"Plan week: {_money(s['week_cost'])} ≈ {s['pct']:.0f}% used, {room} · today {_money(s['today_cost'])}"
    if s["ahead"]:
        line += f" ⚠ ahead of pace (week {s['week_gone_pct']:.0f}% gone)"
    return line + stale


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
